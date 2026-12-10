"""Access/contract tests independent of database availability."""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.core.deps import get_current_user
from app.core.exceptions import AppException
from app.main import create_app
from app.modules.dashboard import role_router
from app.modules.dashboard.role_catalog import REPORTS
from app.modules.dashboard.role_schemas import RoleDashboardFilters
from app.repositories import role_dashboard_repo as repo


def test_exactly_35_documented_routes():
    schema = create_app().openapi()
    assert sum(map(len, REPORTS.values())) == 35
    for (audience, domain), reports in REPORTS.items():
        for report in reports:
            path = f"/api/v1/{audience}/dashboard/{report}" if audience == "viewer" else f"/api/v1/{audience}/{domain}/dashboard/{report}"
            assert schema["paths"][path]["get"]["responses"]["200"]


@pytest.mark.parametrize("role", ["VIEWER", "HR_STAFF", "ACADEMIC_STAFF", "ADMISSIONS_STAFF", "HR_MANAGER", "ACADEMIC_MANAGER", "ADMISSIONS_MANAGER"])
def test_all_cross_role_routes_denied_without_statistics_query(role, monkeypatch):
    app = create_app()
    db = AsyncMock()
    app.dependency_overrides[get_current_user] = lambda: {"sub": "99", "roles": [role]}
    app.dependency_overrides[role_router.dashboard_db] = lambda: db
    reader = AsyncMock()
    monkeypatch.setattr(repo, "read", reader)
    with TestClient(app) as client:
        for (audience, domain), reports in REPORTS.items():
            expected = "VIEWER" if audience == "viewer" else f"{domain.upper()}_{audience.upper()}"
            if expected == role:
                continue
            for report in reports:
                path = f"/{audience}/dashboard/{report}" if audience == "viewer" else f"/{audience}/{domain}/dashboard/{report}"
                assert client.get("/api/v1" + path).status_code == 403
    reader.assert_not_awaited()
    db.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_staff_multiple_assignments_do_not_expand_domain(monkeypatch):
    monkeypatch.setattr(role_router, "active_department_choices", AsyncMock(return_value=[
        {"department_id": 1, "department_code": "PNS"},
        {"department_id": 2, "department_code": "PTS"},
    ]))
    role, departments = await role_router.authorize(AsyncMock(), {"sub": "9", "roles": ["HR_STAFF"]}, "staff", "hr")
    assert role == "HR_STAFF"
    assert departments == (1,)


@pytest.mark.asyncio
async def test_unsupported_filters_rejected_before_query():
    db = AsyncMock()
    with pytest.raises(AppException) as caught:
        await repo.read(db,audience="viewer",domain="university",report="hr",role="VIEWER",departments=None,filters=RoleDashboardFilters(semester_code="HK1"))
    assert caught.value.status_code == 422
    db.execute.assert_not_awaited()


def test_count_contract_and_dates():
    assert repo.metric("x","x",0).value == 0
    rate = repo.metric("x","x",None,numerator=0,denominator=0)
    assert rate.value is None
    assert rate.availability_status == "NOT_EVALUATED"
    with pytest.raises(ValueError, match="application_from"):
        RoleDashboardFilters(application_from="2026-12-10", application_through="2026-12-01")
