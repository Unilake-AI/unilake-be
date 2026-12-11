"""Unit and API tests for Department Manager Analytics Foundation."""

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
from app.modules.manager.analytics_schemas import (
    BreakdownItem,
    DatasetQualitySummaryItem,
    DatasetQualitySupervisionResponse,
    IngestionQualitySummary,
    IngestionSyncSummary,
    ManagerChart,
    ManagerDashboardFilters,
    ManagerIngestionItem,
    ManagerIngestionPage,
    TeachingCourseItem,
    TeachingCoursesResponse,
    TeachingLecturerItem,
    TeachingLecturersResponse,
    TeachingSectionItem,
    TeachingSectionsResponse,
)
from app.modules.manager.metric_registry import METRIC_REGISTRY, METRICS_BY_KEY
from app.modules.manager.router import router
from app.repositories import (
    manager_analytics_repo,
    manager_teaching_repo,
    staff_admissions_analytics,
)


@pytest.fixture
def env(monkeypatch):
    app = FastAPI()
    app.add_exception_handler(AppException, app_exception_handler)
    app.include_router(router, prefix="/api/v1")
    user = {"sub": "21", "roles": ["ACADEMIC_MANAGER"]}
    roles = AsyncMock(return_value={"ACADEMIC_MANAGER"})
    departments = AsyncMock(
        return_value=[
            {"department_id": 10, "department_code": "PDT", "department_name": "Phòng Đào tạo"}
        ]
    )
    db = AsyncMock()
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(access, "active_roles", roles)
    monkeypatch.setattr(access, "active_departments", departments)
    return TestClient(app), user, roles, departments, db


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


# 1. Cross-domain & department scope authorization
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/manager/dashboard?domain=hr",
        "/api/v1/manager/dashboard?domain=admissions",
        "/api/v1/manager/metrics/registry?domain=hr",
        "/api/v1/manager/quality/datasets?domain=admissions",
        "/api/v1/manager/ingestion?domain=hr",
    ],
)
def test_cross_domain_authorization_blocked(env, path):
    client, _, _, _, db = env
    resp = client.get(path)
    assert resp.status_code == 403
    db.execute.assert_not_called()


def test_department_scope_mismatch_blocked(env):
    client, _, _, departments, db = env
    departments.return_value = [
        {"department_id": 7, "department_code": "PNS", "department_name": "Phòng Nhân sự"}
    ]
    assert client.get("/api/v1/manager/dashboard").status_code == 403
    assert client.get("/api/v1/manager/quality/datasets").status_code == 403
    assert client.get("/api/v1/manager/ingestion").status_code == 403
    db.execute.assert_not_called()


# 2. Metric Definition Registry
def test_metric_registry_contract_and_unsupported_metrics(env):
    client, _, _, _, _ = env
    resp = client.get("/api/v1/manager/metrics/registry")
    assert resp.status_code == 200
    items = resp.json()
    keys = {item["metric_key"] for item in items}
    assert "unique_students" in keys
    assert "active_students" in keys
    assert "pass_rate" in keys
    assert "gpa" in keys
    # Cross-domain metrics must not leak
    assert "unique_employees" not in keys
    assert "unique_applicants" not in keys
    gpa = next(item for item in items if item["metric_key"] == "gpa")
    assert gpa["availability_status"] == "UNSUPPORTED_API"
    # All registry entries have stable ASCII keys (not Vietnamese titles)
    for m in METRIC_REGISTRY:
        assert m.metric_key.isascii()
        assert " " not in m.metric_key
        assert m.counting_unit
        assert m.data_source
        assert m.aggregation_formula
        assert m.required_permissions


