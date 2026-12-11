"""Mart `gold.academic_entity_counts`: đếm mã nghiệp vụ không trùng giữa các file đã công bố."""

from __future__ import annotations

from datetime import UTC, datetime

from app.modules.pipeline.services.gold_academic_entity_counts import (
    MART_NAME,
    RECIPE_VERSION,
    build_entity_counts,
    countable_entity,
    entity_key,
    publication_statements,
)


def _source(job_id: str, dataset_id: int = 14) -> dict[str, object]:
    return {
        "job_id": job_id,
        "dataset_id": dataset_id,
        "source_manifest_ref": {"bucket": "gold", "key": f"gold/production/x/{job_id}/m.json"},
    }


def test_countable_entity_maps_import_names() -> None:
    assert countable_entity("import_academic_student_v1") == "student"
    assert countable_entity("import_academic_faculty_v2") == "faculty"
    assert countable_entity("import_academic_faculty_v1") == "faculty"
    assert countable_entity("import_academic_class_lecturer_v1") is None
    assert countable_entity("import_academic_enrollment_grade_v1") is None


def test_entity_key_requires_every_code() -> None:
    assert entity_key("enrollment", {"student_code": "SV1", "class_code": "L1"}) == "SV1|L1"
    assert entity_key("enrollment", {"student_code": "SV1", "class_code": " "}) is None
    assert entity_key("student", {"student_code": " SV1 "}) == "SV1"


def test_same_list_uploaded_twice_is_counted_once() -> None:
    students = [{"student_code": f"SV{i}"} for i in range(100)]
    build = build_entity_counts(
        [
            (_source("g1"), {"student": students, "course": [{"course_code": "C1"}]}),
            (
                _source("g2"),
                {
                    "student": [*students, {"student_code": "SV-NEW"}, {"student_code": None}],
                    "course": [{"course_code": "C1"}, {"course_code": "C2"}],
                },
            ),
        ]
    )
    rows = {row.entity: row for row in build.rows}
    assert rows["student"].distinct_count == 101
    assert rows["student"].source_upload_count == 2
    assert rows["course"].distinct_count == 2
    assert build.source_gold_snapshot_ids == ("g1", "g2")
    assert build.source_dataset_ids == (14,)
    assert any("thiếu mã" in note and "student: 1" in note for note in build.quality_limitations)


def test_publication_statements_publish_and_switch_active_snapshot() -> None:
    build = build_entity_counts([(_source("g1"), {"student": [{"student_code": "SV1"}]})])
    statements = publication_statements(
        owner_department_id=2, build=build, now=datetime(2026, 12, 10, tzinfo=UTC)
    )
    sqls = [sql for sql, _ in statements]
    assert "INSERT INTO app.gold_mart_snapshot" in sqls[0]
    assert statements[0][1]["mart_name"] == MART_NAME
    assert statements[0][1]["recipe_version"] == RECIPE_VERSION
    assert "gold.academic_entity_count_history" in sqls[1]
    assert statements[1][1]["distinct_count"] == 1
    assert "SUPERSEDED" in sqls[-3]
    assert "PUBLISHED" in sqls[-2]
    assert "app.gold_mart_active" in sqls[-1]
