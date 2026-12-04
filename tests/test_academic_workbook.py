from __future__ import annotations

import csv
from datetime import date
from io import BytesIO, StringIO

import pytest
from openpyxl import Workbook

from app.core.exceptions import AppException
from app.modules.ingestion.services.academic_workbook import read_plan


def workbook(
    *, enrollment_class=20, second_program_id=2, duplicate_enrollment=False, selected=None
):
    book = Workbook()
    book.remove(book.active)
    data = {
        "enrollment": [
            ["student_id", "class_id", "enrollment_date", "enrollment_status"],
            [10, enrollment_class, date(2026, 9, 1), "Registered"],
        ],
        "program": [["program_id", "program_code"], [1, "IT"], [second_program_id, "SE"]],
        "course": [["course_id", "course_code"], [3, "SE101"]],
        "semester": [["semester_id", "semester_code"], [4, "2026-S1"]],
        "admission_year": [["admission_year_id", "year_label"], [5, "2026"]],
        "student": [
            [
                "student_id",
                "student_code",
                "program_id",
                "admission_year_id",
                "full_name",
                "student_status",
            ],
            [10, "0001", 1, 5, "Test Student", "Active"],
        ],
        "class": [
            ["class_id", "class_code", "course_id", "semester_id", "class_status"],
            [20, "C01", 3, 4, "Open"],
        ],
    }
    if duplicate_enrollment:
        data["enrollment"].append(data["enrollment"][1])
    for name, rows in data.items():
        if selected is not None and name not in selected:
            continue
        sheet = book.create_sheet(f"source-{name}")
        for row in rows:
            sheet.append(row)
    buffer = BytesIO()
    book.save(buffer)
    return buffer


def test_prepares_business_codes_in_dependency_order():
    steps, catalog, _ = read_plan(workbook())
    assert [step["sheet"] for step in steps] == [
        "source-student",
        "source-class",
        "source-enrollment",
    ]
    student, section, enrollment = [next(csv.DictReader(StringIO(step["csv"]))) for step in steps]
    assert (student["student_code"], student["program_code"], student["year_label"]) == (
        "0001",
        "IT",
        "2026",
    )
    assert (section["course_code"], section["semester_code"]) == ("SE101", "2026-S1")
    assert (
        enrollment["student_code"],
        enrollment["class_code"],
        enrollment["enrollment_date"],
    ) == (
        "0001",
        "C01",
        "2026-09-01",
    )
    assert "student_id" not in enrollment
    assert "class_id" not in enrollment
    assert catalog["program_code"] == {"IT": "Sheet source-student, dòng 2"}


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"enrollment_class": 21}, "source-enrollment, dòng 2: không tìm thấy class_id"),
        ({"second_program_id": 1}, "source-program, dòng 3: trùng program_id"),
        ({"duplicate_enrollment": True}, "source-enrollment, dòng 3: trùng khóa"),
    ],
)
def test_blocks_missing_references_and_duplicates(options, message):
    with pytest.raises(AppException) as exc:
        read_plan(workbook(**options))
    assert message in exc.value.message


def test_relational_workbook_only_requires_tables_used_by_selected_steps():
    steps, _, _ = read_plan(workbook(selected={"student", "program", "admission_year"}))
    assert [step["import_type"] for step in steps] == ["academic_student"]
