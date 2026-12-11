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
from app.repositories import hr_dashboard_detail_repo as detail
from app.repositories import hr_dashboard_repo as repo
from app.shared.hr_dashboard import HrDashboard, HrDashboardMeta, HrTeachingLoad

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


def test_highest_level_takes_best_of_qualifications_and_lecturer_degree():
    counts = repo.highest_levels(
        active_ids=[1, 2, 3, 4, 5],
        qualifications=[(1, "Bachelor"), (1, "Master"), (2, "Certificate"), (3, "Bachelor")],
        lecturer_degrees=[(3, "Ph.D."), (4, None)],
    )
    assert counts == {"doctor": 1, "master": 1, "bachelor": 0, "other": 1, "none": 2}


@pytest.mark.parametrize(
    ("classes", "bucket"),
    [(0, "Chưa đứng lớp"), (1, "1 lớp"), (2, "2 lớp"), (4, "3-4 lớp"), (7, "Từ 5 lớp")],
)
def test_class_buckets(classes, bucket):
    assert repo.class_bucket(classes) == bucket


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
    assert reader.await_args.args[1:3] == ((7,), 5)


def test_manager_lecturer_list_and_alerts_pass_filters(monkeypatch):
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"HR_MANAGER"}))
    monkeypatch.setattr(access, "active_departments", _departments("PNS", 7))
    lister = AsyncMock(return_value=repo.HrLecturerPage(limit=10, offset=20))
    alerts = AsyncMock(
        return_value=repo.HrAssignmentAlerts(
            **_dashboard("manager", "assignment-alerts").model_dump(),
            horizon_days=90,
            limit=20,
            offset=0,
        )
    )
    monkeypatch.setattr(repo, "manager_lecturer_list", lister)
    monkeypatch.setattr(repo, "assignment_alerts", alerts)
    client, _ = _client(manager_router, {"sub": "11", "roles": ["HR_MANAGER"]})

    listed = client.get(
        "/api/v1/manager/hr/dashboard/lecturers/list"
        "?semester_code=HK1&search=Lan&limit=10&offset=20"
    )
    alerted = client.get("/api/v1/manager/hr/dashboard/assignment-alerts?horizon_days=90")

    assert listed.status_code == 200
    assert lister.await_args.kwargs == {
        "semester_code": "HK1",
        "search": "Lan",
        "limit": 10,
        "offset": 20,
    }
    assert alerted.status_code == 200
    assert alerts.await_args.kwargs["audience"] == "manager"
    assert alerts.await_args.kwargs["horizon_days"] == 90


def test_hr_staff_cannot_read_manager_lecturer_list(monkeypatch):
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"HR_STAFF"}))
    monkeypatch.setattr(access, "active_departments", _departments("PNS"))
    lister = AsyncMock()
    monkeypatch.setattr(repo, "manager_lecturer_list", lister)
    client, _ = _client(manager_router, {"sub": "21", "roles": ["HR_STAFF"]})

    response = client.get("/api/v1/manager/hr/dashboard/lecturers/list")

    assert response.status_code == 403
    lister.assert_not_awaited()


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
    monkeypatch.setattr(repo, "assignment_alerts", reader)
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


# --- Phân tích chi tiết ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("age", "band"),
    [(25, "Dưới 30"), (30, "30-34"), (34, "30-34"), (35, "35-39"), (59, "55-59"), (60, "Từ 60")],
)
def test_age_bands(age, band):
    assert detail.age_band(age) == band


@pytest.mark.parametrize(
    ("credits", "band"),
    [
        (0, "Chưa đứng lớp"),
        (3, "1-3 tín chỉ"),
        (4, "4-6 tín chỉ"),
        (9, "7-9 tín chỉ"),
        (12, "Từ 10 tín chỉ"),
    ],
)
def test_credit_bands(credits, band):
    assert detail.credit_band(credits) == band


