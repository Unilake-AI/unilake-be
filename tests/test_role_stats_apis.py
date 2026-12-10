"""Contract, RBAC, validation, and realistic edge-case tests for all 7 roles' statistics APIs."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core import deps
from app.core.deps import get_current_user
from app.core.security import create_access_token
from app.dependencies import get_db
from app.main import create_app
from app.modules.manager import access as mgr_access
from app.modules.viewer.schemas import (
    DomainOverview,
    PublicationStats,
    QualityOverview,
    ViewerOverview,
    ViewerSummary,
)
from app.modules.viewer.stats_schemas import ViewerStatsFilters
from app.repositories import (
    manager_academic_stats_repo,
    manager_admissions_stats_repo,
    manager_hr_stats_repo,
    staff_hr_stats_repo,
    staff_pipeline_stats_repo,
    viewer_stats_repo,
)
from app.shared.stats_contracts import pct

MANAGER_ACADEMIC_ENDPOINTS = [
    "/api/v1/manager/academic/stats/overview",
    "/api/v1/manager/academic/stats/students-retention",
    "/api/v1/manager/academic/stats/teaching-capacity",
    "/api/v1/manager/academic/stats/exams-grades",
    "/api/v1/manager/academic/stats/curriculum-health",
]
MANAGER_ADMISSIONS_ENDPOINTS = [
    "/api/v1/manager/admissions/stats/funnel",
    "/api/v1/manager/admissions/stats/score-distribution",
    "/api/v1/manager/admissions/stats/preferences-and-majors",
    "/api/v1/manager/admissions/stats/geography-demographics",
    "/api/v1/manager/admissions/stats/timeline-and-quality",
]
MANAGER_HR_ENDPOINTS = [
    "/api/v1/manager/hr/stats/workforce-overview",
    "/api/v1/manager/hr/stats/organization-and-assignments",
    "/api/v1/manager/hr/stats/lecturers-and-qualifications",
    "/api/v1/manager/hr/stats/teaching-engagement",
    "/api/v1/manager/hr/stats/data-governance",
]
STAFF_ACADEMIC_ENDPOINTS = [
    "/api/v1/staff/stats/academic/overview",
    "/api/v1/staff/stats/academic/grade-entry-progress",
    "/api/v1/staff/stats/academic/class-operations",
    "/api/v1/staff/stats/academic/student-data-readiness",
    "/api/v1/staff/stats/academic/pipeline-workload",
]
STAFF_ADMISSIONS_ENDPOINTS = [
    "/api/v1/staff/stats/admissions/overview",
    "/api/v1/staff/stats/admissions/pending-backlog",
    "/api/v1/staff/stats/admissions/corrections-and-audit",
    "/api/v1/staff/stats/admissions/applicant-data-quality",
    "/api/v1/staff/stats/admissions/pipeline-workload",
]
STAFF_HR_ENDPOINTS = [
    "/api/v1/staff/stats/hr/overview",
    "/api/v1/staff/stats/hr/profile-completeness",
    "/api/v1/staff/stats/hr/assignment-monitoring",
    "/api/v1/staff/stats/hr/pipeline-workload",
]
VIEWER_ENDPOINTS = [
    "/api/v1/viewer/stats/executive-overview",
    "/api/v1/viewer/stats/academic-summary",
    "/api/v1/viewer/stats/admissions-summary",
    "/api/v1/viewer/stats/hr-summary",
    "/api/v1/viewer/stats/data-governance-health",
]


def _scalar_result(value):
    res = MagicMock()
    res.scalar_one.return_value = value
    res.scalar_one_or_none.return_value = value
    return res


def _mappings_result(rows):
    res = MagicMock()
    m = MagicMock()
    m.all.return_value = rows
    m.one.return_value = rows[0] if rows else {}
    m.__iter__.return_value = iter(rows)
    res.mappings.return_value = m
    return res


def _scalars_result(rows):
    res = MagicMock()
    s = MagicMock()
    s.all.return_value = rows
    s.__iter__.return_value = iter(rows)
    res.scalars.return_value = s
    return res


def _auth_headers(role: str) -> dict[str, str]:
    token = create_access_token("99", claims={"sid": "10", "roles": [role]})
    return {"Authorization": f"Bearer {token}"}


def test_all_34_role_statistics_routes_registered():
    app = create_app()
    paths = set(app.openapi()["paths"])
    expected = (
        MANAGER_ACADEMIC_ENDPOINTS
        + MANAGER_ADMISSIONS_ENDPOINTS
        + MANAGER_HR_ENDPOINTS
        + STAFF_ACADEMIC_ENDPOINTS
        + STAFF_ADMISSIONS_ENDPOINTS
        + STAFF_HR_ENDPOINTS
        + VIEWER_ENDPOINTS
    )
    for ep in expected:
        assert ep in paths, f"Missing route: {ep}"


def test_pct_helper_handles_zero_and_rounding():
    assert pct(1, 0) is None
    assert pct(0, 0) is None
    assert pct(0, 10) == 0.0
    assert pct(1, 3) == 33.33


@pytest.mark.parametrize(
    ("role", "forbidden_paths"),
    [
        (
            "ACADEMIC_MANAGER",
            MANAGER_ADMISSIONS_ENDPOINTS
            + MANAGER_HR_ENDPOINTS
            + STAFF_ACADEMIC_ENDPOINTS
            + VIEWER_ENDPOINTS,
        ),
        (
            "ADMISSIONS_MANAGER",
            MANAGER_ACADEMIC_ENDPOINTS
            + MANAGER_HR_ENDPOINTS
            + STAFF_ADMISSIONS_ENDPOINTS
            + VIEWER_ENDPOINTS,
        ),
        (
            "HR_MANAGER",
            MANAGER_ACADEMIC_ENDPOINTS
            + MANAGER_ADMISSIONS_ENDPOINTS
            + STAFF_HR_ENDPOINTS
            + VIEWER_ENDPOINTS,
        ),
        (
            "ACADEMIC_STAFF",
            STAFF_ADMISSIONS_ENDPOINTS
            + STAFF_HR_ENDPOINTS
            + MANAGER_ACADEMIC_ENDPOINTS
            + VIEWER_ENDPOINTS,
        ),
        (
            "ADMISSIONS_STAFF",
            STAFF_ACADEMIC_ENDPOINTS
            + STAFF_HR_ENDPOINTS
            + MANAGER_ADMISSIONS_ENDPOINTS
            + VIEWER_ENDPOINTS,
        ),
        (
            "HR_STAFF",
            STAFF_ACADEMIC_ENDPOINTS
            + STAFF_ADMISSIONS_ENDPOINTS
            + MANAGER_HR_ENDPOINTS
            + VIEWER_ENDPOINTS,
        ),
        (
            "VIEWER",
            MANAGER_ACADEMIC_ENDPOINTS + STAFF_ACADEMIC_ENDPOINTS,
        ),
    ],
)
def test_cross_role_and_cross_department_rbac_blocked(monkeypatch, role, forbidden_paths):
    app = create_app()
    db = AsyncMock()
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(deps, "user_auth_state", AsyncMock(return_value=(True, "ACTIVE", {role})))
    monkeypatch.setattr(mgr_access, "active_roles", AsyncMock(return_value={role}))
    monkeypatch.setattr(
        mgr_access,
        "active_departments",
        AsyncMock(
            return_value=[
                {"department_id": 1, "department_code": "PDT", "department_name": "Phòng Đào tạo"},
                {"department_id": 2, "department_code": "PTS", "department_name": "Phòng Tuyển sinh"},
                {"department_id": 3, "department_code": "PNS", "department_name": "Phòng Nhân sự"},
            ]
        ),
    )
    with TestClient(app, headers=_auth_headers(role)) as client:
        for path in forbidden_paths:
            resp = client.get(path)
            assert resp.status_code == 403, f"Expected 403 for {role} -> {path}, got {resp.status_code}"
    db.execute.assert_not_called()


def test_filter_validation_rejects_invalid_inputs(monkeypatch):
    app = create_app()
    db = AsyncMock()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: {"sub": "1", "roles": ["ADMISSIONS_MANAGER", "HR_STAFF", "VIEWER"]}
    monkeypatch.setattr(
        mgr_access, "active_roles", AsyncMock(return_value={"ADMISSIONS_MANAGER"})
    )
    monkeypatch.setattr(
        mgr_access,
        "active_departments",
        AsyncMock(
            return_value=[
                {"department_id": 2, "department_code": "PTS", "department_name": "Phòng Tuyển sinh"}
            ]
        ),
    )
    with TestClient(app) as client:
        # Inverted dates -> 422
        r1 = client.get(
            "/api/v1/manager/admissions/stats/funnel?application_from=2026-10-10&application_through=2026-10-01"
        )
        assert r1.status_code == 422
        # Extra unknown query param -> 422
        r2 = client.get("/api/v1/manager/admissions/stats/funnel?unknown_param=1")
        assert r2.status_code == 422
        # Invalid expiring_within_days -> 422
        r3 = client.get("/api/v1/staff/stats/hr/assignment-monitoring?expiring_within_days=3")
        assert r3.status_code == 422
        # Invalid viewer dataset_id -> 422
        r4 = client.get("/api/v1/viewer/stats/academic-summary?dataset_id=0")
        assert r4.status_code == 422
    db.execute.assert_not_called()


@pytest.mark.asyncio
async def test_academic_manager_students_retention_handles_empty_and_zero_denominators():
    db = AsyncMock()
    # 1: cohort rows empty, 2: faculty risk rows empty
    db.execute.side_effect = [_mappings_result([]), _mappings_result([])]
    access = mgr_access.ManagerAccess(
        context=mgr_access.ManagerContext(
            user_id=21,
            roles=["ACADEMIC_MANAGER"],
            domains=[],
            departments=[],
            default_domain="academic",
            note="",
        ),
        scopes=(("academic", 10),),
    )
    res = await manager_academic_stats_repo.academic_students_retention(
        db, access, manager_academic_stats_repo.AcademicStatsFilters()
    )
    assert res.availability_status == "NO_DATA"
    assert res.cohorts == []
    kpi_map = {k.key: k for k in res.kpis}
    assert kpi_map["cohort_retention_rate"].availability_status == "NOT_EVALUATED"
    assert kpi_map["cohort_retention_rate"].value is None


@pytest.mark.asyncio
async def test_admissions_manager_funnel_and_unpublished_source(monkeypatch):
    db = AsyncMock()
    # Empty active dataset list -> UNPUBLISHED cleanly
    db.execute.return_value = _mappings_result([])
    access = mgr_access.ManagerAccess(
        context=mgr_access.ManagerContext(
            user_id=22,
            roles=["ADMISSIONS_MANAGER"],
            domains=[],
            departments=[],
            default_domain="admissions",
            note="",
        ),
        scopes=(("admissions", 20),),
    )
    res = await manager_admissions_stats_repo.admissions_funnel(
        db, access, manager_admissions_stats_repo.AdmissionsStatsFilters()
    )
    assert res.availability_status == "UNPUBLISHED"
    assert res.funnel == []


@pytest.mark.asyncio
async def test_admissions_manager_score_distribution_segregates_methods():
    db = AsyncMock()
    now = datetime(2026, 12, 1, tzinfo=UTC)
    db.execute.side_effect = [
        _mappings_result([{"value": 5, "label": "PTS"}]),
        _mappings_result(["UPLOAD_ADMISSIONS"]) if False else _scalar_result("UPLOAD_ADMISSIONS"),
        _mappings_result(
            [
                {
                    "method_code": "THPT",
                    "method_name": "Điểm thi THPT",
                    "method_max_score": 30.0,
                    "total_applications": 100,
                    "scored_applications": 95,
                    "min_score": 18.0,
                    "avg_score": 24.5,
                    "p50_score": 24.0,
                    "p75_score": 26.5,
                    "max_score_observed": 29.25,
                    "accepted_avg": 25.4,
                    "rejected_avg": 20.1,
                    "last_sync": now,
                },
                {
                    "method_code": "XTT",
                    "method_name": "Xét tuyển thẳng",
                    "method_max_score": 0.0,
                    "total_applications": 15,
                    "scored_applications": 0,
                    "min_score": None,
                    "avg_score": None,
                    "p50_score": None,
                    "p75_score": None,
                    "max_score_observed": None,
                    "accepted_avg": None,
                    "rejected_avg": None,
                    "last_sync": now,
                },
            ]
        ),
        _mappings_result([{"band": "80-89%", "cnt": 60}, {"band": "65-79%", "cnt": 35}]),
    ]
    access = mgr_access.ManagerAccess(
        context=mgr_access.ManagerContext(
            user_id=22,
            roles=["ADMISSIONS_MANAGER"],
            domains=[],
            departments=[],
            default_domain="admissions",
            note="",
        ),
        scopes=(("admissions", 20),),
    )
    res = await manager_admissions_stats_repo.admissions_score_distribution(
        db, access, manager_admissions_stats_repo.AdmissionsStatsFilters()
    )
    assert res.availability_status == "AVAILABLE"
    assert len(res.methods) == 2
    thpt = next(m for m in res.methods if m.method_code == "THPT")
    xtt = next(m for m in res.methods if m.method_code == "XTT")
    assert thpt.availability_status == "AVAILABLE"
    assert thpt.max_score == 30.0
    assert thpt.p50_score == 24.0
    assert xtt.availability_status == "NOT_EVALUATED"


@pytest.mark.asyncio
async def test_hr_manager_workforce_overview_returns_realistic_kpis():
    db = AsyncMock()
    now = datetime(2026, 12, 1, tzinfo=UTC)
    db.execute.side_effect = [
        _mappings_result(
            [
                {
                    "total": 120,
                    "active_count": 110,
                    "resigned_count": 7,
                    "retired_count": 3,
                    "lecturer_count": 75,
                    "last_sync": now,
                }
            ]
        ),
        _mappings_result([{"gender": "Male", "cnt": 70}, {"gender": "Female", "cnt": 50}]),
        _mappings_result([{"bucket": "30-39", "cnt": 50}, {"bucket": "40-49", "cnt": 60}]),
        _mappings_result([{"bucket": "5-10 năm", "cnt": 65}, {"bucket": "1-3 năm", "cnt": 45}]),
        _mappings_result([{"yr": 2024, "cnt": 12}, {"yr": 2025, "cnt": 18}]),
    ]
    access = mgr_access.ManagerAccess(
        context=mgr_access.ManagerContext(
            user_id=23,
            roles=["HR_MANAGER"],
            domains=[],
            departments=[],
            default_domain="hr",
            note="",
        ),
        scopes=(("hr", 30),),
    )
    res = await manager_hr_stats_repo.hr_workforce_overview(
        db, access, manager_hr_stats_repo.HRStatsFilters()
    )
    assert res.availability_status == "AVAILABLE"
    kpi_map = {k.key: k.value for k in res.kpis}
    assert kpi_map["unique_employees"] == 120
    assert kpi_map["active_employees"] == 110
    assert kpi_map["total_lecturers"] == 75
    assert kpi_map["resigned_profile_share"] == 5.83


@pytest.mark.asyncio
async def test_staff_pipeline_workload_and_hr_assignment_monitoring():
    db = AsyncMock()
    db.execute.side_effect = [
        _mappings_result(
            [
                {"processing_status": "COMPLETED", "cnt": 8, "valid_rows": 400, "rows_to_fix": 0},
                {"processing_status": "NEEDS_FIX", "cnt": 2, "valid_rows": 80, "rows_to_fix": 15},
            ]
        ),
        _mappings_result(
            [
                {
                    "total_issues": 5,
                    "assigned": 2,
                    "pending_verification": 1,
                    "verified": 2,
                    "my_open_issues": 1,
                    "avg_resolve_hours": 14.5,
                }
            ]
        ),
        _mappings_result([{"error_code": "MISSING_REQUIRED_FIELD", "cnt": 10}]),
    ]
    res = await staff_pipeline_stats_repo.pipeline_workload_for_domain(
        db, role_scope="ACADEMIC_STAFF", domain="academic", user_id=5, departments=(1,), days=30
    )
    kpi_map = {k.key: k.value for k in res.kpis}
    assert kpi_map["recent_upload_jobs"] == 10
    assert kpi_map["upload_success_rate"] == 80.0
    assert kpi_map["my_assigned_issues"] == 1
    assert res.top_error_codes[0].error_code == "MISSING_REQUIRED_FIELD"

    # HR assignment monitoring
    db2 = AsyncMock()
    db2.execute.side_effect = [
        _mappings_result(
            [
                {
                    "total": 50,
                    "expiring": 3,
                    "overdue": 1,
                    "departed_active": 1,
                    "last_sync": None,
                }
            ]
        ),
        _mappings_result(
            [
                {
                    "assignment_id": 101,
                    "employee_code": "NV0001",
                    "full_name": "Nguyễn Văn A",
                    "employee_status": "RESIGNED",
                    "department_name": "Khoa CNTT",
                    "position_name": "Giảng viên",
                    "start_date": date(2023, 1, 1),
                    "end_date": date(2026, 12, 31),
                }
            ]
        ),
    ]
    hr_res = await staff_hr_stats_repo.hr_staff_assignment_monitoring(
        db2, (3,), staff_hr_stats_repo.StaffHRStatsFilters()
    )
    assert hr_res.action_items[0].issue_type == "DEPARTED_WITH_ACTIVE_ASSIGNMENT"


@pytest.mark.asyncio
async def test_viewer_executive_overview_counts_published_records_once(monkeypatch):
    db = AsyncMock()
    now = datetime(2026, 12, 1, tzinfo=UTC)
    monkeypatch.setattr(
        viewer_stats_repo.viewer_service,
        "overview",
        AsyncMock(
            return_value=ViewerOverview(
                summary=ViewerSummary(datasets=3, sources=3, ready_domains=3),
                domains=[
                    DomainOverview(
                        domain="hr",
                        name="Nhân sự",
                        status="READY",
                        datasets=1,
                        sources=PublicationStats(total=1, current=1),
                        last_published_at=now,
                        highlight_metric=None,
                        message=None,
                    ),
                    DomainOverview(
                        domain="academic",
                        name="Đào tạo",
                        status="READY",
                        datasets=1,
                        sources=PublicationStats(total=1, current=1),
                        last_published_at=now,
                        highlight_metric=None,
                        message=None,
                    ),
                    DomainOverview(
                        domain="admissions",
                        name="Tuyển sinh",
                        status="PENDING",
                        datasets=1,
                        sources=PublicationStats(total=1, current=0, not_current=1),
                        last_published_at=None,
                        highlight_metric=None,
                        message="Chưa có dữ liệu Gold hiện hành",
                    ),
                ],
            )
        ),
    )
    monkeypatch.setattr(
        viewer_stats_repo.viewer_service,
        "quality_overview",
        AsyncMock(
            return_value=QualityOverview(
                quality={"total": 4, "assigned": 1, "pending_verification": 1, "verified": 2},
                publication=PublicationStats(total=3, current=2, not_current=1),
                freshness={"hr": now, "academic": now, "admissions": None},
            )
        ),
    )
    # Headlines count published business records once, not per-file Gold record_count.
    counts = AsyncMock(return_value={"students": 12500, "applicants": 0, "employees": 640})
    monkeypatch.setattr(viewer_stats_repo, "published_counts", counts)
    res = await viewer_stats_repo.viewer_executive_overview(db, ViewerStatsFilters())
    assert res.role_scope == "VIEWER"
    assert res.domain == "university"
    kpi_map = {k.key: k for k in res.kpis}
    assert kpi_map["gold_students_total"].value == 12500
    assert kpi_map["gold_employees_total"].value == 640
    assert kpi_map["gold_applicants_total"].value == 0
    assert kpi_map["gold_applicants_total"].availability_status == "NO_DATA"
    counts.assert_awaited_once_with(db, ("academic", "admissions", "hr"), None)
    db.execute.assert_not_awaited()
