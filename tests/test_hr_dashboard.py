"""Dashboard phòng Nhân sự: quy tắc chỉ số, nhãn hiển thị và phân quyền HR_MANAGER/HR_STAFF."""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.deps import get_current_user
from app.core.exceptions import AppException, app_exception_handler
from app.dependencies import get_db
from app.modules.manager import access
from app.modules.manager.router import router as manager_router
from app.modules.staff import hr_dashboard_router as staff_hr
from app.modules.staff.router import router as staff_router
from app.repositories import hr_dashboard_repo as repo
from app.shared.hr_dashboard import HrDashboard, HrDashboardMeta

# --- Nhãn hiển thị và cách tính -------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ph.D.", ("doctor", "Tiến sĩ")),
        ("TS", ("doctor", "Tiến sĩ")),
        ("Tiến sĩ", ("doctor", "Tiến sĩ")),
        ("TSKH", ("doctor_science", "Tiến sĩ khoa học")),
        ("M.Sc.", ("master", "Thạc sĩ")),
        ("ThS", ("master", "Thạc sĩ")),
        (None, ("unknown", "Chưa cập nhật")),
        ("Kỹ thuật viên cao cấp", ("kythuatviencaocap", "Kỹ thuật viên cao cấp")),
    ],
)
def test_degree_labels_merge_common_spellings(raw, expected):
    assert repo.degree_label(raw) == expected


def test_status_gender_title_and_level_labels():
    assert repo.status_label("active") == ("ACTIVE", "Đang công tác")
    assert repo.status_label("ON_LEAVE") == ("ON_LEAVE", "Nghỉ phép")
    assert repo.status_label("RESIGNED")[1] == "Đã nghỉ việc"
    assert repo.gender_label("Female") == ("female", "Nữ")
    assert repo.gender_label("Nữ") == ("female", "Nữ")
    assert repo.gender_label("") == ("unknown", "Chưa cập nhật")
    assert repo.title_label("Assoc. Prof.") == ("associate_professor", "Phó giáo sư")
    assert repo.title_label(None) == ("none", "Chưa có học hàm")
    assert repo.level_label("Management") == ("management", "Quản lý")


def test_grouped_merges_spellings_and_computes_share():
    items = repo.grouped([("Ph.D.", 4), ("TS", 2), ("M.Sc.", 2)], repo.degree_label)
    assert [(i.key, i.value, i.share_pct) for i in items] == [
        ("doctor", 6, 75.0),
        ("master", 2, 25.0),
    ]
    ordered = repo.grouped(
        [("M.Sc.", 9), ("Ph.D.", 1)], repo.degree_label, order=("doctor", "master")
    )
    assert [i.key for i in ordered] == ["doctor", "master"]


def test_rate_without_denominator_or_source_is_not_evaluated():
    empty = repo.rate_kpi("r", "Tỷ lệ", 0, 0, "mô tả")
    assert empty.value is None
    assert empty.availability_status == "NOT_EVALUATED"
    unknown = repo.rate_kpi("r", "Tỷ lệ", 3, 10, "mô tả", evaluated=False)
    assert (unknown.value, unknown.numerator, unknown.denominator) == (None, None, None)
    rate = repo.rate_kpi("r", "Tỷ lệ", 1, 3, "mô tả")
    assert (rate.value, rate.numerator, rate.denominator) == (33.33, 1, 3)


def test_count_not_evaluated_is_none_not_zero():
    kpi = repo.count_kpi("k", "Chưa phân công", 0, "người", "mô tả", evaluated=False)
    assert kpi.value is None
    assert kpi.availability_status == "NOT_EVALUATED"


def test_chart_availability():
    zero = repo.buckets({}, repo.AGE_BUCKETS)
    assert [i.label for i in zero] == list(repo.AGE_BUCKETS)
    assert repo.chart("c", "t", "bar", "người", "d", zero).availability_status == "NO_DATA"
    filled = repo.buckets({"30-39": 2}, repo.AGE_BUCKETS)
    assert repo.chart("c", "t", "bar", "người", "d", filled).availability_status == "AVAILABLE"
    hidden = repo.chart("c", "t", "bar", "người", "d", filled, evaluated=False)
    assert (hidden.availability_status, hidden.items) == ("NOT_EVALUATED", [])


# --- Phân quyền -----------------------------------------------------------------------------


def _dashboard(audience: str, report: str) -> HrDashboard:
    return HrDashboard(
        meta=HrDashboardMeta(
            audience=audience,
            report=report,
            as_of=date(2026, 12, 11),
            source_datasets=1,
            scope_note="",
        )
    )


def _client(router, user: dict) -> tuple[TestClient, AsyncMock]:
    app = FastAPI()
    app.add_exception_handler(AppException, app_exception_handler)
    app.include_router(router, prefix="/api/v1")
    db = AsyncMock()
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app), db