# 3. Academic Manager Analytics: ungraded != failed, denominator 0 -> NOT_EVALUATED, >100 records
@pytest.mark.asyncio
async def test_academic_dashboard_distinguishes_ungraded_and_zero_denominator(monkeypatch):
    now = datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
    db = AsyncMock()
    db.execute.side_effect = [
        # students
        _mappings_result([{"unique_students": 150, "active_students": 120, "last_sync": now}]),
        # classes
        _mappings_result([{"total_classes": 12, "last_sync": now}]),
        # enrollments: 250 total, 0 graded, 250 ungraded -> pass_rate must be None / NOT_EVALUATED
        _mappings_result(
            [
                {
                    "total_enrollments": 250,
                    "enrolled_students": 110,
                    "graded": 0,
                    "ungraded": 250,
                    "passed": 0,
                    "failed": 0,
                    "last_sync": now,
                }
            ]
        ),
        # total_programs
        _mappings_result([{"total_programs": 5, "last_sync": now}]),
        # incomplete_student_profiles
        _mappings_result(
            [
                {
                    "total_students": 150,
                    "incomplete_students": 0,
                    "missing_identity": 0,
                    "missing_placement": 0,
                    "missing_status": 0,
                }
            ]
        ),
        # students_by_faculty, students_by_major, students_by_cohort, classes_by_semester
        _mappings_result([{"key": "CNTT", "label": "Công nghệ thông tin", "value": 150}]),
        _mappings_result([{"key": "KTPM", "label": "Kỹ thuật phần mềm", "value": 150}]),
        _mappings_result([{"key": "2024", "label": "2024", "value": 150}]),
        _mappings_result([{"key": "2025-2026-1", "academic_year": "2025-2026", "value": 12}]),
        # student_enrollment_trend
        _mappings_result(
            [
                {
                    "semester_code": "2025-2026-1",
                    "academic_year": "2025-2026",
                    "start_date": date(2025, 9, 1),
                    "student_count": 110,
                }
            ]
        ),
        # pass_rate_by_major
        _mappings_result(
            [
                {
                    "major_code": "KTPM",
                    "major_name": "Kỹ thuật phần mềm",
                    "total_enrollments": 250,
                    "graded_count": 0,
                    "passed_count": 0,
                    "failed_count": 0,
                }
            ]
        ),
        # faculty_performance
        _mappings_result(
            [
                {
                    "department_code": "CNTT",
                    "department_name": "Công nghệ thông tin",
                    "total_enrollments": 250,
                    "graded_count": 0,
                    "passed_count": 0,
                    "failed_count": 0,
                }
            ]
        ),
        # previous semester lookup (None -> no prior semester)
        _scalar_result(None),
        # filter options
        _mappings_result([]),
    ]
    teaching_charts = [
        ManagerChart(
            chart_id=cid,
            label=cid,
            counting_unit="class",
            unit_label="lớp",
            data_source="app.class",
            items=[BreakdownItem(key="CNTT", label="CNTT", value=12)],
        )
        for cid in (
            "sections_by_faculty",
            "enrollments_by_faculty",
            "avg_class_size_by_faculty",
            "enrollments_by_course",
            "classes_by_lecturer",
            "class_size_distribution",
        )
    ]
    monkeypatch.setattr(
        manager_teaching_repo,
        "teaching_dashboard_extras",
        AsyncMock(return_value=(3, 9, teaching_charts)),
    )
    mgr = access.ManagerAccess(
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
    res = await manager_analytics_repo.read_domain_dashboard(
        db, mgr, ManagerDashboardFilters(domain="academic", semester_code="2025-2026-1")
    )
    by_key = {m.metric_key: m for m in res.metrics}
    assert by_key["unique_students"].value == 150
    assert by_key["active_students"].value == 120
    assert by_key["enrolled_students_in_period"].value == 110
    assert by_key["unassigned_sections"].value == 3
    assert by_key["assigned_lecturers_count"].value == 9
    assert by_key["total_enrollments"].value == 250
    assert by_key["ungraded_enrollments"].value == 250
    assert by_key["graded_enrollments"].value == 0
    assert by_key["graded_enrollments"].availability_status == "AVAILABLE"  # actual zero!
    assert by_key["failed_enrollments"].value is None
    assert by_key["failed_enrollments"].availability_status == "NOT_EVALUATED"
    assert by_key["pass_rate"].value is None
    assert by_key["pass_rate"].availability_status == "NOT_EVALUATED"
    assert by_key["grade_completion_rate"].value == 0.0
    assert by_key["grade_completion_rate"].availability_status == "AVAILABLE"
    chart_ids = [c.chart_id for c in res.charts]
    assert chart_ids == [
        "students_by_faculty",
        "students_by_major",
        "students_by_cohort",
        "classes_by_semester",
        "sections_by_faculty",
        "enrollments_by_faculty",
        "avg_class_size_by_faculty",
        "enrollments_by_course",
        "classes_by_lecturer",
        "class_size_distribution",
        "student_enrollment_trend",
        "pass_rate_by_major",
        "faculty_performance",
    ]


# 4. Admissions Manager Analytics: reuses Staff aggregation, exact rate denominators
@pytest.mark.asyncio
async def test_admissions_dashboard_reuses_staff_aggregation_and_rates(monkeypatch):
    now = datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
    db = AsyncMock()
    db.execute.side_effect = [
        # active sources
        _mappings_result([{"value": 5, "label": "Portal Tuyển sinh"}]),
        # namespace lookup: bản ghi gold được gắn theo mã số nguồn (source_system_id)
        _scalar_result(7),
        # số hồ sơ theo năm và theo ngày nộp, để so sánh giữa các năm
        _mappings_result(
            [
                {
                    "year_label": "2026",
                    "application_date": date(2026, 6, 1),
                    "applications": 150,
                    "decided": 120,
                    "admitted": 90,
                    "confirmed": 70,
                },
                {
                    "year_label": "2026",
                    "application_date": date(2026, 6, 4),
                    "applications": 50,
                    "decided": 40,
                    "admitted": 30,
                    "confirmed": 20,
                },
                {
                    "year_label": "2025",
                    "application_date": date(2025, 6, 2),
                    "applications": 170,
                    "decided": 170,
                    "admitted": 100,
                    "confirmed": 80,
                },
            ]
        ),
        # unique applicants (distinct from confirmed applications!)
        _mappings_result([{"unique_applicants": 180, "last_sync": now}]),
        # filter options
        _mappings_result([]),
    ]
    fake_agg_payload = {
        "by_major": [
            {
                "major_code": "CNTT",
                "major_name": "Công nghệ thông tin",
                "application_count": 200,
                "finalized_count": 160,
                "admitted_count": 120,
                "rejected_count": 40,
                "pending_result_count": 40,
                "confirmed_count": 90,
            }
        ],
        "by_method": [
            {
                "method_code": "THPT",
                "method_name": "Điểm thi THPT",
                "application_count": 200,
                "share_pct": 100.0,
            }
        ],
        "registration_trend": {
            "points": [
                {
                    "period_start": date(2026, 6, 1),
                    "period_end": date(2026, 6, 30),
                    "application_count": 200,
                }
            ]
        },
    }
    fake_agg_total = {
        "application_count": 200,
        "pending_result_count": 40,
        "finalized_count": 160,
        "admitted_count": 120,
        "rejected_count": 40,
        "confirmed_count": 90,
        "last_sync": now,
    }
    monkeypatch.setattr(
        staff_admissions_analytics,
        "aggregate",
        AsyncMock(return_value=(fake_agg_payload, fake_agg_total)),
    )
    mgr = access.ManagerAccess(
        context=access.ManagerContext(
            user_id=22,
            roles=["ADMISSIONS_MANAGER"],
            domains=[],
            departments=[],
            default_domain="admissions",
            note="",
        ),
        scopes=(("admissions", 11),),
    )
    namespaces: list[str | None] = []
    query_for = manager_analytics_repo.business.query_for

    def spy_query_for(domain, entity, departments, namespace, **kwargs):
        namespaces.append(namespace)
        return query_for(domain, entity, departments, namespace, **kwargs)

    monkeypatch.setattr(manager_analytics_repo.business, "query_for", spy_query_for)
    res = await manager_analytics_repo.read_domain_dashboard(
        db, mgr, ManagerDashboardFilters(domain="admissions", year_label="2026")
    )
    # Lọc theo "7" như lúc xuất bản; dùng source_code thì không khớp bản ghi nào.
    assert namespaces and set(namespaces) == {"7"}
    by_key = {m.metric_key: m for m in res.metrics}
    assert by_key["unique_applicants"].value == 180
    assert by_key["total_applications"].value == 200
    assert by_key["decided_count"].value == 160
    assert by_key["admitted_count"].value == 120
    assert by_key["confirmed_count"].value == 90
    # acceptance_rate = 120 / 160 * 100 = 75.0 (denominator = decided_count, NOT total_applications!)
    assert by_key["acceptance_rate"].value == 75.0
    # confirmation_rate = 90 / 120 * 100 = 75.0 (denominator = admitted_count)
    assert by_key["confirmation_rate"].value == 75.0
    assert [c.chart_id for c in res.charts] == [
        "breakdown_by_major",
        "breakdown_by_method",
        "registration_trend",
    ]
    # Năm cũ trước; đường cộng dồn tính từ hồ sơ đầu tiên của mỗi năm.
    assert res.selected_year == "2026"
    assert [(y.year_label, y.applications, y.confirmed) for y in res.admission_years] == [
        ("2025", 170, 80),
        ("2026", 200, 90),
    ]
    assert [(p.day, p.cumulative) for p in res.admission_season[1].points] == [(0, 150), (3, 200)]


@pytest.mark.asyncio
async def test_admissions_dashboard_unpublished_when_no_active_source():
    db = AsyncMock()
    db.execute.side_effect = [_mappings_result([])]
    mgr = access.ManagerAccess(
        context=access.ManagerContext(
            user_id=22,
            roles=["ADMISSIONS_MANAGER"],
            domains=[],
            departments=[],
            default_domain="admissions",
            note="",
        ),
        scopes=(("admissions", 11),),
    )
    res = await manager_analytics_repo.read_domain_dashboard(
        db, mgr, ManagerDashboardFilters(domain="admissions")
    )
    assert all(m.availability_status == "UNPUBLISHED" for m in res.metrics)
    assert all(m.value is None for m in res.metrics)


# 5. HR Manager Analytics: Employee + Lecturer NOT summed; assignments & qualifications separate
@pytest.mark.asyncio
async def test_hr_dashboard_does_not_sum_employees_and_lecturers():
    now = datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
    db = AsyncMock()
    db.execute.side_effect = [
        # employees
        _mappings_result([{"unique_employees": 140, "active_employees": 130, "last_sync": now}]),
        # lecturers (subset of employees!)
        _mappings_result([{"total_lecturers": 85, "last_sync": now}]),
        # assignments & departments
        _mappings_result([{"active_assignments": 165, "total_departments": 8, "last_sync": now}]),
        # qualifications
        _scalar_result(210),
        # employees_by_department & assignments_by_department
        _mappings_result(
            [{"key": "KCNTT", "label": "Khoa CNTT", "employees": 40, "assignments": 48}]
        ),
        # lecturers_by_academic_title
        _mappings_result([{"key": "PGS", "value": 10}, {"key": None, "value": 75}]),
        # lecturers_by_academic_degree
        _mappings_result([{"key": "Tiến sĩ", "value": 35}, {"key": "Thạc sĩ", "value": 50}]),
        # lecturers_by_faculty
        _mappings_result([{"key": "KCNTT", "label": "Khoa CNTT", "value": 32}]),
        # filter options
        _mappings_result([]),
    ]
    mgr = access.ManagerAccess(
        context=access.ManagerContext(
            user_id=23,
            roles=["HR_MANAGER"],
            domains=[],
            departments=[],
            default_domain="hr",
            note="",
        ),
        scopes=(("hr", 7),),
    )
    res = await manager_analytics_repo.read_domain_dashboard(
        db, mgr, ManagerDashboardFilters(domain="hr")
    )
    by_key = {m.metric_key: m for m in res.metrics}
    assert by_key["unique_employees"].value == 140  # NOT 140 + 85
    assert by_key["total_lecturers"].value == 85
    assert by_key["active_assignments"].value == 165
    assert by_key["total_qualifications"].value == 210
    assert [c.chart_id for c in res.charts] == [
        "employees_by_department",
        "assignments_by_department",
        "lecturers_by_academic_title",
        "lecturers_by_academic_degree",
        "lecturers_by_faculty",
    ]


# 6. Data Quality Supervision: VERIFIED issues != GOLD_UPDATED
def test_quality_supervision_distinguishes_verified_from_gold_updated(env, monkeypatch):
    client, _, _, _, _ = env
    mock_resp = DatasetQualitySupervisionResponse(
        items=[
            DatasetQualitySummaryItem(
                dataset_id=101,
                dataset_code="academic_enrollments",
                dataset_name="Đăng ký học phần",
                domain="academic",
                evaluated_records=500,
                valid_records=495,
                invalid_records=5,
                quarantined_records=5,
                open_issues=0,
                verified_issues=2,
                last_evaluation_time=datetime(2026, 12, 9, 5, 0, tzinfo=UTC),
                publication_status="PUBLISHED_WITH_QUARANTINE",
                gold_sync_status="QUEUED",
                gold_updated=False,
            )
        ],
        total=1,
    )
    monkeypatch.setattr(
        manager_analytics_repo,
        "dataset_quality_supervision",
        AsyncMock(return_value=mock_resp),
    )
    resp = client.get("/api/v1/manager/quality/datasets")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["verified_issues"] == 2
    assert item["gold_updated"] is False
    assert item["gold_sync_status"] == "QUEUED"


# 7. Ingestion Monitoring: read-only, no storage credentials
def test_ingestion_monitoring_returns_safe_fields_without_credentials(env, monkeypatch):
    client, _, _, _, _ = env
    mock_page = ManagerIngestionPage(
        items=[
            ManagerIngestionItem(
                job_id=99,
                file_name="enrollments_2026.xlsx",
                dataset_id=101,
                dataset_name="Đăng ký học phần",
                domain="academic",
                uploaded_by="academic_staff_1",
                uploaded_at=datetime(2026, 12, 9, 4, 0, tzinfo=UTC),
                processing_status="COMPLETED",
                quality_summary=IngestionQualitySummary(
                    valid_rows=200, merged_rows=0, rows_to_fix=0
                ),
                synchronization_status=IngestionSyncSummary(
                    gold_status="SUCCEEDED", business_sync_status="SYNCED", synced_records=200
                ),
            )
        ],
        total=1,
        limit=25,
        offset=0,
    )
    monkeypatch.setattr(
        manager_analytics_repo, "list_ingestion_jobs", AsyncMock(return_value=mock_page)
    )
    resp = client.get("/api/v1/manager/ingestion")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["file_name"] == "enrollments_2026.xlsx"
    # Ensure no storage credentials or raw URIs are exposed
    for forbidden in ("storage_uri", "bucket", "access_key", "secret_key", "presigned_url"):
        assert forbidden not in item


# 8. Academic Teaching Organization endpoints & RBAC
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/manager/academic/teaching/courses",
        "/api/v1/manager/academic/teaching/lecturers",
        "/api/v1/manager/academic/teaching/sections",
    ],
)
def test_teaching_endpoints_reject_non_academic_manager(env, path):
    client, user, roles, departments, db = env
    user["roles"] = ["HR_MANAGER"]
    roles.return_value = {"HR_MANAGER"}
    departments.return_value = [
        {"department_id": 7, "department_code": "PNS", "department_name": "Phòng Nhân sự"}
    ]
    assert client.get(path).status_code == 403
    db.execute.assert_not_called()


