"""Tóm tắt trang Sinh viên: số đếm theo từng lựa chọn lọc và cảnh báo hồ sơ thiếu."""

from __future__ import annotations

from app.modules.staff.student_summary import build_summary


def _row(n, faculty="CNTT", major="M1", major_name="Kế toán", cohort=None, status="Active"):
    return {
        "faculty_code": faculty,
        "faculty_name": f"Khoa {faculty}",
        "major_code": major,
        "major_name": major_name,
        "year_label": "2026-2027",
        "cohort_code": cohort,
        "cohort_name": f"Lớp {cohort}" if cohort else None,
        "student_status": status,
        "n": n,
    }


def test_counts_and_facets() -> None:
    rows = [
        _row(30, cohort="K1"),
        _row(20),
        _row(10, faculty="KT", major="M2", status="Graduated"),
    ]
    s = build_summary(rows, students_dataset_id=14)

    assert (s.total, s.active, s.without_cohort) == (60, 50, 30)
    assert [(f.value, f.count) for f in s.faculties] == [("CNTT", 50), ("KT", 10)]
    # Hai ngành trùng tên "Kế toán" được thêm mã để phân biệt; ngành biết khoa cha.
    assert [(f.label, f.parent) for f in s.majors] == [
        ("Kế toán (M1)", "CNTT"),
        ("Kế toán (M2)", "KT"),
    ]
    assert [(f.value, f.count, f.parent) for f in s.cohorts] == [("K1", 30, "M1")]
    assert s.students_dataset_id == 14
    assert s.gaps[0].key == "no_cohort"
    assert s.gaps[0].text.startswith("30/60 sinh viên chưa xếp lớp sinh hoạt")


def test_no_gap_when_every_student_has_a_cohort() -> None:
    s = build_summary([_row(5, cohort="K1")])
    assert s.gaps == []
    assert s.majors[0].label == "Kế toán"


def test_empty() -> None:
    s = build_summary([])
    assert (s.total, s.active, s.without_cohort, s.gaps) == (0, 0, 0, [])
