"""Bước nạp báo ngay các dòng trùng khóa nghiệp vụ nhưng khác nội dung trong cùng tệp."""

from __future__ import annotations

from app.modules.ingestion.business_imports import CONTRACTS
from app.modules.ingestion.services.duplicate_keys import CONFLICT_CODE, DuplicateKeyTracker

MAPPING = {
    "course_code": "Mã học phần",
    "course_name": "Tên học phần",
    "credit_hours": "Số tín chỉ",
    "status": "Trạng thái",
}


def course(code: str, name: str, credits: int = 3) -> dict:
    return {"course_code": code, "course_name": name, "credit_hours": credits, "status": "ACTIVE"}


def tracker() -> DuplicateKeyTracker:
    return DuplicateKeyTracker(CONTRACTS["academic_course"], MAPPING)


def test_same_code_with_different_values_reports_each_differing_column() -> None:
    check = tracker()
    assert (
        check.check(course("ITE 305", "Kiểm thử phần mềm tự động"), "sheet:S:row:6", "S", 6) == []
    )

    issues = check.check(course("ITE 305", "Đồ án chuyên ngành CNTT", 4), "sheet:S:row:24", "S", 24)

    assert {item["field"] for item in issues} == {"course_name", "credit_hours"}
    name = next(item for item in issues if item["field"] == "course_name")
    assert name["code"] == CONFLICT_CODE
    assert name["column"] == "Tên học phần"
    assert (name["sheet"], name["row_number"]) == ("S", 24)
    assert name["previous_locators"] == ["sheet:S:row:6"]
    assert name["previous_row_number"] == 6
    assert name["key_label"] == "Mã học phần: ITE 305"
    assert (name["previous_value"], name["value"]) == (
        "Kiểm thử phần mềm tự động",
        "Đồ án chuyên ngành CNTT",
    )


def test_identical_duplicates_and_distinct_codes_are_allowed() -> None:
    check = tracker()
    assert check.check(course("ITE 301", "A"), "line:2", None, 2) == []
    assert check.check(course("ITE 301", "A"), "line:3", None, 3) == []
    assert check.check(course("ITE 302", "B"), "line:4", None, 4) == []


def test_missing_values_and_missing_key_do_not_count_as_conflicts() -> None:
    check = tracker()
    assert check.check(course("ITE 301", "A"), "line:2", None, 2) == []
    partial = {**course("ITE 301", "A"), "credit_hours": None}
    assert check.check(partial, "line:3", None, 3) == []
    assert check.check({**course("", "B")}, "line:4", None, 4) == []
    assert check.check({**course("", "C")}, "line:5", None, 5) == []


def test_every_later_duplicate_is_compared_with_the_first_row_across_batches() -> None:
    check = tracker()
    check.check(course("ITE 301", "A"), "line:2", None, 2)
    second = check.check(course("ITE 301", "B"), "line:900", None, 900)
    third = check.check(course("ITE 301", "C"), "line:1900", None, 1900)
    assert [item["previous_row_number"] for item in (*second, *third)] == [2, 2]


def test_private_values_are_not_echoed() -> None:
    contract = CONTRACTS["academic_student"]
    mapping = {"student_code": "Mã sinh viên", "full_name": "Họ Và Tên"}
    check = DuplicateKeyTracker(contract, mapping)
    check.check({"student_code": "1", "full_name": "Nguyễn A"}, "line:2", None, 2)
    [issue] = check.check({"student_code": "1", "full_name": "Trần B"}, "line:3", None, 3)
    assert issue["field"] == "full_name"
    assert "value" not in issue
    assert "previous_value" not in issue
