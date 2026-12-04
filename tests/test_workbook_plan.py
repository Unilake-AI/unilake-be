from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import Workbook

from app.core.deps import get_current_user
from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import CONTRACTS
from app.modules.ingestion.services.dataset_policy import workflow_target_available
from app.modules.ingestion.services.workbook_plan import (
    WorkbookSelection,
    build_workbook_steps,
    prioritize_workbook_steps,
)
from app.repositories import import_mapping_repo
from tests.test_staff_import_layout import client as client

FACULTY = (("Mã khoa", "Tên khoa"), ("CNTT", "Khoa Công nghệ thông tin"))
MAJOR = (("Mã ngành", "Tên ngành", "Đơn vị quản lý"), ("7480201", "Công nghệ thông tin", "CNTT"))
HR = (("Mã NV", "Là giảng viên"), ("NV001", True))
ADMISSION = (
    ("Năm tuyển sinh", "Ngày bắt đầu", "Ngày kết thúc"),
    ("2026", "2026-01-01", "2026-12-31"),
)


@pytest.fixture(autouse=True)
def workbook_profiles(monkeypatch):
    profiles = {}

    async def revisions(db, domains, fingerprints, source_type="EXCEL"):
        assert domains
        return {workflow: rows for workflow, rows in profiles.items() if workflow in fingerprints}

    monkeypatch.setattr(import_mapping_repo, "workbook_revisions", revisions)
    return profiles


def workbook(sheets):
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets:
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    stream = BytesIO()
    book.save(stream)
    book.close()
    stream.seek(0)
    return stream