def test_teaching_courses_lecturers_sections_contracts(env, monkeypatch):
    client, _, _, _, _ = env
    monkeypatch.setattr(
        manager_teaching_repo,
        "list_teaching_courses",
        AsyncMock(
            return_value=TeachingCoursesResponse(
                items=[
                    TeachingCourseItem(
                        course_code="CS101",
                        course_name="Nhập môn lập trình",
                        section_count=4,
                        enrollment_count=120,
                        unique_students=118,
                    )
                ],
                total=1,
                limit=25,
                offset=0,
            )
        ),
    )
    monkeypatch.setattr(
        manager_teaching_repo,
        "list_teaching_lecturers",
        AsyncMock(
            return_value=TeachingLecturersResponse(
                assigned_lecturers_count=1,
                items=[
                    TeachingLecturerItem(
                        lecturer_id=50,
                        employee_code="GV001",
                        lecturer_name="Nguyễn Văn A",
                        classes_count=3,
                        assigned_enrollments_count=90,
                    )
                ],
                total=1,
                limit=25,
                offset=0,
            )
        ),
    )
    monkeypatch.setattr(
        manager_teaching_repo,
        "list_teaching_sections",
        AsyncMock(
            return_value=TeachingSectionsResponse(
                items=[
                    TeachingSectionItem(
                        class_id=10,
                        class_code="CS101-01",
                        course_code="CS101",
                        course_name="Nhập môn lập trình",
                        faculty_code="CNTT",
                        faculty_name="Công nghệ thông tin",
                        lecturer_name=None,
                        enrolled_count=28,
                        max_capacity=40,
                        semester_label="2025-2026-1",
                        academic_year="2025-2026",
                        class_status="IN_PROGRESS",
                    )
                ],
                total=1,
                limit=25,
                offset=0,
            )
        ),
    )

    c_resp = client.get("/api/v1/manager/academic/teaching/courses?semester_code=2025-2026-1")
    assert c_resp.status_code == 200
    assert c_resp.json()["items"][0]["course_code"] == "CS101"

    l_resp = client.get("/api/v1/manager/academic/teaching/lecturers")
    assert l_resp.status_code == 200
    assert l_resp.json()["assigned_lecturers_count"] == 1

    s_resp = client.get(
        "/api/v1/manager/academic/teaching/sections?unassigned_only=true&sort_by=enrolled_count&sort_dir=desc"
    )
    assert s_resp.status_code == 200
    sec = s_resp.json()["items"][0]
    assert sec["class_code"] == "CS101-01"
    assert sec["lecturer_name"] is None
    assert sec["enrolled_count"] == 28
