"""Báo cáo kết quả học tập học kỳ: cùng số liệu với Tổng quan, kết luận do code tạo, PDF tải được."""

from __future__ import annotations

from datetime import UTC, datetime

from tests.unit.test_manager_course_results import _course

from app.modules.manager.analytics_schemas import DataCheckItem
from app.modules.manager.semester_report import build_semester_report, render_pdf
from app.repositories.manager_course_results_repo import build_response, sort_periods

NOW = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)


def _results(rows, previous_rows=(), faculties=None, classes=()):
    periods = sort_periods([("2025-2026", "HK2"), ("2025-2026", "HK1")])
    current = [_course(*r, period=("2025-2026", "HK2")) for r in rows]
    previous = [_course(*r, period=("2025-2026", "HK1")) for r in previous_rows]
    return build_response(
        periods=periods,
        period=periods[0],
        previous=periods[1] if previous else None,
        course_rows=current + previous,
        class_rows=list(classes),
        faculty_by_course=faculties or {},
    )


def _check(check_id: str, affected: int, total: int) -> DataCheckItem:
    return DataCheckItem(
        check_id=check_id,
        category="completeness",
        title="?",
        problem_label="học phần chưa gắn chương trình đào tạo",
        unit="học phần",
        affected=affected,
        total=total,
        impact=["Số liệu theo khoa"],
        fix_hint="Nhập khung chương trình.",
    )


def test_report_concludes_with_problems_and_trend() -> None:
    results = _results(
        rows=[("A", 15, 40, 40), ("B", 2, 40, 50), ("C", 0, 20, 20)],
        previous_rows=[("A", 5, 40, 40), ("B", 0, 40, 40)],
        faculties={"A": ("CNTT", "Khoa Công nghệ"), "B": ("CNTT", "Khoa Công nghệ")},
    )
    report = build_semester_report(
        results,
        [_check("course_without_curriculum", 1, 3), _check("class_over_capacity", 2, 10)],
        department="Phòng Đào tạo",
        now=NOW,
    )
    # 17 trượt / 100 lượt có điểm; kỳ trước 5/80 = 6,25% -> 6,2 (làm tròn) -> giảm 10,8 điểm.
    assert report.conclusion[0].startswith("Tỷ lệ đạt chung 83% (83/100 lượt có điểm), giảm")
    assert "so với HK1 · 2025-2026" in report.conclusion[0]
    assert report.conclusion[1] == (
        "1/3 học phần có tỷ lệ đạt dưới 75% cần rà soát, thấp nhất là Học phần A (A) (62,5%)."
    )
    assert report.conclusion[2] == (
        "Điểm đã nhập 90,9%, đạt mục tiêu 90%; còn 10 lượt chưa có điểm."
    )
    courses = report.sections[0]
    assert [b.count for b in courses.bands] == [1, 1, 0, 1]
    assert [r[0] for r in courses.table.rows] == ["Học phần A (A)", "Học phần B (B)"]
    faculties = report.sections[1]
    assert faculties.table.rows[0][0] == "Khoa Công nghệ"
    assert faculties.table.note == "1 học phần chưa gắn khoa không được tính."
    # Chỉ cảnh báo dữ liệu ảnh hưởng tới báo cáo này.
    assert report.data_warnings == [
        "1/3 học phần chưa gắn chương trình đào tạo: ảnh hưởng tới Số liệu theo khoa."
    ]


def test_report_all_pass_and_faculty_filter() -> None:
    results = _results(
        rows=[("A", 0, 10, 10), ("B", 0, 10, 10)],
        faculties={"A": ("CNTT", "Khoa Công nghệ"), "B": ("KT", "Khoa Kinh tế")},
    )
    report = build_semester_report(
        results, [], department="Phòng Đào tạo", faculty_code="KT", now=NOW
    )
    assert report.faculty_label == "Khoa Kinh tế"
    assert report.kpis[0].value == "1"
    assert report.conclusion[1] == "Cả 1 học phần đều đạt 100%; không có học phần cần rà soát."
    assert report.sections[0].table.rows == []
    assert report.sections[0].table.empty_text == "Không học phần nào có sinh viên không đạt."


def test_pdf_renders_vietnamese_report() -> None:
    results = _results(rows=[("A", 3, 10, 12)])
    content = render_pdf(build_semester_report(results, [], department="Phòng Đào tạo", now=NOW))
    assert content.startswith(b"%PDF")
    assert len(content) > 5_000
