"""Mart `gold.course_class_performance`: kết quả theo lớp học phần, giảng viên và điểm thành phần."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.modules.pipeline.services.gold_course_class_performance import (
    MART_NAME,
    RECIPE_VERSION,
    build_class_performance,
    class_mart_entity,
    publication_statements,
)

MIGRATIONS = Path(__file__).resolve().parents[2] / "infra" / "postgres" / "migrations"


def _source(job_id: str, dataset_id: int = 14) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "dataset_id": dataset_id,
        "source_manifest_ref": {"bucket": "gold", "key": f"gold/production/x/{job_id}/m.json"},
        "publication_status": "PUBLISHED",
    }


def _grade(student: str, klass: str, mid: float | None, final: float | None, total: float | None):
    return {
        "student_code": student,
        "class_code": klass,
        "midterm_score": mid,
        "final_score": final,
        "total_score": total,
        "letter_grade": None,
    }


def _records() -> dict[str, list[dict[str, Any]]]:
    return {
        "course": [{"course_code": "CS101", "course_name": "Nhập môn"}],
        "semester": [{"semester_code": "2025-HK1", "academic_year": "2025-2026"}],
        "class": [
            {"class_code": "L01", "course_code": "CS101", "semester_code": "2025-HK1"},
            {"class_code": "L02", "course_code": "CS101", "semester_code": "2025-HK1"},
        ],
        "enrollment": [
            {"student_code": "SV1", "class_code": "L01", "enrollment_status": "Registered"},
            {"student_code": "SV2", "class_code": "L01", "enrollment_status": "Registered"},
            {"student_code": "SV3", "class_code": "L01", "enrollment_status": "Withdrawn"},
            {"student_code": "SV4", "class_code": "L02", "enrollment_status": "Registered"},
            {"student_code": "SV5", "class_code": "L02", "enrollment_status": "Registered"},
        ],
        "enrollment_grade": [
            _grade("SV1", "L01", 6.0, 2.0, 3.5),
            _grade("SV2", "L01", 7.0, 4.0, 5.0),
            _grade("SV3", "L01", 1.0, 1.0, 1.0),  # đã rút: không tính
            _grade("SV4", "L02", 8.0, 8.0, 8.0),
            _grade("SV5", "L02", None, None, None),  # chưa có điểm
        ],
        "class_lecturer": [
            {"class_code": "L01", "employee_code": "GV9", "is_primary": False},
            {"class_code": "L01", "employee_code": "GV1", "is_primary": True},
            {"class_code": "L02", "employee_code": "GV2", "is_primary": None},
        ],
    }


def test_class_mart_entity_maps_import_names() -> None:
    assert class_mart_entity("import_academic_class_lecturer_v1") == "class_lecturer"
    assert class_mart_entity("import_academic_enrollment_grade_v1") == "enrollment_grade"
    assert class_mart_entity("import_academic_student_v1") is None


def test_build_aggregates_per_class_with_lecturer_and_component_scores() -> None:
    build = build_class_performance([(_source("g1"), _records())])
    rows = {row.class_code: row for row in build.rows}
    l01, l02 = rows["L01"], rows["L02"]

    assert (l01.course_code, l01.semester_code, l01.academic_year) == (
        "CS101",
        "2025-HK1",
        "2025-2026",
    )
    assert l01.total_enrollments == 2  # lượt đã rút bị loại
    assert (l01.graded_count, l01.failed_count, l01.passed_count) == (2, 1, 1)
    assert l01.failure_rate == Decimal("50.0")
    assert l01.avg_midterm_score == Decimal("6.5")
    assert l01.avg_final_score == Decimal("3.0")
    assert l01.primary_lecturer_code == "GV1"
    assert l01.lecturer_codes == ("GV1", "GV9")

    assert l02.total_enrollments == 2
    assert l02.pending_count == 1  # NULL không phải 0, không tính là không đạt
    assert l02.failed_count == 0
    assert l02.failure_rate == Decimal("0.0")
    assert l02.grade_completion_rate == Decimal("50.0")
    assert (l02.midterm_count, l02.avg_midterm_score) == (1, Decimal("8.0"))
    assert l02.primary_lecturer_code == "GV2"  # giảng viên duy nhất của lớp
    assert build.quality_limitations == ()


def test_later_upload_overrides_scores_and_missing_lecturer_sheet_is_noted() -> None:
    first = _records()
    first.pop("class_lecturer")
    second = {"enrollment_grade": [_grade("SV1", "L01", None, 6.0, 6.0)]}
    build = build_class_performance([(_source("g1"), first), (_source("g2", 15), second)])
    l01 = next(r for r in build.rows if r.class_code == "L01")
    assert l01.failed_count == 0
    assert l01.avg_midterm_score == Decimal(
        "6.5"
    )  # điểm giữa kỳ cũ giữ nguyên khi file sau để trống
    assert l01.avg_final_score == Decimal("5.0")
    assert l01.primary_lecturer_code is None
    assert build.source_gold_snapshot_ids == ("g1", "g2")
    assert build.source_dataset_ids == (14, 15)
    assert any("phân công giảng dạy" in note for note in build.quality_limitations)


def test_publication_statements_publish_and_switch_active_snapshot() -> None:
    build = build_class_performance([(_source("g1"), _records())])
    statements = publication_statements(
        owner_department_id=2, build=build, now=datetime(2026, 12, 10, tzinfo=UTC)
    )
    sqls = [sql for sql, _ in statements]
    assert "INSERT INTO app.gold_mart_snapshot" in sqls[0]
    assert statements[0][1]["mart_name"] == MART_NAME
    assert statements[0][1]["recipe_version"] == RECIPE_VERSION
    assert statements[0][1]["row_count"] == 2
    row_params = [p for sql, p in statements if "course_class_performance_history" in sql]
    assert {p["class_code"] for p in row_params} == {"L01", "L02"}
    assert all(p["owner_department_id"] == 2 for p in row_params)
    assert next(p for p in row_params if p["class_code"] == "L01")["lecturer_codes"] == (
        '["GV1", "GV9"]'
    )
    assert "SUPERSEDED" in sqls[-3]
    assert "PUBLISHED" in sqls[-2]
    assert "app.gold_mart_active" in sqls[-1]


def test_migration_grants_ai_reader_only_the_published_view() -> None:
    sql = (MIGRATIONS / "20261212_gold_course_class_performance.sql").read_text()
    assert "GRANT SELECT ON gold.course_class_performance TO ai_gold_reader" in sql
    assert "REVOKE ALL PRIVILEGES ON TABLE gold.course_class_performance_history" in sql
    assert "GRANT SELECT ON gold.course_class_performance_history" not in sql
    upgrade = (MIGRATIONS / "upgrade.psql").read_text()
    assert "\\ir 20261212_gold_course_class_performance.sql" in upgrade
