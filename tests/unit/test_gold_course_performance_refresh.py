"""Unit tests: làm mới gold.course_performance từ artifact Gold chi tiết đang active."""

from __future__ import annotations

import json
from dataclasses import asdict
from io import BytesIO
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.modules.pipeline.repositories.silver_storage import ObjectRef, checksum
from app.modules.pipeline.services import gold_course_performance_refresh as refresh
from app.modules.pipeline.services.gold_course_performance_mart import (
    MART_RECIPE_VERSION,
    compute_course_performance_rows,
)


class _MemoryStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, key: str, data: bytes) -> ObjectRef:
        self.objects[key] = data
        return ObjectRef(key=key, sha256=checksum(data), size=len(data))

    def get(self, ref: ObjectRef) -> bytes:
        return self.objects[ref.key]


def _parquet(rows: list[dict[str, Any]]) -> bytes:
    buffer = BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), buffer)
    return buffer.getvalue()


def _publish_source(
    store: _MemoryStore,
    *,
    job_id: str,
    scope: str,
    entities: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    prefix = "gold/production/" + checksum(scope.encode()) + "/" + job_id + "/business/"
    manifest_entities = {
        name: {
            "object": asdict(store.put(prefix + name + ".parquet", _parquet(rows))),
            "rows": len(rows),
        }
        for name, rows in entities.items()
    }
    manifest = {
        "format": "unilake-gold-records-v1",
        "gold_job_id": job_id,
        "scope": scope,
        "entities": manifest_entities,
    }
    ref = store.put(prefix + "manifest.json", json.dumps(manifest).encode())
    return {
        "job_id": job_id,
        "scope": scope,
        "dataset_id": 20,
        "silver_snapshot_id": "silver-" + job_id,
        "status": "SUCCEEDED",
        "owner_department_id": 2,
        "source_manifest_ref": asdict(ref),
        "publication_status": "PUBLISHED",
        "entity_counts": {name: len(rows) for name, rows in entities.items()},
    }


def test_canonical_entity_maps_import_names_and_ignores_others() -> None:
    assert refresh.canonical_entity("import_academic_course_v1") == "course"
    assert refresh.canonical_entity("import_academic_enrollment_grade_v1") == "enrollment_grade"
    assert refresh.canonical_entity("import_academic_enrollment_v1") == "enrollment"
    assert refresh.canonical_entity("enrollment_grade") == "enrollment_grade"
    assert refresh.canonical_entity("import_academic_faculty_v2") is None
    assert refresh.canonical_entity("import_academic_class_lecturer_v1") is None


def test_merge_records_later_file_overrides_but_keeps_missing_fields() -> None:
    target: dict[str, dict[str, Any]] = {}
    refresh.merge_records(
        target,
        "enrollment_grade",
        [{"student_code": "SV1", "class_code": "L1", "total_score": 3.0, "letter_grade": None}],
    )
    refresh.merge_records(
        target,
        "enrollment_grade",
        [
            {"student_code": "SV1", "class_code": "L1", "letter_grade": "B"},
            {"student_code": None, "class_code": "L1", "letter_grade": "A"},
        ],
    )
    assert target == {
        "SV1|L1": {"enrollment_id": "SV1|L1", "total_score": 3.0, "letter_grade": "B"}
    }


def test_letter_grade_only_counts_as_graded() -> None:
    courses: dict[str, dict[str, Any]] = {}
    semesters: dict[str, dict[str, Any]] = {}
    classes: dict[str, dict[str, Any]] = {}
    enrollments: dict[str, dict[str, Any]] = {}
    grades: dict[str, dict[str, Any]] = {}
    refresh.merge_records(courses, "course", [{"course_code": "C1", "course_name": "Lập trình"}])
    refresh.merge_records(
        semesters, "semester", [{"semester_code": "HK1", "academic_year": "2026-2027"}]
    )
    refresh.merge_records(
        classes, "class", [{"class_code": "L1", "course_code": "C1", "semester_code": "HK1"}]
    )
    refresh.merge_records(
        enrollments,
        "enrollment",
        [
            {"student_code": s, "class_code": "L1", "enrollment_status": status}
            for s, status in (
                ("SV1", "Registered"),
                ("SV2", "Registered"),
                ("SV3", "Registered"),
                ("SV4", "Dropped"),
            )
        ],
    )
    refresh.merge_records(
        grades,
        "enrollment_grade",
        [
            {"student_code": "SV1", "class_code": "L1", "letter_grade": "b"},
            {"student_code": "SV2", "class_code": "L1", "letter_grade": "F"},
        ],
    )
    rows = compute_course_performance_rows(
        owner_department_id=2,
        courses=list(courses.values()),
        semesters=list(semesters.values()),
        classes=list(classes.values()),
        enrollments=list(enrollments.values()),
        grades=list(grades.values()),
    )
    assert len(rows) == 1
    row = rows[0]
    assert (row.course_code, row.academic_year, row.semester_code) == ("C1", "2026-2027", "HK1")
    assert row.total_enrollments == 3  # SV4 đã rút
    assert (row.graded_count, row.passed_count, row.failed_count, row.pending_count) == (2, 1, 1, 1)


def test_load_source_records_reads_only_mart_entities() -> None:
    store = _MemoryStore()
    source = _publish_source(
        store,
        job_id="job-1",
        scope="academic:file-1",
        entities={
            "import_academic_course_v1": [{"course_code": "C1", "course_name": "Lập trình"}],
            "import_academic_faculty_v2": [{"faculty_code": "CNTT"}],
        },
    )
    records = refresh.load_source_records(store, source)
    assert records == {"course": [{"course_code": "C1", "course_name": "Lập trình"}]}


def test_load_source_records_rejects_manifest_of_another_job() -> None:
    store = _MemoryStore()
    source = _publish_source(
        store,
        job_id="job-1",
        scope="academic:file-1",
        entities={"import_academic_course_v1": [{"course_code": "C1"}]},
    )
    with pytest.raises(ValueError, match="GOLD_MART_MANIFEST_INVALID"):
        refresh.load_source_records(store, {**source, "job_id": "job-2"})


def _full_sources(store: _MemoryStore) -> list[dict[str, Any]]:
    catalog = _publish_source(
        store,
        job_id="job-a",
        scope="academic:catalog",
        entities={
            "import_academic_course_v1": [{"course_code": "C1", "course_name": "Lập trình"}],
            "import_academic_semester_v1": [{"semester_code": "HK1", "academic_year": "2026-2027"}],
            "import_academic_class_v1": [
                {"class_code": "L1", "course_code": "C1", "semester_code": "HK1"}
            ],
        },
    )
    results = _publish_source(
        store,
        job_id="job-b",
        scope="academic:results",
        entities={
            "import_academic_enrollment_v1": [
                {"student_code": "SV1", "class_code": "L1", "enrollment_status": "Registered"}
            ],
            "import_academic_enrollment_grade_v1": [
                {"student_code": "SV1", "class_code": "L1", "letter_grade": "A"}
            ],
        },
    )
    for source in (catalog, results):
        source["entities"] = refresh._source_entities(source)
    return [catalog, results]


def test_refresh_skips_incomplete_and_unchanged_departments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _MemoryStore()
    sources = _full_sources(store)

    class _Conn:
        def __enter__(self) -> _Conn:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    class _Engine:
        def connect(self) -> _Conn:
            return _Conn()

    monkeypatch.setattr(
        refresh,
        "_relevant_sources_by_department",
        lambda conn: {2: sources, 3: sources[:1]},
    )
    monkeypatch.setattr(
        refresh,
        "_active_mart_fingerprints",
        lambda conn: {2: (MART_RECIPE_VERSION, ["job-a", "job-b"])},
    )
    published: list[int] = []
    monkeypatch.setattr(
        refresh,
        "_refresh_department",
        lambda engine, store, department_id, sources: (
            published.append(department_id)
            or refresh.MartRefreshOutcome(department_id, "PUBLISHED")
        ),
    )

    outcomes = refresh.refresh_course_performance_mart(_Engine(), store)  # type: ignore[arg-type]
    assert [(o.owner_department_id, o.status) for o in outcomes] == [
        (2, "UNCHANGED"),
        (3, "INCOMPLETE"),
    ]
    assert outcomes[1].missing_entities == ("enrollment", "enrollment_grade")
    assert published == []

    # Recipe cũ hoặc --force thì build lại.
    monkeypatch.setattr(
        refresh,
        "_active_mart_fingerprints",
        lambda conn: {2: ("course-performance-mart-v1", ["job-a", "job-b"])},
    )
    refresh.refresh_course_performance_mart(_Engine(), store)  # type: ignore[arg-type]
    assert published == [2]


def test_refresh_department_publishes_merged_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _MemoryStore()
    sources = _full_sources(store)
    executed: list[str] = []
    published_builds: list[Any] = []

    class _Conn:
        def execute(self, statement: Any, params: dict[str, Any] | None = None) -> None:
            executed.append(str(statement))

        def __enter__(self) -> _Conn:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    class _Engine:
        def begin(self) -> _Conn:
            return _Conn()

    monkeypatch.setattr(refresh, "_relevant_sources_by_department", lambda conn: {2: sources})

    def _publish(conn: Any, *, owner_department_id: int, build: Any) -> str:
        published_builds.append(build)
        return build.mart_snapshot_id

    monkeypatch.setattr(refresh, "publish_course_performance_mart_sync", _publish)

    outcome = refresh._refresh_department(_Engine(), store, 2, sources)  # type: ignore[arg-type]
    assert outcome.status == "PUBLISHED"
    assert outcome.row_count == 1
    assert any("pg_advisory_xact_lock" in sql for sql in executed)
    build = published_builds[0]
    assert build.source_gold_snapshot_ids == ("job-a", "job-b")
    row = build.rows[0]
    assert (row.course_code, row.passed_count, row.pending_count) == ("C1", 1, 0)


def test_refresh_department_aborts_when_sources_change(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _MemoryStore()
    sources = _full_sources(store)

    class _Conn:
        def execute(self, statement: Any, params: dict[str, Any] | None = None) -> None:
            return None

        def __enter__(self) -> _Conn:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    class _Engine:
        def begin(self) -> _Conn:
            return _Conn()

    monkeypatch.setattr(refresh, "_relevant_sources_by_department", lambda conn: {2: sources[:1]})
    monkeypatch.setattr(
        refresh,
        "publish_course_performance_mart_sync",
        lambda *a, **k: pytest.fail("must not publish"),
    )
    outcome = refresh._refresh_department(_Engine(), store, 2, sources)  # type: ignore[arg-type]
    assert outcome.status == "SOURCES_CHANGED"