def _departments(code: str, department_id: int = 7) -> AsyncMock:
    return AsyncMock(
        return_value=[
            {"department_id": department_id, "department_code": code, "department_name": code}
        ]
    )


@pytest.mark.parametrize("report", ["workforce", "organization", "lecturers"])
def test_hr_manager_reads_with_own_department(monkeypatch, report):
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"HR_MANAGER"}))
    monkeypatch.setattr(access, "active_departments", _departments("PNS", 7))
    reader = AsyncMock(return_value=_dashboard("manager", report))
    monkeypatch.setattr(repo, f"manager_{report}", reader)
    client, _ = _client(manager_router, {"sub": "11", "roles": ["HR_MANAGER"]})

    response = client.get(f"/api/v1/manager/hr/dashboard/{report}?dataset_id=5")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["meta"]["report"] == report
    _, departments, dataset_id, _ = reader.await_args.args
    assert (departments, dataset_id) == ((7,), 5)


def test_other_manager_cannot_read_hr_dashboard(monkeypatch):
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"ACADEMIC_MANAGER"}))
    monkeypatch.setattr(access, "active_departments", _departments("PDT"))
    reader = AsyncMock()
    monkeypatch.setattr(repo, "manager_workforce", reader)
    client, _ = _client(manager_router, {"sub": "12", "roles": ["ACADEMIC_MANAGER"]})

    response = client.get("/api/v1/manager/hr/dashboard/workforce")

    assert response.status_code == 403
    reader.assert_not_awaited()


def test_manager_rejects_unknown_filter(monkeypatch):
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"HR_MANAGER"}))
    monkeypatch.setattr(access, "active_departments", _departments("PNS"))
    client, _ = _client(manager_router, {"sub": "11", "roles": ["HR_MANAGER"]})

    response = client.get("/api/v1/manager/hr/dashboard/workforce?department_code=PNS")

    assert response.status_code == 422


def test_hr_staff_reads_with_assigned_department(monkeypatch):
    monkeypatch.setattr(staff_hr, "active_department_choices", _departments("PNS", 9))
    reader = AsyncMock(return_value=_dashboard("staff", "overview"))
    monkeypatch.setattr(repo, "staff_overview", reader)
    client, _ = _client(staff_router, {"sub": "21", "roles": ["HR_STAFF"]})

    response = client.get("/api/v1/staff/hr/dashboard/overview")

    assert response.status_code == 200
    _, departments, dataset_id, _ = reader.await_args.args
    assert (departments, dataset_id) == ((9,), None)


def test_hr_staff_alert_filters_are_passed_and_bounded(monkeypatch):
    monkeypatch.setattr(staff_hr, "active_department_choices", _departments("PNS", 9))
    reader = AsyncMock(
        return_value=repo.HrAssignmentAlerts(
            **_dashboard("staff", "assignment-alerts").model_dump(),
            horizon_days=30,
            limit=10,
            offset=0,
        )
    )
    monkeypatch.setattr(repo, "staff_assignment_alerts", reader)
    client, _ = _client(staff_router, {"sub": "21", "roles": ["HR_STAFF"]})

    ok = client.get("/api/v1/staff/hr/dashboard/assignment-alerts?horizon_days=30&limit=10")
    too_far = client.get("/api/v1/staff/hr/dashboard/assignment-alerts?horizon_days=365")

    assert ok.status_code == 200
    assert reader.await_args.kwargs == {"horizon_days": 30, "limit": 10, "offset": 0}
    assert too_far.status_code == 422


@pytest.mark.parametrize(
    ("roles", "departments"),
    [
        (["ACADEMIC_STAFF"], [("PDT", 2)]),
        (["HR_STAFF"], [("PDT", 2)]),
        (["HR_STAFF"], []),
    ],
)
def test_staff_without_hr_assignment_is_rejected(monkeypatch, roles, departments):
    monkeypatch.setattr(
        staff_hr,
        "active_department_choices",
        AsyncMock(
            return_value=[
                {"department_id": i, "department_code": c, "department_name": c}
                for c, i in departments
            ]
        ),
    )
    reader = AsyncMock()
    monkeypatch.setattr(repo, "staff_profile_quality", reader)
    client, _ = _client(staff_router, {"sub": "22", "roles": roles})

    response = client.get("/api/v1/staff/hr/dashboard/profile-quality")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "HR_DASHBOARD_SCOPE_REQUIRED"
    reader.assert_not_awaited()


def test_data_admin_reads_every_department(monkeypatch):
    reader = AsyncMock(return_value=_dashboard("staff", "overview"))
    monkeypatch.setattr(repo, "staff_overview", reader)
    client, _ = _client(staff_router, {"sub": "1", "roles": ["DATA_ADMIN"]})

    response = client.get("/api/v1/staff/hr/dashboard/overview")

    assert response.status_code == 200
    assert reader.await_args.args[1] is None