@pytest.mark.parametrize(
    ("kind", "sheets", "expected"),
    [
        ("single", [("Đợt một", HR)], ["hr_employee"]),
        ("same", [("Sheet A", MAJOR), ("Sheet B", MAJOR)], ["academic_major", "academic_major"]),
        (
            "mixed",
            [("Tuyển sinh", ADMISSION), ("Nhân sự", HR), ("Đào tạo", FACULTY)],
            ["admissions_year_catalog", "hr_employee", "academic_faculty"],
        ),
    ],
)
def test_discover_workbook_from_headers(client, kind, sheets, expected):
    response = client.post(
        "/ingestion/imports/workbook-plan",
        files={"file": ("workbook.xlsx", workbook(sheets).getvalue())},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["kind"] == kind
    assert not result["legacy_relational"]
    assert [item["status"] for item in result["sheets"]] == ["recognized"] * len(expected)
    assert [item["candidates"] for item in result["sheets"]] == [[name] for name in expected]
    assert result["groups"] == ([["Sheet A", "Sheet B"]] if kind == "same" else [])


def test_discovery_preserves_unmatched_and_ambiguous_sheets(client):
    admission = (
        (
            "Mã thí sinh",
            "Mã chương trình",
            "Năm tuyển sinh",
            "Mã phương thức",
            "Phiên bản hiện tại",
            "Kết quả xét tuyển",
        ),
        ("TS01", "CNTT", "2026", "THPT", 1, "Trúng tuyển"),
    )
    sheets = [
        ("Bất kỳ", admission),
        ("Ghi chú", (("Mô tả",), ("Không dùng để nạp",))),
        ("Lớp sinh hoạt", (("Mã lớp sinh hoạt", "Mã chương trình"), ("K26", "CNTT"))),
    ]
    response = client.post(
        "/ingestion/imports/workbook-plan",
        files={"file": ("workbook.xlsx", workbook(sheets).getvalue())},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["kind"] == "needs_review"
    first, guide, unavailable = result["sheets"]
    assert first["status"] == "confirm"
    assert {"admissions_registration", "admissions_results"} <= set(first["candidates"])
    assert guide["status"] == "unsupported"
    assert unavailable["unsupported_workflows"] == []
    assert result["groups"] == []


def test_discovery_uses_destination_alias_before_dataset_selection(client, workbook_profiles):
    workbook_profiles["academic_class_lecturer"] = [
        {"revision": 1, "configuration": {"aliases": {"Mã giảng viên": "employee_code"}}}
    ]
    teaching = (("Mã lớp học phần", "Mã giảng viên"), ("LHP01", "GV01"))
    response = client.post(
        "/ingestion/imports/workbook-plan",
        files={"file": ("workbook.xlsx", workbook([("Sheet 3", teaching)]).getvalue())},
    )
    assert response.status_code == 200, response.text
    assert response.json()["sheets"][0]["candidates"] == ["academic_class_lecturer"]


@pytest.mark.parametrize(
    ("workflow", "headers"),
    [
        ("hr_assignment", "Mã phân công,Mã NV,Mã phòng,Mã chức vụ"),
        ("academic_class", "Mã lớp học phần,Mã học phần,Mã học kỳ"),
        ("admissions_method_catalog", "Mã phương thức,Tên phương thức,Thang điểm,Đang áp dụng"),
    ],
)
def test_csv_discovery_uses_same_registry_as_workbook(client, workflow, headers):
    response = client.post(
        "/ingestion/imports/workbook-plan",
        files={"file": ("data.csv", (headers + "\nA,B,C,D\n").encode())},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["kind"] == "single"
    assert workflow in result["sheets"][0]["candidates"]


@pytest.mark.parametrize("contract", tuple(CONTRACTS.values()), ids=lambda contract: contract.name)
def test_staff_discovery_covers_registry_and_blocks_cross_domain(client, contract):
    roles = {"hr": "HR_STAFF", "academic": "ACADEMIC_STAFF", "admissions": "ADMISSIONS_STAFF"}
    overrides = client.app.dependency_overrides
    files = {
        "file": (
            "data.xlsx",
            workbook(
                [("Sheet 1", (contract.anchors, tuple("example" for _ in contract.anchors)))]
            ).getvalue(),
        )
    }
    overrides[get_current_user] = lambda: {"sub": "1", "roles": [roles[contract.domain]]}
    registry = client.get("/ingestion/import-types").json()
    assert {item["domain"] for item in registry} == {contract.domain}
    declared = next(item for item in registry if item["import_type"] == contract.name)
    enabled = contract.enabled and workflow_target_available(contract)
    assert declared["enabled"] == enabled

    response = client.post("/ingestion/imports/workbook-plan", files=files)
    assert response.status_code == 200, response.text
    sheet = response.json()["sheets"][0]
    assert contract.name in sheet["candidates" if enabled else "unsupported_workflows"]

    other = next(role for domain, role in roles.items() if domain != contract.domain)
    overrides[get_current_user] = lambda: {"sub": "1", "roles": [other]}
    response = client.post("/ingestion/imports/workbook-plan", files=files)
    assert response.status_code == 200, response.text
    sheet = response.json()["sheets"][0]
    assert contract.name not in sheet["candidates"] + sheet["unsupported_workflows"]
    if enabled:
        assert sheet["status"] == "forbidden_domain" or sheet["candidates"]


def test_discovery_respects_selected_dataset_workflows(client, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.modules.ingestion.services import mapping_configuration
    from app.repositories import staff_dataset_repo

    dataset = SimpleNamespace(domain="hr", upload_import_types=["hr_employee"])
    monkeypatch.setattr(staff_dataset_repo, "get_dataset", AsyncMock(return_value=dataset))
    scope = AsyncMock(return_value=(None, CONTRACTS["hr_employee"]))
    monkeypatch.setattr(mapping_configuration, "destination_scope", scope)
    monkeypatch.setattr(import_mapping_repo, "revisions", AsyncMock(return_value=[]))
    headers = ("Mã NV", "Là giảng viên", "Mã phân công", "Mã phòng", "Mã chức vụ")
    response = client.post(
        "/ingestion/imports/workbook-plan",
        data={"dataset_id": "7"},
        files={
            "file": (
                "staff.xlsx",
                workbook([("Một", (headers, ("NV1", True, "PC1", "PNS", "CV1")))]).getvalue(),
            )
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["sheets"][0]["candidates"] == ["hr_employee"]
    assert scope.await_args.args[-1] == "hr_employee"


def test_plan_groups_compatible_sheets_and_orders_catalogs_before_dependants():
    source = workbook([("Ngành A", MAJOR), ("Ngành B", MAJOR), ("Khoa", FACULTY)])
    selection = [
        WorkbookSelection(sheet="Ngành A", dataset_id=11, import_type="academic_major"),
        WorkbookSelection(sheet="Ngành B", dataset_id=11, import_type="academic_major"),
        WorkbookSelection(sheet="Khoa", dataset_id=10, import_type="academic_faculty"),
    ]
    steps = build_workbook_steps(source, {"header_row": 1, "skip_rows": 0}, selection, {})
    assert [step["import_type"] for step in steps] == ["academic_faculty", "academic_major"]
    assert steps[0]["parser_options"]["sheet_name"] == "Khoa"
    assert steps[1]["parser_options"]["sheet_names"] == ["Ngành A", "Ngành B"]
    with pytest.raises(AppException, match="Mỗi sheet chỉ được chọn một lần"):
        build_workbook_steps(source, {"header_row": 1, "skip_rows": 0}, [selection[0]] * 2, {})


def test_curriculum_discovery_distinguishes_catalog_and_course_list(client):
    headers = (
        "Mã khung chương trình",
        "Tên khung chương trình",
        "Mã chương trình",
        "Phiên bản",
        "Trạng thái",
    )
    row = ("K26", "Khung 2026", "CNTT", "2026", "ACTIVE")
    response = client.post(
        "/ingestion/imports/workbook-plan",
        files={
            "file": (
                "curriculum.xlsx",
                workbook(
                    [
                        ("Thông tin khung", (headers, row)),
                        ("Học phần trong khung", ((*headers, "Mã học phần"), (*row, "CS001"))),
                    ]
                ).getvalue(),
            )
        },
    )
    assert response.status_code == 200, response.text
    assert [s["candidates"] for s in response.json()["sheets"]] == [
        ["academic_curriculum_catalog"],
        ["academic_course", "academic_curriculum"],
    ]


def test_program_discovery_prefers_program_over_referenced_catalogs(client):
    headers = ("Mã chương trình", "Tên chương trình", "Mã ngành", "Trình độ", "Mã khoa")
    row = ("QA-CT001", "Công nghệ thông tin", "7480201", "Đại học", "CNTT")
    response = client.post(
        "/ingestion/imports/workbook-plan",
        files={
            "file": ("program.xlsx", workbook([("Chương trình", (headers, row))]).getvalue()),
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["sheets"][0]["candidates"] == ["academic_program"]


def test_plan_orders_admission_updates_without_catalog_validation_cycle():
    names = [
        "admissions_enrollment",
        "admissions_results",
        "admissions_registration",
        "admissions_method_catalog",
    ]
    ordered = prioritize_workbook_steps([{"import_type": name} for name in names])
    assert [step["import_type"] for step in ordered] == names[::-1]
