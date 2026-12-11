"""Mart `gold.course_class_performance`: kết quả học tập theo LỚP HỌC PHẦN.

Bổ sung cho `gold.course_performance` (cấp học phần): mỗi dòng là một lớp học phần trong một học
kỳ, kèm giảng viên phụ trách (sheet "Phân công giảng dạy") và điểm giữa kỳ/cuối kỳ trung bình
(sheet "Kết quả học tập"). Dùng để chẩn đoán vì sao một học phần có tỷ lệ không đạt cao.

Đọc các artifact Gold chi tiết của mọi scope academic đang active và đã đồng bộ, gộp theo mã
nghiệp vụ (file công bố sau ghi đè file trước) rồi publish theo phòng sở hữu, cùng cơ chế
`app.gold_mart_snapshot` / `app.gold_mart_active` như mart cấp học phần.

Chạy thủ công: ``python -m app.modules.pipeline.services.gold_course_class_performance [--force]``
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from app.modules.pipeline.services.gold_course_performance_mart import (
    _INSERT_SNAPSHOT_SQL,
    _MARK_PUBLISHED_SQL,
    _SUPERSEDE_PREVIOUS_SQL,
    _SWITCH_ACTIVE_SQL,
    EXCLUDED_ENROLLMENT_STATUSES,
    _is_passing,
    _letter_or_none,
    _pct,
    _to_float_or_none,
)
from app.modules.pipeline.services.gold_course_performance_refresh import (
    _ACTIVE_MART_SQL,
    _ACTIVE_SOURCES_SQL,
    load_source_records,
    merge_records,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from sqlalchemy.engine import Connection, Engine

    from app.modules.pipeline.repositories.silver_storage import SilverObjectStore

logger = logging.getLogger(__name__)

MART_NAME = "gold.course_class_performance"
RECIPE_VERSION = "course-class-performance-v1"
REQUIRED_ENTITIES = frozenset({"course", "semester", "class", "enrollment", "enrollment_grade"})
OPTIONAL_ENTITIES = frozenset({"class_lecturer"})
_ALL_ENTITIES = REQUIRED_ENTITIES | OPTIONAL_ENTITIES

_IMPORT_ENTITY = re.compile(r"^import_academic_(?P<name>[a-z_]+?)_v\d+$")


def class_mart_entity(name: str) -> str | None:
    """`import_academic_class_lecturer_v1` -> `class_lecturer`; entity mart không cần -> None."""
    match = _IMPORT_ENTITY.fullmatch(name)
    base = match["name"] if match else name
    return base if base in _ALL_ENTITIES else None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def _bool(value: Any) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    lowered = str(value).strip().lower()
    if lowered in {"true", "1", "yes", "x", "có", "co"}:
        return True
    if lowered in {"false", "0", "no", "không", "khong"}:
        return False
    return None


def _merge_grades(target: dict[str, dict[str, Any]], records: list[dict[str, Any]]) -> None:
    for record in records:
        student = _text(record.get("student_code"))
        class_code = _text(record.get("class_code"))
        if student is None or class_code is None:
            continue
        values = {
            "midterm_score": record.get("midterm_score"),
            "final_score": record.get("final_score"),
            "total_score": record.get("total_score"),
            "letter_grade": _text(record.get("letter_grade")),
        }
        current = target.setdefault(f"{student}|{class_code}", {})
        current.update({k: v for k, v in values.items() if v is not None})


def _merge_lecturers(target: dict[str, dict[str, Any]], records: list[dict[str, Any]]) -> None:
    for record in records:
        class_code = _text(record.get("class_code"))
        lecturer = _text(record.get("employee_code")) or _text(record.get("lecturer_code"))
        if class_code is None or lecturer is None:
            continue
        values = {
            "class_code": class_code,
            "lecturer_code": lecturer,
            "is_primary": _bool(record.get("is_primary")),
            "teaching_role": _text(record.get("teaching_role")),
        }
        current = target.setdefault(f"{class_code}|{lecturer}", {})
        current.update({k: v for k, v in values.items() if v is not None})


@dataclass
class MergedRecords:
    """Bản ghi đã gộp theo mã nghiệp vụ trên mọi nguồn của một phòng."""

    course: dict[str, dict[str, Any]]
    semester: dict[str, dict[str, Any]]
    klass: dict[str, dict[str, Any]]
    enrollment: dict[str, dict[str, Any]]
    grade: dict[str, dict[str, Any]]
    lecturer: dict[str, dict[str, Any]]

    @classmethod
    def empty(cls) -> MergedRecords:
        return cls({}, {}, {}, {}, {}, {})

    def add(self, entity: str, records: list[dict[str, Any]]) -> None:
        if entity == "enrollment_grade":
            _merge_grades(self.grade, records)
        elif entity == "class_lecturer":
            _merge_lecturers(self.lecturer, records)
        elif entity == "class":
            merge_records(self.klass, entity, records)
        elif entity in {"course", "semester", "enrollment"}:
            merge_records(getattr(self, entity), entity, records)


@dataclass(frozen=True)
class ClassPerformanceRow:
    course_code: str
    course_name: str
    semester_code: str
    academic_year: str
    class_code: str
    primary_lecturer_code: str | None
    lecturer_codes: tuple[str, ...]
    total_enrollments: int
    graded_count: int
    passed_count: int
    failed_count: int
    pending_count: int
    failure_rate: Decimal | None
    grade_completion_rate: Decimal | None
    midterm_count: int
    avg_midterm_score: Decimal | None
    final_count: int
    avg_final_score: Decimal | None
    avg_total_score: Decimal | None


@dataclass(frozen=True)
class ClassPerformanceBuild:
    mart_snapshot_id: str
    rows: tuple[ClassPerformanceRow, ...]
    source_gold_snapshot_ids: tuple[str, ...]
    source_dataset_ids: tuple[int, ...]
    source_manifest_refs: tuple[dict[str, Any], ...]
    quality_limitations: tuple[str, ...]


def _avg(values: list[float]) -> Decimal | None:
    if not values:
        return None
    return Decimal(str(round(sum(values) / len(values), 2)))


def _lecturers_by_class(
    lecturers: Iterable[Mapping[str, Any]],
) -> dict[str, tuple[str | None, tuple[str, ...]]]:
    """class_code -> (giảng viên chính, mọi giảng viên với giảng viên chính đứng đầu)."""
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in lecturers:
        grouped[str(item["class_code"])].append(item)
    result: dict[str, tuple[str | None, tuple[str, ...]]] = {}
    for class_code, items in grouped.items():
        primaries = sorted(str(i["lecturer_code"]) for i in items if i.get("is_primary") is True)
        codes = sorted({str(i["lecturer_code"]) for i in items})
        primary = primaries[0] if primaries else (codes[0] if len(codes) == 1 else None)
        ordered = ([primary] if primary else []) + [c for c in codes if c != primary]
        result[class_code] = (primary, tuple(ordered))
    return result


def compute_class_performance_rows(merged: MergedRecords) -> list[ClassPerformanceRow]:
    """Tổng hợp theo lớp học phần.

    - Bỏ lượt đăng ký đã hủy/rút; NULL không phải 0 và không tính là không đạt.
    - Điểm chữ cũng là kết quả đã ghi nhận (giống `gold.course_performance`).
    - Điểm giữa kỳ/cuối kỳ trung bình chỉ tính trên lượt có điểm đó; không có thì để NULL.
    """
    lecturers = _lecturers_by_class(merged.lecturer.values())
    buckets: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for enrollment in merged.enrollment.values():
        status = str(enrollment.get("enrollment_status") or "").strip().upper()
        if status in EXCLUDED_ENROLLMENT_STATUSES:
            continue
        class_code = str(enrollment.get("class_id"))
        klass = merged.klass.get(class_code)
        if klass is None:
            continue
        course = merged.course.get(str(klass.get("course_id")))
        semester = merged.semester.get(str(klass.get("semester_id")))
        if course is None or semester is None:
            continue
        key = (
            str(semester.get("academic_year") or ""),
            str(semester["semester_code"]),
            str(course["course_code"]),
            class_code,
        )
        bucket = buckets.setdefault(
            key,
            {
                "course_name": str(course.get("course_name") or course["course_code"]),
                "total": 0,
                "graded": 0,
                "passed": 0,
                "failed": 0,
                "midterm": [],
                "final": [],
                "total_score": [],
            },
        )
        bucket["total"] += 1
        grade = merged.grade.get(str(enrollment.get("enrollment_id"))) or {}
        midterm = _to_float_or_none(grade.get("midterm_score"))
        final = _to_float_or_none(grade.get("final_score"))
        total_score = _to_float_or_none(grade.get("total_score"))
        letter = _letter_or_none(grade.get("letter_grade"))
        if midterm is not None:
            bucket["midterm"].append(midterm)
        if final is not None:
            bucket["final"].append(final)
        if total_score is not None:
            bucket["total_score"].append(total_score)
        if total_score is None and letter is None:
            continue
        bucket["graded"] += 1
        bucket["passed" if _is_passing(total_score, letter) else "failed"] += 1

    rows: list[ClassPerformanceRow] = []
    for (year, semester_code, course_code, class_code), b in sorted(buckets.items()):
        primary, codes = lecturers.get(class_code, (None, ()))
        rows.append(
            ClassPerformanceRow(
                course_code=course_code,
                course_name=b["course_name"],
                semester_code=semester_code,
                academic_year=year,
                class_code=class_code,
                primary_lecturer_code=primary,
                lecturer_codes=codes,
                total_enrollments=b["total"],
                graded_count=b["graded"],
                passed_count=b["passed"],
                failed_count=b["failed"],
                pending_count=b["total"] - b["graded"],
                failure_rate=_pct(b["failed"], b["passed"] + b["failed"]),
                grade_completion_rate=_pct(b["graded"], b["total"]),
                midterm_count=len(b["midterm"]),
                avg_midterm_score=_avg(b["midterm"]),
                final_count=len(b["final"]),
                avg_final_score=_avg(b["final"]),
                avg_total_score=_avg(b["total_score"]),
            )
        )
    return rows


def build_class_performance(
    sources: Iterable[tuple[Mapping[str, Any], Mapping[str, list[dict[str, Any]]]]],
) -> ClassPerformanceBuild:
    """Build mart từ (nguồn, bản ghi theo entity) đã sắp theo thời điểm công bố."""
    merged = MergedRecords.empty()
    job_ids: list[str] = []
    dataset_ids: set[int] = set()
    manifest_refs: list[dict[str, Any]] = []
    limitations: list[str] = []
    covered: set[str] = set()
    for source, records_by_entity in sources:
        job_ids.append(str(source["job_id"]))
        dataset_ids.add(int(source["dataset_id"]))
        ref = source["source_manifest_ref"]
        manifest_refs.append(json.loads(ref) if isinstance(ref, str) else dict(ref))
        if source.get("publication_status") == "PUBLISHED_WITH_QUARANTINE":
            limitations.append(
                f"Bộ dữ liệu {source['dataset_id']} được công bố sau khi loại các dòng lỗi."
            )
        for entity, records in records_by_entity.items():
            covered.add(entity)
            merged.add(entity, records)

    rows = compute_class_performance_rows(merged)
    if "class_lecturer" not in covered:
        limitations.append("Chưa có dữ liệu phân công giảng dạy nên chưa rõ giảng viên phụ trách.")
    elif any(r.primary_lecturer_code is None for r in rows):
        missing = sum(1 for r in rows if r.primary_lecturer_code is None)
        limitations.append(f"{missing} lớp học phần chưa xác định được giảng viên chính.")
    if rows and not any(r.midterm_count or r.final_count for r in rows):
        limitations.append("File kết quả học tập chưa có điểm giữa kỳ hoặc điểm cuối kỳ.")
    return ClassPerformanceBuild(
        mart_snapshot_id=str(uuid.uuid4()),
        rows=tuple(rows),
        source_gold_snapshot_ids=tuple(sorted(set(job_ids))),
        source_dataset_ids=tuple(sorted(dataset_ids)),
        source_manifest_refs=tuple(manifest_refs),
        quality_limitations=tuple(limitations),
    )


_INSERT_ROW_SQL = """
    INSERT INTO gold.course_class_performance_history (
        mart_snapshot_id, owner_department_id, course_code, course_name, semester_code,
        academic_year, class_code, primary_lecturer_code, lecturer_codes, total_enrollments,
        graded_count, passed_count, failed_count, pending_count, failure_rate,
        grade_completion_rate, midterm_count, avg_midterm_score, final_count,
        avg_final_score, avg_total_score
    ) VALUES (
        :mart_snapshot_id, :owner_department_id, :course_code, :course_name, :semester_code,
        :academic_year, :class_code, :primary_lecturer_code, CAST(:lecturer_codes AS jsonb),
        :total_enrollments, :graded_count, :passed_count, :failed_count, :pending_count,
        :failure_rate, :grade_completion_rate, :midterm_count, :avg_midterm_score,
        :final_count, :avg_final_score, :avg_total_score
    )
