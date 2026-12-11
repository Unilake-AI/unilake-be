from __future__ import annotations

from app.modules.staff.academic_summaries import (
    build_curriculum_summary,
    build_grade_summary,
    letter_of,
)


def _enroll(class_code, course, n, class_id=1):
    return {
        "class_id": class_id,
        "class_code": class_code,
        "course_code": course,
        "course_name": f"Môn {course}",
        "semester_code": "HK1",
        "n": n,
    }


def _grade(class_code, total, letter, n, mid=1.0, final=1.0):
    return {
        "class_code": class_code,
        "midterm_score": mid,
        "final_score": final,
        "total_score": total,
        "letter_grade": letter,
        "n": n,
    }


def test_letter_buckets_and_fallback_from_score():
    assert letter_of("B+", 8.0) == "B"
    assert letter_of(None, 8.6) == "A"
    assert letter_of("", 3.9) == "F"
    assert letter_of(None, None) is None


def test_grade_summary_per_course_and_class_with_gaps():
    summary = build_grade_summary(
        [_enroll("L1", "C1", 10, 1), _enroll("L2", "C1", 10, 2), _enroll("L3", "C2", 5, 3)],
        [
            _grade("L1", 8.0, "B", 6),
            _grade("L1", 3.0, "F", 2),
            _grade("L2", 9.0, "A", 10, mid=None),
            _grade("L3", None, None, 5, final=None),
        ],
        semester_code=None,
        semesters=["HK1"],
        grades_dataset_id=17,
    )
    t = summary.totals
    assert (t.enrolled, t.graded, t.failing, t.missing_midterm, t.missing_final) == (
        25,
        18,
        2,
        10,
        5,
    )
    assert t.letters == {"A": 10, "B": 6, "C": 0, "D": 0, "F": 2}
    c1 = summary.courses[0]
    assert (c1.course_code, c1.enrolled, c1.graded, c1.failing) == ("C1", 20, 18, 2)
    assert [c.class_code for c in c1.classes] == ["L1", "L2"]
    assert c1.classes[0].average == round((8 * 6 + 3 * 2) / 8, 2)
    assert [g.key for g in summary.gaps] == ["missing_total", "missing_parts"]
    assert summary.gaps[0].text.startswith("7/25 lượt đăng ký chưa có điểm")


def test_grade_summary_flags_uniform_grades():
    summary = build_grade_summary(
        [_enroll("L1", "C1", 30)],
        [_grade("L1", 8.0, "B", 30)],
        semester_code="HK1",
        semesters=["HK1"],
        grades_dataset_id=None,
    )
    assert [g.key for g in summary.gaps] == ["uniform"]
    assert "Toàn bộ 30 điểm đều là B (trung bình 8)" in summary.gaps[0].text


def test_curriculum_summary_counts_courses_credits_and_outside_enrollments():
    programs = [
        {
            "program_code": "P1",
            "program_name": "CNTT",
            "faculty_code": "F1",
            "faculty_name": "Khoa 1",
        },
        {
            "program_code": "P2",
            "program_name": "KT",
            "faculty_code": "F2",
            "faculty_name": "Khoa 2",
        },
    ]
    summary = build_curriculum_summary(
        programs,
        [{"curriculum_id": 1, "program_code": "P1"}, {"curriculum_id": 2, "program_code": "P2"}],
        [{"curriculum_id": 1, "course_code": "C1"}, {"curriculum_id": 1, "course_code": "C2"}],
        [
            {"course_code": "C1", "credit_hours": 3},
            {"course_code": "C2", "credit_hours": 2},
            {"course_code": "C3", "credit_hours": 4},
        ],
        [{"program_code": "P1", "n": 5}],
        [
            {"program_code": "P1", "course_code": "C1", "n": 5},
            {"program_code": "P1", "course_code": "C3", "n": 2},
            {"program_code": "P2", "course_code": "C3", "n": 9},  # P2 chưa có khung: không tính
        ],
        curriculum_dataset_id=9,
    )
    p1 = summary.programs[0]
    assert (p1.courses, p1.credits, p1.students, p1.curricula) == (2, 5, 5, 1)
    assert summary.programs_with_courses == 1
    assert summary.unused_courses == 1
    assert summary.outside_enrollments == 2
    assert [g.key for g in summary.gaps] == ["empty_curricula", "outside_enrollments"]


def test_curriculum_summary_without_any_courses_cannot_check_outside():
    summary = build_curriculum_summary(
        [{"program_code": "P1", "program_name": "X", "faculty_code": None, "faculty_name": None}],
        [{"curriculum_id": 1, "program_code": "P1"}],
        [],
        [{"course_code": "C1", "credit_hours": 3}],
        [],
        [{"program_code": "P1", "course_code": "C1", "n": 3}],
        curriculum_dataset_id=None,
    )
    assert summary.outside_enrollments is None
    assert summary.gaps[0].text.startswith("1/1 chương trình chưa có học phần")


def test_curriculum_summary_lists_programs_of_each_course():
    summary = build_curriculum_summary(
        [
            {"program_code": p, "program_name": p, "faculty_code": None, "faculty_name": None}
            for p in ("P1", "P2")
        ],
        [{"curriculum_id": 1, "program_code": "P1"}, {"curriculum_id": 2, "program_code": "P2"}],
        [
            {"curriculum_id": 2, "course_code": "C1", "semester_no": 3},
            {"curriculum_id": 1, "course_code": "C1", "semester_no": None},
        ],
        [
            {"course_code": "C2", "course_name": "Toán", "credit_hours": 2},
            {"course_code": "C1", "course_name": "Lập trình", "credit_hours": 3},
        ],
        [],
        [],
        curriculum_dataset_id=None,
    )
    assert [c.course_code for c in summary.courses] == ["C1", "C2"]
    c1 = summary.courses[0]
    assert (c1.course_name, c1.credits) == ("Lập trình", 3)
    assert [(p.program_code, p.semester_no) for p in c1.placements] == [("P1", None), ("P2", 3)]
    assert summary.courses[1].placements == []