def test_month_keys_cross_year():
    past = detail._month_keys(date(2026, 2, 15), 3, forward=False)
    upcoming = detail._month_keys(date(2026, 11, 3), 3, forward=True)
    assert past == [date(2025, 12, 1), date(2026, 1, 1), date(2026, 2, 1)]
    assert upcoming == [date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1)]


def test_cross_table_drops_empty_unknown_column_and_sums_rows():
    table = detail.cross_table(
        "t",
        "Tiêu đề",
        "Mô tả",
        "Nhóm tuổi",
        "người",
        (("a", "Dưới 30"), ("b", "30-34")),
        detail.GENDERS,
        {("a", "female"): 2, ("a", "male"): 1, ("b", "male"): 4},
    )
    assert [c.key for c in table.columns] == ["female", "male"]
    assert [(r.values, r.total) for r in table.rows] == [([2, 1], 3), ([0, 4], 4)]
    assert table.availability_status == "AVAILABLE"
    hidden = detail.cross_table(
        "t", "T", "M", "N", "người", (("a", "A"),), detail.GENDERS, {}, evaluated=False
    )
    assert (hidden.availability_status, hidden.rows) == ("NOT_EVALUATED", [])


@pytest.mark.parametrize(
    ("path", "function"),
    [
        ("workforce/age-gender", "workforce_age_gender"),
        ("workforce/qualification-mix", "workforce_qualification_mix"),
        ("organization/matrix", "organization_matrix"),
    ],
)
def test_detail_routes_use_manager_scope(monkeypatch, path, function):
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"HR_MANAGER"}))
    monkeypatch.setattr(access, "active_departments", _departments("PNS", 7))
    reader = AsyncMock(return_value=_dashboard("manager", path))
    monkeypatch.setattr(detail, function, reader)
    client, _ = _client(manager_router, {"sub": "11", "roles": ["HR_MANAGER"]})

    response = client.get(f"/api/v1/manager/hr/dashboard/{path}?dataset_id=4")

    assert response.status_code == 200
    assert reader.await_args.args[1:3] == ((7,), 4)


def test_timeline_and_teaching_load_filters(monkeypatch):
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"HR_MANAGER"}))
    monkeypatch.setattr(access, "active_departments", _departments("PNS", 7))
    timeline = AsyncMock(return_value=_dashboard("manager", "organization-timeline"))
    load = AsyncMock(
        return_value=HrTeachingLoad(
            **_dashboard("manager", "lecturers-teaching-load").model_dump(), limit=5, offset=0
        )
    )
    monkeypatch.setattr(detail, "organization_timeline", timeline)
    monkeypatch.setattr(detail, "lecturer_teaching_load", load)
    client, _ = _client(manager_router, {"sub": "11", "roles": ["HR_MANAGER"]})

    assert (
        client.get("/api/v1/manager/hr/dashboard/organization/timeline?months=6").status_code == 200
    )
    assert timeline.await_args.kwargs == {"months": 6}
    assert (
        client.get("/api/v1/manager/hr/dashboard/organization/timeline?months=36").status_code
        == 422
    )
    assert (
        client.get(
            "/api/v1/manager/hr/dashboard/lecturers/teaching-load?semester_code=HK1&limit=5"
        ).status_code
        == 200
    )
    assert load.await_args.kwargs == {"semester_code": "HK1", "limit": 5, "offset": 0}


def test_other_manager_cannot_read_detail(monkeypatch):
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"ADMISSIONS_MANAGER"}))
    monkeypatch.setattr(access, "active_departments", _departments("PTS"))
    reader = AsyncMock()
    monkeypatch.setattr(detail, "organization_matrix", reader)
    client, _ = _client(manager_router, {"sub": "13", "roles": ["ADMISSIONS_MANAGER"]})

    assert client.get("/api/v1/manager/hr/dashboard/organization/matrix").status_code == 403
    reader.assert_not_awaited()
