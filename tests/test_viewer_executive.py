"""Dashboard điều hành của VIEWER: chuyển chỉ số, tỷ lệ SV/GV, luật cảnh báo và phân quyền."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.deps import get_current_user
from app.core.exceptions import AppException, app_exception_handler
from app.dependencies import get_db
from app.modules.viewer import executive
from app.modules.viewer.router import router
from app.repositories import hr_dashboard_repo as hr
from app.repositories import viewer_executive_repo as repo
from app.shared.executive_dashboard import ExecutiveDashboard, ExecutiveMeta
from app.shared.hr_dashboard import HrAssignmentAlerts, HrDashboardMeta


def _metric(key, value, *, unit="hồ sơ", status="AVAILABLE"):
    return SimpleNamespace(
        metric_key=key,
        business_label=key,
        business_definition=f"Định nghĩa {key}",
        unit_label=unit,
        value=value,
        availability_status=status,
        note=None,
    )


def _faculty(code, name, graded, passed):
    return SimpleNamespace(
        department_code=code,
        department_name=name,
        student_count=10,
        total_enrollments=graded,
        graded_count=graded,
        passed_count=passed,
        failed_count=graded - passed,
        pass_rate=round(passed * 100 / graded, 2) if graded else None,
        grade_completion_rate=100.0,
    )


def test_kpi_from_metric_maps_status_and_never_turns_missing_into_zero():
    dashboard = SimpleNamespace(
        metrics=[
            _metric("total_applications", 20),
            _metric("acceptance_rate", None, unit="%", status="NOT_EVALUATED"),
            _metric("admission_quota", None, status="UNSUPPORTED_API"),
        ]
    )
    ok = repo.kpi_from_metric(dashboard, "total_applications", "admissions", label="Hồ sơ")
    assert (ok.value, ok.availability_status, ok.label, ok.domain) == (
        20,
        "AVAILABLE",
        "Hồ sơ",
        "admissions",
    )
    rate = repo.kpi_from_metric(dashboard, "acceptance_rate", "admissions")
    assert (rate.value, rate.availability_status) == (None, "NOT_EVALUATED")
    unsupported = repo.kpi_from_metric(dashboard, "admission_quota", "admissions")
    assert unsupported.availability_status == "NOT_EVALUATED"
    missing = repo.kpi_from_metric(None, "pass_rate", "academic")
    assert (missing.value, missing.availability_status) == (None, "NOT_EVALUATED")


def test_student_lecturer_ratio():
    students = repo.kpi_from_metric(
        SimpleNamespace(metrics=[_metric("active_students", 100)]), "active_students", "academic"
    )
    lecturers = repo.kpi_from_hr(hr.count_kpi("active_lecturers", "GV", 32, "người", "d"))
    ratio = executive._ratio_kpi(students, lecturers)
    assert (ratio.value, ratio.numerator, ratio.denominator, ratio.domain) == (
        3.1,
        100,
        32,
        "university",
    )
    no_lecturers = repo.kpi_from_hr(hr.count_kpi("active_lecturers", "GV", 0, "người", "d"))
    assert executive._ratio_kpi(students, no_lecturers).availability_status == "NOT_EVALUATED"


def test_student_status_labels():
    assert repo.student_status_label("Active") == ("studying", "Đang học")
    assert repo.student_status_label("RESERVED")[1] == "Bảo lưu, tạm dừng"
    assert repo.student_status_label("graduated")[1] == "Đã tốt nghiệp"
    assert repo.degree_level_label("Bachelor") == ("bachelor", "Đại học")


@pytest.mark.asyncio
async def test_alerts_follow_stated_rules(monkeypatch):
    academic = SimpleNamespace(
        metrics=[_metric("grade_completion_rate", 72.5, unit="%")],
        faculty_performance=[
            _faculty("CNTT", "Khoa CNTT", 40, 18),  # 45% -> cao
            _faculty("KT", "Khoa Kinh tế", 40, 26),  # 65% -> trung bình
            _faculty("NN", "Khoa Ngoại ngữ", 10, 2),  # ít lượt có điểm -> bỏ qua
            _faculty("XD", "Khoa Xây dựng", 40, 36),  # 90% -> không cảnh báo
        ],
        lecturer_assignment=SimpleNamespace(unassigned_sections=3, sections_requiring_lecturer=24),
    )
    admissions = SimpleNamespace(
        metrics=[
            _metric("admitted_count", 50),
            _metric("confirmed_count", 41),
            _metric("pending_count", 0),
        ]
    )

    async def dashboards(_db, domain):
        return academic if domain == "academic" else admissions

    monkeypatch.setattr(repo, "manager_dashboard", dashboards)
    assignments = HrAssignmentAlerts(
        meta=HrDashboardMeta(
            audience="manager",
            report="assignment-alerts",
            as_of=date(2026, 12, 12),
            source_datasets=1,
            scope_note="",
        ),
        horizon_days=60,
        limit=1,
        offset=0,
        kpis=[
            hr.count_kpi("departed_active", "x", 2, "phân công", "d"),
            hr.count_kpi("overdue_active", "x", 0, "phân công", "d"),
            hr.count_kpi("expiring_soon", "x", 6, "phân công", "d"),
        ],
    )
    monkeypatch.setattr(hr, "assignment_alerts", AsyncMock(return_value=assignments))
    sources = SimpleNamespace(
        current=10,
        total=10,
        gold_job_failed=0,
        sync_failed=0,
        not_current=0,
        datasets_without_scope=0,
    )
    monkeypatch.setattr(
        executive.service,
        "overview",
        AsyncMock(
            return_value=SimpleNamespace(
                domains=[
                    SimpleNamespace(domain="hr", name="Nhân sự", status="READY", sources=sources)
                ]
            )
        ),
    )
    monkeypatch.setattr(
        executive.service,
        "quality_overview",
        AsyncMock(
            return_value=SimpleNamespace(
                quality=SimpleNamespace(assigned=0, pending_verification=0)
            )
        ),
    )

    result = await executive.alerts(AsyncMock())

    keys = {item.key: item for item in result.items}
    assert keys["low_pass_rate_CNTT"].severity == "high"
    assert keys["low_pass_rate_KT"].severity == "medium"
    assert "low_pass_rate_NN" not in keys
    assert "low_pass_rate_XD" not in keys
    assert keys["unassigned_sections"].value == 3
    assert keys["grade_completion"].severity == "low"
    assert keys["unconfirmed_admitted"].value == 9
    assert "pending_results" not in keys
    assert keys["departed_active"].severity == "high"
    assert "overdue_active" not in keys
    assert keys["expiring_soon"].severity == "low"
    assert [item.severity for item in result.items] == sorted(
        (item.severity for item in result.items), key=executive.SEVERITY_ORDER.__getitem__
    )
    assert result.counts == {"high": 2, "medium": 3, "low": 2}
    assert all(item.rule for item in result.items)


def _empty(report):
    return ExecutiveDashboard(
        meta=ExecutiveMeta(report=report, as_of=date(2026, 12, 12), scope_note="")
    )


def _client(roles):
    app = FastAPI()
    app.add_exception_handler(AppException, app_exception_handler)
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: {"sub": "9", "roles": roles}
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    return TestClient(app)


@pytest.mark.parametrize("report", ["overview", "admissions", "academic", "workforce"])
def test_viewer_reads_executive_dashboards(monkeypatch, report):
    monkeypatch.setattr(executive, report, AsyncMock(return_value=_empty(report)))

    response = _client(["VIEWER"]).get(f"/api/v1/viewer/executive/{report}")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["meta"]["report"] == report


@pytest.mark.parametrize("roles", [["HR_MANAGER"], ["ACADEMIC_STAFF"]])
def test_other_roles_cannot_read_executive_dashboard(monkeypatch, roles):
    reader = AsyncMock()
    monkeypatch.setattr(executive, "overview", reader)

    response = _client(roles).get("/api/v1/viewer/executive/overview")

    assert response.status_code == 403
    reader.assert_not_awaited()
