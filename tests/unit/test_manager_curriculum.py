from __future__ import annotations

from decimal import Decimal

from app.repositories.manager_curriculum_repo import build_response


def _program(code: str, students: int, courses: int = 0, status: str = "ACTIVE") -> dict:
    return {
        "program_code": code,
        "program_name": f"Chương trình {code}",
        "major_name": "Ngành",
        "faculty_name": "Khoa",
        "degree_level": "Bachelor",
        "duration_years": Decimal("4.0"),
        "status": status,
        "curriculum_count": 1,
        "current_curriculum": "2026",
        "course_count": courses,
        "required_course_count": courses,
        "total_credits": courses * 3,
        "student_count": students,
        "active_student_count": students,
    }


def test_summary_and_order() -> None:
    resp = build_response(
        [_program("B", 0), _program("A", 10, courses=40), _program("C", 5, status="INACTIVE")],
        {"curriculum_count": 3, "curricula_without_courses": 2},
        {"course_count": 50, "courses_without_curriculum": 10},
    )
    assert [p.program_code for p in resp.programs] == ["A", "C", "B"]
    assert resp.programs[0].duration_years == 4.0
    assert resp.programs[0].total_credits == 120
    s = resp.summary
    assert (s.program_count, s.active_program_count, s.programs_with_students) == (3, 2, 2)
    assert (s.curricula_without_courses, s.courses_without_curriculum, s.student_count) == (
        2,
        10,
        15,
    )


def test_empty() -> None:
    resp = build_response([], {}, {})
    assert resp.programs == []
    assert resp.summary.program_count == 0