"""


def publication_statements(
    *, owner_department_id: int, build: ClassPerformanceBuild, now: datetime
) -> list[tuple[str, dict[str, Any]]]:
    """Các câu lệnh công bố một snapshot; chạy trong cùng một transaction."""
    snapshot_id = build.mart_snapshot_id
    scope = {
        "mart_name": MART_NAME,
        "owner_department_id": owner_department_id,
        "mart_snapshot_id": snapshot_id,
    }
    statements: list[tuple[str, dict[str, Any]]] = [
        (
            _INSERT_SNAPSHOT_SQL,
            {
                **scope,
                "recipe_version": RECIPE_VERSION,
                "source_gold_snapshot_ids": json.dumps(list(build.source_gold_snapshot_ids)),
                "source_dataset_ids": json.dumps(list(build.source_dataset_ids)),
                "source_manifest_refs": json.dumps(list(build.source_manifest_refs)),
                "row_count": len(build.rows),
                "quality_limitations": json.dumps(list(build.quality_limitations)),
                "created_at": now,
            },
        )
    ]
    for row in build.rows:
        params = {k: v for k, v in row.__dict__.items() if k != "lecturer_codes"}
        params.update(
            mart_snapshot_id=snapshot_id,
            owner_department_id=owner_department_id,
            lecturer_codes=json.dumps(list(row.lecturer_codes)),
        )
        statements.append((_INSERT_ROW_SQL, params))
    statements.append((_SUPERSEDE_PREVIOUS_SQL, scope))
    statements.append((_MARK_PUBLISHED_SQL, {"published_at": now, "mart_snapshot_id": snapshot_id}))
    statements.append((_SWITCH_ACTIVE_SQL, {**scope, "updated_at": now}))
    return statements


@dataclass(frozen=True)
class ClassPerformanceOutcome:
    owner_department_id: int
    status: str  # PUBLISHED | UNCHANGED | INCOMPLETE | SOURCES_CHANGED
    mart_snapshot_id: str | None = None
    row_count: int = 0
    missing_entities: tuple[str, ...] = ()


def _source_entities(source: Mapping[str, Any]) -> frozenset[str]:
    counts = source.get("entity_counts") or {}
    if isinstance(counts, str):
        counts = json.loads(counts)
    return frozenset(e for name in counts if (e := class_mart_entity(name)) is not None)


def _sources_by_department(conn: Connection) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in conn.execute(text(_ACTIVE_SOURCES_SQL)).mappings():
        source = dict(row)
        entities = _source_entities(source)
        if entities:
            source["entities"] = entities
            grouped[int(source["owner_department_id"])].append(source)
    return grouped


def _active_fingerprints(conn: Connection) -> dict[int, tuple[str, list[str]]]:
    result: dict[int, tuple[str, list[str]]] = {}
    for row in conn.execute(text(_ACTIVE_MART_SQL), {"mart_name": MART_NAME}).mappings():
        ids = row["source_gold_snapshot_ids"]
        if isinstance(ids, str):
            ids = json.loads(ids)
        result[int(row["owner_department_id"])] = (str(row["recipe_version"]), sorted(ids or []))
    return result


def _refresh_department(
    engine: Engine, store: SilverObjectStore, department_id: int, sources: list[dict[str, Any]]
) -> ClassPerformanceOutcome:
    job_ids = sorted(str(s["job_id"]) for s in sources)
    # Nguồn đã sắp theo thời điểm tạo job, nên file công bố sau ghi đè file trước.
    build = build_class_performance(
        (source, load_source_records(store, source, class_mart_entity)) for source in sources
    )
    with engine.begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": f"{MART_NAME}:{department_id}"},
        )
        current = _sources_by_department(conn).get(department_id, [])
        if sorted(str(s["job_id"]) for s in current) != job_ids:
            return ClassPerformanceOutcome(department_id, "SOURCES_CHANGED")
        for sql, params in publication_statements(
            owner_department_id=department_id, build=build, now=datetime.now(UTC)
        ):
            conn.execute(text(sql), params)
    return ClassPerformanceOutcome(
        department_id, "PUBLISHED", build.mart_snapshot_id, len(build.rows)
    )


def refresh_course_class_performance(
    engine: Engine, store: SilverObjectStore, *, force: bool = False
) -> list[ClassPerformanceOutcome]:
    """Build lại mart cho phòng nào có nguồn Gold active khác với snapshot đang active."""
    with engine.connect() as conn:
        grouped = _sources_by_department(conn)
        active = _active_fingerprints(conn)
    outcomes: list[ClassPerformanceOutcome] = []
    for department_id, sources in sorted(grouped.items()):
        covered = frozenset().union(*(s["entities"] for s in sources))
        missing = tuple(sorted(REQUIRED_ENTITIES - covered))
        if missing:
            outcomes.append(
                ClassPerformanceOutcome(department_id, "INCOMPLETE", missing_entities=missing)
            )
            continue
        job_ids = sorted(str(s["job_id"]) for s in sources)
        if not force and active.get(department_id) == (RECIPE_VERSION, job_ids):
            outcomes.append(ClassPerformanceOutcome(department_id, "UNCHANGED"))
            continue
        outcomes.append(_refresh_department(engine, store, department_id, sources))
    return outcomes


def refresh_course_class_performance_safely(engine: Engine) -> list[ClassPerformanceOutcome]:
    """Dùng trong worker: lỗi làm mới mart không được làm dừng vòng xử lý Gold."""
    from app.core.config import settings
    from app.modules.pipeline.repositories.silver_storage import MinioSilverStore
    from app.providers import gold_writer_client

    try:
        store = MinioSilverStore(gold_writer_client(), settings.minio_bucket_gold)
        outcomes = refresh_course_class_performance(engine, store)
    except Exception as exc:
        logger.warning(
            "Chưa làm mới được mart kết quả theo lớp học phần (%s: %s)", type(exc).__name__, exc
        )
        return []
    for outcome in outcomes:
        if outcome.status == "PUBLISHED":
            logger.info(
                "Đã công bố mart kết quả theo lớp học phần cho phòng %s: %s dòng (snapshot %s)",
                outcome.owner_department_id,
                outcome.row_count,
                outcome.mart_snapshot_id,
            )
    return outcomes


def _main(argv: list[str] | None = None) -> int:
    import argparse

    from sqlalchemy import URL, create_engine

    from app.core.config import settings
    from app.modules.pipeline.repositories.silver_storage import MinioSilverStore
    from app.providers import gold_writer_client

    parser = argparse.ArgumentParser(description="Build lại gold.course_class_performance.")
    parser.add_argument("--force", action="store_true", help="Build lại dù nguồn không đổi")
    args = parser.parse_args(argv)
    engine = create_engine(
        URL.create(
            "postgresql+psycopg",
            username=settings.db_user,
            password=settings.db_password,
            host=settings.db_host,
            port=settings.db_port,
            database=settings.db_name,
        ),
        pool_pre_ping=True,
    )
    try:
        store = MinioSilverStore(gold_writer_client(), settings.minio_bucket_gold)
        outcomes = refresh_course_class_performance(engine, store, force=args.force)
    finally:
        engine.dispose()
    if not outcomes:
        print("Chưa có nguồn Gold Đào tạo nào đang active và đã đồng bộ.")
    for outcome in outcomes:
        line = f"Phòng {outcome.owner_department_id}: {outcome.status}"
        if outcome.status == "PUBLISHED":
            line += f" ({outcome.row_count} dòng, snapshot {outcome.mart_snapshot_id})"
        if outcome.missing_entities:
            line += f" - thiếu {', '.join(outcome.missing_entities)}"
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
