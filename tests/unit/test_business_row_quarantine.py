"""Bronze chỉ chặn lỗi định dạng; lỗi nghiệp vụ theo dòng được cách ly ở Silver (nạp thường)."""

from __future__ import annotations

from types import SimpleNamespace

from app.modules.ingestion.business_imports import CONTRACTS, ImportOptions, fingerprint
from app.modules.ingestion.services.uploads import is_row_issue
from app.modules.pipeline.services import business_import_profile as profiles


def profile_for(contract_name: str, mapping: dict[str, str]) -> SimpleNamespace:
    contract = CONTRACTS[contract_name]
    return SimpleNamespace(
        domain=contract.domain,
        entity=contract.entity,
        source_system_id=1,
        business_import={
            "options": ImportOptions(import_type=contract.name).metadata(),
            "field_mapping": mapping,
            "contract_fingerprint": fingerprint(contract.describe()),
        },
    )


def batch_of(rows: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(
        records=rows,
        record_locators=[f"sheet:Học phần:row:{index}" for index in range(2, len(rows) + 2)],
    )


COURSE = {name: name for name in ("course_code", "course_name", "credit_hours", "status")}


def course(code: str, name: str, hours: object = 3) -> dict:
    return {"course_code": code, "course_name": name, "credit_hours": hours, "status": "ACTIVE"}


def test_business_upload_quarantines_bad_values_and_both_duplicate_rows() -> None:
    rows = [
        course("ITE 301", "A"),
        course("ITE 302", "B", "abc"),
        course("ITE 303", "C"),
        course("ITE 301", "Khác"),
    ]
    result = profiles.assess_operational_fields(
        profile_for("academic_course", COURSE), batch_of(rows), quarantine_rows=True
    )

    assert not result.blockers
    assert set(result.quarantined) == {
        "sheet:Học phần:row:2",
        "sheet:Học phần:row:3",
        "sheet:Học phần:row:5",
    }
    [bad] = result.quarantined["sheet:Học phần:row:3"]
    assert (bad["code"], bad["target_field"], bad["value"]) == (
        "IMPORT_VALUE_INVALID",
        "credit_hours",
        "abc",
    )
    assert bad["disposition"] == "QUARANTINED"
    [later] = result.quarantined["sheet:Học phần:row:5"]
    assert later["code"] == "IMPORT_CONFLICTING_ROWS"
    assert later["related_locator"] == "sheet:Học phần:row:2"
    assert set(result.fields[CONTRACTS["academic_course"].entity]) == {"sheet:Học phần:row:4"}


def test_without_quarantine_rows_the_old_blocking_behaviour_is_unchanged() -> None:
    result = profiles.assess_operational_fields(
        profile_for("academic_course", COURSE), batch_of([course("ITE 302", "B", "abc")])
    )
    assert not result.quarantined
    assert [item["code"] for item in result.blockers] == ["IMPORT_VALUE_INVALID"]


def test_private_values_are_not_copied_into_quarantine_records() -> None:
    mapping = {
        "student_code": "Mã sinh viên",
        "full_name": "Họ Và Tên",
        "date_of_birth": "Ngày sinh",
        "program_code": "Mã chương trình",
        "year_label": "Năm nhập học",
        "student_status": "Trạng thái sinh viên",
    }
    row = {
        "Mã sinh viên": "SV1",
        "Họ Và Tên": "Nguyễn A",
        "Ngày sinh": "không phải ngày",
        "Mã chương trình": "7480201",
        "Năm nhập học": "2025-2026",
        "Trạng thái sinh viên": "Đang học",
    }
    result = profiles.assess_operational_fields(
        profile_for("academic_student", mapping), batch_of([row]), quarantine_rows=True
    )
    [issue] = result.quarantined["sheet:Học phần:row:2"]
    assert issue["target_field"] == "date_of_birth"
    assert issue["value"] is None


def test_reference_issues_map_back_to_silver_locators(monkeypatch) -> None:
    def fake(connection, contract, options, layout, revision, **kwargs):
        assert layout.sample_locations == [("Lớp", 2), ("Lớp", 3)]
        return [
            {
                "code": "IMPORT_REFERENCE_SAMPLE_MISSING",
                "field": "course_code",
                "column": "Mã học phần",
                "sheet": "Lớp",
                "row_number": 3,
                "value": "XX 999",
            }
        ]

    monkeypatch.setattr(
        "app.modules.ingestion.services.reference_preview.evaluate_reference_sample", fake
    )
    batch = SimpleNamespace(
        records=[{"Mã học phần": "CS 488"}, {"Mã học phần": "XX 999"}],
        record_locators=["sheet:Lớp:row:2", "sheet:Lớp:row:3"],
    )
    [issue] = profiles.reference_row_issues(
        object(),
        CONTRACTS["academic_class"],
        ImportOptions(import_type="academic_class"),
        profile_for("academic_class", {"course_code": "Mã học phần"}),
        batch,
        {"course_code": "Mã học phần"},
    )
    assert issue["code"] == "IMPORT_REFERENCE_MISSING"
    assert issue["locator"] == "sheet:Lớp:row:3"


def test_only_row_level_business_issues_pass_the_bronze_gate() -> None:
    assert is_row_issue({"code": "IMPORT_VALUE_INVALID", "locator": "sheet:S:row:3"})
    assert is_row_issue({"code": "IMPORT_REFERENCE_SAMPLE_MISSING", "locator": "line:4"})
    assert is_row_issue({"code": "IMPORT_CONFLICTING_ROWS", "locator": "line:9"})
    assert not is_row_issue({"code": "IMPORT_COLUMN_REQUIRED", "field": "course_code"})
    assert not is_row_issue({"code": "IMPORT_WORKFLOW_LAYOUT_MISMATCH"})
    assert not is_row_issue({"code": "IMPORT_MAPPING_AMBIGUOUS", "locator": "line:2"})
