"""Số liệu trang tổng quan Phòng Đào tạo: tổng hợp đúng, so với kỳ trước, đúng ngưỡng dùng chung."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.core.academic_thresholds import FAILURE_RATE_ALERT_PCT
from app.modules.ai.decision_engine.registry import ACAD_FAILURE_RATE_ALERT_PCT
from app.modules.manager.analytics_schemas import AcademicPeriod
from app.repositories.manager_course_results_repo import (
    build_response,
    period_label,
    sort_periods,
    summarize,
)


def _course(
    code: str, failed: int, graded: int, enrolled: int, period=("2025-2026", "HK1")
) -> dict[str, Any]:
    return {
        "course_code": code,
        "course_name": f"Học phần {code}",
        "academic_year": period[0],
        "semester_code": period[1],
        "total_enrollments": enrolled,
        "graded_count": graded,
        "passed_count": graded - failed,
        "failed_count": failed,
        "pending_count": enrolled - graded,
        "failure_rate": Decimal(str(round(failed * 100 / graded, 1))) if graded else None,
        "grade_completion_rate": Decimal(str(round(graded * 100 / enrolled, 1))),
        "published_at": None,
    }


def test_threshold_shared_with_ai() -> None:
    assert ACAD_FAILURE_RATE_ALERT_PCT == FAILURE_RATE_ALERT_PCT == 25.0


def test_period_label_and_order() -> None:
    assert period_label("2026-2027", "HK1-2026-2027") == "HK1 · 2026-2027"
    assert period_label("2025-2026", "HK2") == "HK2 · 2025-2026"
    periods = sort_periods([("2025-2026", "HK1"), ("2025-2026", "HK2"), ("2024-2025", "HK2")])
    assert [p.label for p in periods] == ["HK2 · 2025-2026", "HK1 · 2025-2026", "HK2 · 2024-2025"]


def test_summary_is_weighted_not_average_of_rates() -> None:
    summary = summarize([_course("A", 10, 20, 20), _course("B", 0, 80, 100)])
    assert summary is not None
    # 10/100 lượt có điểm, không phải (50% + 0%) / 2.
    assert summary.failure_rate == 10.0
    assert summary.grade_completion_rate == round(100 * 100 / 120, 1)
    assert summary.courses_above_alert == 1
    assert summary.courses_below_completion_target == 1
    assert summarize([]) is None


def test_build_response_sorts_courses_and_compares_previous_period() -> None:
    periods = sort_periods([("2025-2026", "HK2"), ("2025-2026", "HK1")])
    current, previous = periods
    rows = [
        _course("A", 1, 20, 20, ("2025-2026", "HK2")),
        _course("B", 8, 20, 20, ("2025-2026", "HK2")),
        _course("A", 2, 20, 20, ("2025-2026", "HK1")),
    ]
    classes = [
        {
            "course_code": "B",
            "class_code": "B-01",
            "primary_lecturer_code": "GV1",
            "graded_count": 10,
            "failed_count": 1,
            "pending_count": 0,
            "failure_rate": 10,
            "grade_completion_rate": 100,
            "midterm_count": 10,
            "avg_midterm_score": Decimal("6.0"),
            "final_count": 10,
            "avg_final_score": 4,
        },
        {
            "course_code": "B",
            "class_code": "B-02",
            "primary_lecturer_code": "GV2",
            "graded_count": 10,
            "failed_count": 7,
            "pending_count": 0,
            "failure_rate": 70,
            "grade_completion_rate": 100,
            "midterm_count": 30,
            "avg_midterm_score": 7,
            "final_count": 30,
            "avg_final_score": 5,
        },
    ]
    resp = build_response(
        periods=periods, period=current, previous=previous, course_rows=rows, class_rows=classes
    )
    assert [c.course_code for c in resp.courses] == ["B", "A"]
    b = resp.courses[0]
    assert b.class_count == 2
    # Trung bình có trọng số theo số lượt có điểm thành phần.
    assert b.avg_midterm_score == 6.75
    assert b.avg_final_score == 4.75
    assert [c.class_code for c in resp.classes] == ["B-02", "B-01"]
    assert resp.summary.failure_rate == 22.5
    assert resp.previous_period == previous
    assert resp.previous_summary.failure_rate == 10.0
    assert resp.alert_failure_rate == 25.0


def test_build_response_without_previous_data() -> None:
    periods = sort_periods([("2025-2026", "HK1")])
    resp = build_response(
        periods=periods,
        period=periods[0],
        previous=None,
        course_rows=[_course("A", 0, 10, 10)],
        class_rows=[],
    )
    assert resp.previous_period is None
    assert resp.previous_summary is None
    assert resp.courses[0].avg_midterm_score is None


def test_faculty_totals_are_weighted_and_unmapped_counted() -> None:
    periods = sort_periods([("2025-2026", "HK1")])
    rows = [
        _course("A", 10, 20, 20),
        _course("B", 0, 80, 80),
        _course("C", 1, 10, 10),
        _course("D", 0, 10, 10),
    ]
    resp = build_response(
        periods=periods,
        period=periods[0],
        previous=None,
        course_rows=rows,
        class_rows=[],
        faculty_by_course={
            "A": ("CNTT", "Khoa Công nghệ"),
            "B": ("CNTT", "Khoa Công nghệ"),
            "C": ("KT", "Khoa Kinh tế"),
        },
    )
    faculties = {f.faculty_code: f for f in resp.faculties}
    # 10/100 lượt có điểm, không phải trung bình (50% + 0%) / 2.
    assert faculties["CNTT"].failure_rate == 10.0
    assert faculties["CNTT"].course_count == 2
    assert faculties["CNTT"].courses_above_alert == 1
    assert faculties["KT"].failure_rate == 10.0
    assert resp.unmapped_course_count == 1
    assert next(c for c in resp.courses if c.course_code == "D").faculty_code is None


def test_faculty_by_student_when_no_course_is_mapped() -> None:
    periods = sort_periods([("2025-2026", "HK1")])
    rows = [
        {
            "faculty_code": "CNTT",
            "faculty_name": "Khoa CNTT",
            "course_code": "A",
            "total_enrollments": 10,
            "graded_count": 10,
            "failed_count": 3,
        },
        {
            "faculty_code": "CNTT",
            "faculty_name": "Khoa CNTT",
            "course_code": "B",
            "total_enrollments": 10,
            "graded_count": 10,
            "failed_count": 0,
        },
        {
            "faculty_code": "KT",
            "faculty_name": "Khoa KT",
            "course_code": "A",
            "total_enrollments": 5,
            "graded_count": 4,
            "failed_count": 0,
        },
    ]
    resp = build_response(
        periods=periods,
        period=periods[0],
        previous=None,
        course_rows=[_course("A", 3, 15, 14), _course("B", 0, 10, 10)],
        class_rows=[],
        student_faculty_rows=rows,
    )
    assert resp.faculty_basis == "student"
    cntt = next(f for f in resp.faculties if f.faculty_code == "CNTT")
    assert (cntt.course_count, cntt.graded_count, cntt.failure_rate) == (2, 20, 15.0)
    assert cntt.courses_above_alert == 1  # học phần A: 3/10 = 30%
    assert resp.faculties[0].faculty_code == "CNTT"  # tỷ lệ không đạt cao nhất lên đầu


def test_course_faculty_wins_over_student_faculty() -> None:
    periods = sort_periods([("2025-2026", "HK1")])
    resp = build_response(
        periods=periods,
        period=periods[0],
        previous=None,
        course_rows=[_course("A", 1, 10, 10)],
        class_rows=[],
        faculty_by_course={"A": ("CNTT", "Khoa CNTT")},
        student_faculty_rows=[
            {
                "faculty_code": "KT",
                "faculty_name": "Khoa KT",
                "course_code": "A",
                "total_enrollments": 10,
                "graded_count": 10,
                "failed_count": 1,
            },
        ],
    )
    assert resp.faculty_basis == "course"
    assert [f.faculty_code for f in resp.faculties] == ["CNTT"]


def test_score_bands_and_lecturer_names() -> None:

    period = AcademicPeriod(academic_year="2026-2027", semester_code="HK1", label="HK1")
    base = {
        "academic_year": "2026-2027",
        "semester_code": "HK1",
        "total_enrollments": 10,
        "graded_count": 10,
        "passed_count": 8,
        "failed_count": 2,
        "pending_count": 0,
        "failure_rate": 20,
        "grade_completion_rate": 100,
    }
    resp = build_response(
        periods=[period],
        period=period,
        previous=None,
        course_rows=[{**base, "course_code": "A"}, {**base, "course_code": "B"}],
        class_rows=[{"course_code": "A", "class_code": "A-01", "primary_lecturer_code": "GV1"}],
        score_rows=[
            {"course_code": "A", "scored_count": 4, "avg_total_score": 6, "band_a": 1, "band_f": 3},
            {"course_code": "B", "scored_count": 6, "avg_total_score": 8.5, "band_b": 6},
            {"course_code": "OTHER", "scored_count": 99, "avg_total_score": 1, "band_f": 99},
        ],
        lecturer_names={"GV1": "Nguyễn Văn An"},
    )
    assert [(b.key, b.count) for b in resp.score_bands] == [
        ("A", 1),
        ("B", 6),
        ("C", 0),
        ("D", 0),
        ("F", 3),
    ]
    assert resp.scored_count == 10
    assert resp.avg_total_score == 7.5  # (4*6 + 6*8.5) / 10
    by_code = {c.course_code: c for c in resp.courses}
    assert (by_code["A"].scored_count, by_code["A"].avg_total_score) == (4, 6.0)
    assert resp.classes[0].lecturer_name == "Nguyễn Văn An"


def test_no_scores_means_no_bands() -> None:

    period = AcademicPeriod(academic_year="2026-2027", semester_code="HK1", label="HK1")
    resp = build_response(
        periods=[period], period=period, previous=None, course_rows=[], class_rows=[]
    )
    assert resp.score_bands == []
    assert resp.avg_total_score is None
