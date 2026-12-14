"""Comprehensive contract tests for Academic Manager Executive Dashboard API."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.deps import get_current_user
from app.core.exceptions import AppException, app_exception_handler
from app.dependencies import get_db
from app.modules.manager import access
from app.modules.manager.analytics_schemas import ManagerDashboardFilters
from app.modules.manager.metric_registry import METRICS_BY_KEY
from app.modules.manager.router import router
from app.repositories import manager_analytics_repo, manager_teaching_repo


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


def _academic_mgr() -> access.ManagerAccess:
    return access.ManagerAccess(
        context=access.ManagerContext(
            user_id=21,
            roles=["ACADEMIC_MANAGER"],
            domains=[],
            departments=[],
            default_domain="academic",
            note="",
        ),
        scopes=(("academic", 10),),
    )


# 1. Metric Registry completeness for new academic metrics
def test_new_academic_metrics_registered_with_full_metadata():
    for key in ("total_programs", "lecturer_assignment_rate", "incomplete_student_profiles"):
        defn = METRICS_BY_KEY[key]
        assert defn.domain == "academic"
        assert defn.business_definition
        assert defn.counting_unit
        assert defn.data_source
        assert defn.aggregation_formula
        assert defn.required_permissions == ("ACADEMIC_MANAGER",)
        assert defn.default_availability == "AVAILABLE"
    # Catalog metric must NOT support semester_code or academic_year
    assert "semester_code" not in METRICS_BY_KEY["total_programs"].supported_filters
    assert "academic_year" not in METRICS_BY_KEY["total_programs"].supported_filters
    assert "faculty_code" in METRICS_BY_KEY["total_programs"].supported_filters
    assert "major_code" in METRICS_BY_KEY["total_programs"].supported_filters


# 2. Total programs: counts distinct programs, never joins curriculum, ignores semester filter
@pytest.mark.asyncio
async def test_total_programs_ignores_curriculum_and_semester_filter():
    now = datetime(2026, 4, 1, tzinfo=UTC)
    db = AsyncMock()
    db.execute.return_value = _mappings_result([{"total_programs": 14, "last_sync": now}])

    count, last_sync = await manager_analytics_repo._academic_total_programs(
        db,
        (10,),
        ManagerDashboardFilters(
            domain="academic",
            semester_code="2025-2026-1",
            academic_year="2025-2026",
            faculty_code="CNTT",
        ),
    )
    assert count == 14
    assert last_sync == now
    sql = str(db.execute.call_args[0][0]).lower()
    assert "curriculum" not in sql
    assert "semester_code" not in sql
    assert "program_id" in sql


# 3. Student enrollment trend: multiple semesters (chronological) & single semester (no mock history)
@pytest.mark.asyncio
async def test_student_enrollment_trend_multiple_semesters_chronological():
    db = AsyncMock()
    # DB returns DESC order (most recent first), helper reverses to chronological order
    db.execute.return_value = _mappings_result(
        [
            {
                "semester_code": "2025-2026-2",
                "academic_year": "2025-2026",
                "start_date": date(2026, 1, 15),
                "student_count": 320,
            },
            {
                "semester_code": "2025-2026-1",
                "academic_year": "2025-2026",
                "start_date": date(2025, 9, 1),
                "student_count": 295,
            },
        ]
    )
    trend = await manager_analytics_repo._academic_student_enrollment_trend(
        db, (10,), ManagerDashboardFilters(domain="academic")
    )
    assert trend.availability_status == "AVAILABLE"
    assert len(trend.items) == 2
    assert [i.semester_code for i in trend.items] == ["2025-2026-1", "2025-2026-2"]
    assert [i.period_order for i in trend.items] == [1, 2]
    assert [i.student_count for i in trend.items] == [295, 320]
    sql = str(db.execute.call_args[0][0]).lower()
    assert "distinct" in sql and "student_id" in sql


@pytest.mark.asyncio
async def test_student_enrollment_trend_single_semester_and_empty():
    db = AsyncMock()
    db.execute.return_value = _mappings_result(
        [
            {
                "semester_code": "2025-2026-1",
                "academic_year": "2025-2026",
                "start_date": date(2025, 9, 1),
                "student_count": 180,
            }
        ]
    )
    single = await manager_analytics_repo._academic_student_enrollment_trend(
        db, (10,), ManagerDashboardFilters(domain="academic")
    )
    assert single.availability_status == "AVAILABLE"
    assert len(single.items) == 1
    assert single.note and "1 học kỳ" in single.note

    db.execute.return_value = _mappings_result([])
    empty = await manager_analytics_repo._academic_student_enrollment_trend(
        db, (10,), ManagerDashboardFilters(domain="academic")
    )
    assert empty.availability_status == "NO_DATA"
    assert empty.items == []


# 4. Lecturer assignment consistency, pass rate by major, faculty performance (weighted, not averaged),
#    incomplete student profiles (unique students, not sum of field errors), and >100 records scale
@pytest.mark.asyncio
async def test_academic_dashboard_full_contracts_and_over_100_records(monkeypatch):
    now = datetime(2026, 4, 10, tzinfo=UTC)
    db = AsyncMock()
    db.execute.side_effect = [
        # 1. students (350 unique > 100)
        _mappings_result([{"unique_students": 350, "active_students": 310, "last_sync": now}]),
        # 2. classes (120 classes > 100)
        _mappings_result([{"total_classes": 120, "last_sync": now}]),
        # 3. enrollments (1250 total > 100, 1000 graded, 250 pending, 820 passed, 180 failed)
        _mappings_result(
            [
                {
                    "total_enrollments": 1250,
                    "enrolled_students": 300,
                    "graded": 1000,
                    "ungraded": 250,
                    "passed": 820,
                    "failed": 180,
                    "last_sync": now,
                }
            ]
        ),
        # 4. total_programs
        _mappings_result([{"total_programs": 18, "last_sync": now}]),
        # 5. incomplete_student_profiles:
        #    1 student missing BOTH identity and status -> incomplete_students=1 (NOT 1+1=2!)
        _mappings_result(
            [
                {
                    "total_students": 350,
                    "incomplete_students": 1,
                    "missing_identity": 1,
                    "missing_placement": 0,
                    "missing_status": 1,
                }
            ]
        ),
        # 6-9. students_by_faculty, students_by_major, students_by_cohort, classes_by_semester
        _mappings_result(
            [
                {"key": "CNTT", "label": "Khoa CNTT", "value": 250},
                {"key": "KT", "label": "Khoa Kinh tế", "value": 100},
            ]
        ),
        _mappings_result(
            [
                {"key": "KTPM", "label": "Kỹ thuật phần mềm", "value": 200},
                {"key": "KHMT", "label": "Khoa học máy tính", "value": 50},
            ]
        ),
        _mappings_result([{"key": "2024", "label": "2024", "value": 350}]),
        _mappings_result([{"key": "2025-2026-2", "academic_year": "2025-2026", "value": 120}]),
        # 10. student_enrollment_trend
        _mappings_result(
            [
                {
                    "semester_code": "2025-2026-2",
                    "academic_year": "2025-2026",
                    "start_date": date(2026, 1, 15),
                    "student_count": 300,
                },
                {
                    "semester_code": "2025-2026-1",
                    "academic_year": "2025-2026",
                    "start_date": date(2025, 9, 1),
                    "student_count": 280,
                },
            ]
        ),
        # 11. pass_rate_by_major:
        #     KTPM: 900 graded, 720 passed (80.0%)
        #     KHMT: 100 graded, 100 passed (100.0%)
        #     Note: unweighted average of majors would be 90.0%,
        #           but true faculty CNTT pass_rate = (720+100)/(900+100) = 82.0%!
        _mappings_result(
            [
                {
                    "major_code": "KTPM",
                    "major_name": "Kỹ thuật phần mềm",
                    "total_enrollments": 1100,
                    "graded_count": 900,
                    "passed_count": 720,
                    "failed_count": 180,
                },
                {
                    "major_code": "KHMT",
                    "major_name": "Khoa học máy tính",
                    "total_enrollments": 150,
                    "graded_count": 100,
                    "passed_count": 100,
                    "failed_count": 0,
                },
            ]
        ),
        # 12. faculty_performance (direct aggregation: 820/1000 = 82.0%, NOT 90.0%)
        _mappings_result(
            [
                {
                    "department_code": "CNTT",
                    "department_name": "Khoa CNTT",
                    "total_enrollments": 1250,
                    "graded_count": 1000,
                    "passed_count": 820,
                    "failed_count": 180,
                }
            ]
        ),
        # 13-15. previous semester comparison for semester_code="2025-2026-2"
        _scalar_result(date(2026, 1, 15)),
        _scalar_result("2025-2026-1"),
        _mappings_result(
            [{"department_code": "CNTT", "graded_count": 500, "passed_count": 400}]  # 80.0%
        ),
        # 16. filter options
        _mappings_result([]),
    ]
    # 15 unassigned out of 120 classes -> 105 assigned (even if some have multiple lecturers)
    monkeypatch.setattr(
        manager_teaching_repo,
        "teaching_dashboard_extras",
        AsyncMock(return_value=(15, 42, [])),
    )

    res = await manager_analytics_repo.read_domain_dashboard(
        db,
        _academic_mgr(),
        ManagerDashboardFilters(
            domain="academic",
            academic_year="2025-2026",
            semester_code="2025-2026-2",
            faculty_code="CNTT",
        ),
    )
    by_key = {m.metric_key: m for m in res.metrics}

    # Total programs
    assert by_key["total_programs"].value == 18
    assert by_key["total_programs"].availability_status == "AVAILABLE"

    # Lecturer assignment consistency
    assert res.lecturer_assignment is not None
    assert res.lecturer_assignment.sections_requiring_lecturer == 120
    assert res.lecturer_assignment.assigned_sections == 105
    assert res.lecturer_assignment.unassigned_sections == 15
    assert res.lecturer_assignment.assignment_rate == 87.5
    assert res.lecturer_assignment.availability_status == "AVAILABLE"
    assert by_key["lecturer_assignment_rate"].value == 87.5
    assert by_key["unassigned_sections"].value == 15

    # Incomplete student profiles: 1 unique student (not 2)
    assert res.incomplete_student_profiles is not None
    assert res.incomplete_student_profiles.incomplete_student_count == 1
    assert res.incomplete_student_profiles.total_students_evaluated == 350
    assert len(res.incomplete_student_profiles.missing_field_groups) == 2
    assert by_key["incomplete_student_profiles"].value == 1

    # Pass rate by major
    assert res.pass_rate_by_major is not None
    assert len(res.pass_rate_by_major) == 2
    ktpm = res.pass_rate_by_major[0]
    assert ktpm.major_code == "KTPM"
    assert ktpm.pending_count == 200
    assert ktpm.pass_rate == 80.0
    assert ktpm.grade_completion_rate == 81.82

    # Faculty performance: true weighted pass_rate 82.0% (not 90.0%), +2.0 pp vs prior 80.0%
    assert res.faculty_performance is not None
    cntt = next(f for f in res.faculty_performance if f.department_code == "CNTT")
    assert cntt.student_count == 250
    assert cntt.pass_rate == 82.0
    assert cntt.previous_pass_rate == 80.0
    assert cntt.change_pp == 2.0
    assert cntt.availability_status == "AVAILABLE"
    # Faculty KT has 100 students but 0 enrollments -> NOT_EVALUATED, pass_rate=None
    kt = next(f for f in res.faculty_performance if f.department_code == "KT")
    assert kt.student_count == 100
    assert kt.pass_rate is None
    assert kt.availability_status == "NOT_EVALUATED"


# 5. Empty dataset & zero denominator: NO_DATA / NOT_EVALUATED, never 0% or fake zeros
@pytest.mark.asyncio
async def test_academic_dashboard_empty_dataset_and_zero_denominators(monkeypatch):
    db = AsyncMock()
    db.execute.side_effect = [
        _mappings_result([{"unique_students": 0, "active_students": 0, "last_sync": None}]),
        _mappings_result([{"total_classes": 0, "last_sync": None}]),
        _mappings_result(
            [
                {
                    "total_enrollments": 0,
                    "enrolled_students": 0,
                    "graded": 0,
                    "ungraded": 0,
                    "passed": 0,
                    "failed": 0,
                    "last_sync": None,
                }
            ]
        ),
        _mappings_result([{"total_programs": 0, "last_sync": None}]),
        _mappings_result(
            [
                {
                    "total_students": 0,
                    "incomplete_students": 0,
                    "missing_identity": 0,
                    "missing_placement": 0,
                    "missing_status": 0,
                }
            ]
        ),
        _mappings_result([]),
        _mappings_result([]),
        _mappings_result([]),
        _mappings_result([]),
        _mappings_result([]),
        _mappings_result([]),
        _mappings_result([]),
        _mappings_result([]),
    ]
    monkeypatch.setattr(
        manager_teaching_repo,
        "teaching_dashboard_extras",
        AsyncMock(return_value=(0, 0, [])),
    )

    res = await manager_analytics_repo.read_domain_dashboard(
        db, _academic_mgr(), ManagerDashboardFilters(domain="academic")
    )
    by_key = {m.metric_key: m for m in res.metrics}
    assert by_key["total_programs"].value is None
    assert by_key["total_programs"].availability_status == "NO_DATA"
    assert by_key["unassigned_sections"].value is None
    assert by_key["unassigned_sections"].availability_status == "NO_DATA"
    assert by_key["lecturer_assignment_rate"].value is None
    assert by_key["lecturer_assignment_rate"].availability_status == "NOT_EVALUATED"
    assert by_key["pass_rate"].value is None
    assert by_key["pass_rate"].availability_status == "NOT_EVALUATED"
    assert by_key["incomplete_student_profiles"].value is None
    assert by_key["incomplete_student_profiles"].availability_status == "NO_DATA"
    assert res.lecturer_assignment is not None
    assert res.lecturer_assignment.assignment_rate is None
    assert res.lecturer_assignment.availability_status == "NO_DATA"
    assert res.student_enrollment_trend is not None
    assert res.student_enrollment_trend.availability_status == "NO_DATA"


# 6. Cross-domain authorization: HR_MANAGER cannot access academic dashboard
def test_hr_manager_blocked_from_academic_dashboard(monkeypatch):
    app = FastAPI()
    app.add_exception_handler(AppException, app_exception_handler)
    app.include_router(router, prefix="/api/v1")
    db = AsyncMock()
    app.dependency_overrides[get_current_user] = lambda: {"sub": "33", "roles": ["HR_MANAGER"]}
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"HR_MANAGER"}))
    monkeypatch.setattr(
        access,
        "active_departments",
        AsyncMock(
            return_value=[
                {"department_id": 7, "department_code": "PNS", "department_name": "Phòng Nhân sự"}
            ]
        ),
    )
    client = TestClient(app)
    resp = client.get("/api/v1/manager/dashboard?domain=academic")
    assert resp.status_code == 403
    db.execute.assert_not_called()
