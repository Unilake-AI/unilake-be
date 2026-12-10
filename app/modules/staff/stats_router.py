"""Operational statistics endpoints for the 3 Department Staff roles (PDT, PTS, PNS)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.core.exceptions import AppException
from app.core.roles import DATA_WRITE_ROLES, UPLOAD_STAFF_DOMAINS
from app.dependencies import get_db
from app.modules.staff.stats_schemas import (
    StaffAcademicClassOperationsResponse,
    StaffAcademicGradeProgressResponse,
    StaffAcademicStatsFilters,
    StaffAcademicStudentReadinessResponse,
    StaffAdmissionsBacklogResponse,
    StaffAdmissionsCorrectionsResponse,
    StaffAdmissionsStatsFilters,
    StaffHRAssignmentMonitoringResponse,
    StaffHRStatsFilters,
    StaffPipelineStatsFilters,
    StaffPipelineWorkloadResponse,
)
from app.repositories import (
    staff_academic_stats_repo,
    staff_admissions_stats_repo,
    staff_hr_stats_repo,
    staff_pipeline_stats_repo,
)
from app.repositories.department_access_repo import active_department_choices
from app.repositories.staff_business_repo import DEPARTMENTS
from app.shared.stats_contracts import StatsEnvelope

router = APIRouter(prefix="/stats")

DB = Annotated[AsyncSession, Depends(get_db)]
User = Annotated[dict[str, Any], Depends(get_current_user)]


async def _staff_domain_departments(
    db: AsyncSession, user: dict[str, Any], domain: str
) -> tuple[int, ...] | None:
    roles = set(user.get("roles", []))
    if not DATA_WRITE_ROLES.isdisjoint(roles):
        return None
    allowed = any(
        role in UPLOAD_STAFF_DOMAINS and UPLOAD_STAFF_DOMAINS[role] == domain for role in roles
    )
    if not allowed:
        raise AppException(
            "Bạn không có quyền truy cập thống kê tác nghiệp của phòng ban này",
            code="STAFF_SCOPE_REQUIRED",
            status_code=403,
        )
    assigned = await active_department_choices(db, int(user["sub"]))
    if not any(row["department_code"] == DEPARTMENTS[domain] for row in assigned):
        raise AppException(
            "Tài khoản chưa được phân công phòng ban đang hoạt động phù hợp",
            code="STAFF_DEPARTMENT_REQUIRED",
            status_code=403,
        )
    return tuple(row["department_id"] for row in assigned if row["department_code"] == DEPARTMENTS[domain])


# --- ACADEMIC_STAFF (Nhân viên Đào tạo - PDT) ---


@router.get("/academic/overview", response_model=StatsEnvelope)
async def academic_staff_overview(
    db: DB, user: User, filters: Annotated[StaffAcademicStatsFilters, Query()]
) -> StatsEnvelope:
    departments = await _staff_domain_departments(db, user, "academic")
    return await staff_academic_stats_repo.academic_staff_overview(db, departments, filters)


@router.get("/academic/grade-entry-progress", response_model=StaffAcademicGradeProgressResponse)
async def academic_staff_grade_entry_progress(
    db: DB, user: User, filters: Annotated[StaffAcademicStatsFilters, Query()]
) -> StaffAcademicGradeProgressResponse:
    departments = await _staff_domain_departments(db, user, "academic")
    return await staff_academic_stats_repo.academic_staff_grade_entry_progress(
        db, departments, filters
    )


@router.get("/academic/class-operations", response_model=StaffAcademicClassOperationsResponse)
async def academic_staff_class_operations(
    db: DB, user: User, filters: Annotated[StaffAcademicStatsFilters, Query()]
) -> StaffAcademicClassOperationsResponse:
    departments = await _staff_domain_departments(db, user, "academic")
    return await staff_academic_stats_repo.academic_staff_class_operations(
        db, departments, filters
    )


@router.get(
    "/academic/student-data-readiness", response_model=StaffAcademicStudentReadinessResponse
)
async def academic_staff_student_data_readiness(
    db: DB, user: User, filters: Annotated[StaffAcademicStatsFilters, Query()]
) -> StaffAcademicStudentReadinessResponse:
    departments = await _staff_domain_departments(db, user, "academic")
    return await staff_academic_stats_repo.academic_staff_student_readiness(
        db, departments, filters
    )


@router.get("/academic/pipeline-workload", response_model=StaffPipelineWorkloadResponse)
async def academic_staff_pipeline_workload(
    db: DB, user: User, filters: Annotated[StaffPipelineStatsFilters, Query()]
) -> StaffPipelineWorkloadResponse:
    departments = await _staff_domain_departments(db, user, "academic")
    return await staff_pipeline_stats_repo.pipeline_workload_for_domain(
        db,
        role_scope="ACADEMIC_STAFF",
        domain="academic",
        user_id=int(user["sub"]),
        departments=departments,
        dataset_id=filters.dataset_id,
        days=filters.days,
    )


# --- ADMISSIONS_STAFF (Nhân viên Tuyển sinh - PTS) ---


@router.get("/admissions/overview", response_model=StatsEnvelope)
async def admissions_staff_overview(
    db: DB, user: User, filters: Annotated[StaffAdmissionsStatsFilters, Query()]
) -> StatsEnvelope:
    departments = await _staff_domain_departments(db, user, "admissions")
    return await staff_admissions_stats_repo.admissions_staff_overview(
        db, user, departments, filters
    )


@router.get("/admissions/pending-backlog", response_model=StaffAdmissionsBacklogResponse)
async def admissions_staff_pending_backlog(
    db: DB, user: User, filters: Annotated[StaffAdmissionsStatsFilters, Query()]
) -> StaffAdmissionsBacklogResponse:
    departments = await _staff_domain_departments(db, user, "admissions")
    return await staff_admissions_stats_repo.admissions_staff_pending_backlog(
        db, user, departments, filters
    )


@router.get("/admissions/corrections-and-audit", response_model=StaffAdmissionsCorrectionsResponse)
async def admissions_staff_corrections_and_audit(
    db: DB, user: User, filters: Annotated[StaffAdmissionsStatsFilters, Query()]
) -> StaffAdmissionsCorrectionsResponse:
    departments = await _staff_domain_departments(db, user, "admissions")
    return await staff_admissions_stats_repo.admissions_staff_corrections_and_audit(
        db, user, departments, filters
    )


@router.get("/admissions/applicant-data-quality", response_model=StatsEnvelope)
async def admissions_staff_applicant_data_quality(
    db: DB, user: User, filters: Annotated[StaffAdmissionsStatsFilters, Query()]
) -> StatsEnvelope:
    departments = await _staff_domain_departments(db, user, "admissions")
    return await staff_admissions_stats_repo.admissions_staff_applicant_data_quality(
        db, user, departments, filters
    )


@router.get("/admissions/pipeline-workload", response_model=StaffPipelineWorkloadResponse)
async def admissions_staff_pipeline_workload(
    db: DB, user: User, filters: Annotated[StaffPipelineStatsFilters, Query()]
) -> StaffPipelineWorkloadResponse:
    departments = await _staff_domain_departments(db, user, "admissions")
    return await staff_pipeline_stats_repo.pipeline_workload_for_domain(
        db,
        role_scope="ADMISSIONS_STAFF",
        domain="admissions",
        user_id=int(user["sub"]),
        departments=departments,
        dataset_id=filters.dataset_id,
        days=filters.days,
    )


# --- HR_STAFF (Nhân viên Nhân sự - PNS) ---


@router.get("/hr/overview", response_model=StatsEnvelope)
async def hr_staff_overview(
    db: DB, user: User, filters: Annotated[StaffHRStatsFilters, Query()]
) -> StatsEnvelope:
    departments = await _staff_domain_departments(db, user, "hr")
    return await staff_hr_stats_repo.hr_staff_overview(db, departments, filters)


@router.get("/hr/profile-completeness", response_model=StatsEnvelope)
async def hr_staff_profile_completeness(
    db: DB, user: User, filters: Annotated[StaffHRStatsFilters, Query()]
) -> StatsEnvelope:
    departments = await _staff_domain_departments(db, user, "hr")
    return await staff_hr_stats_repo.hr_staff_profile_completeness(db, departments, filters)


@router.get("/hr/assignment-monitoring", response_model=StaffHRAssignmentMonitoringResponse)
async def hr_staff_assignment_monitoring(
    db: DB, user: User, filters: Annotated[StaffHRStatsFilters, Query()]
) -> StaffHRAssignmentMonitoringResponse:
    departments = await _staff_domain_departments(db, user, "hr")
    return await staff_hr_stats_repo.hr_staff_assignment_monitoring(db, departments, filters)


@router.get("/hr/pipeline-workload", response_model=StaffPipelineWorkloadResponse)
async def hr_staff_pipeline_workload(
    db: DB, user: User, filters: Annotated[StaffPipelineStatsFilters, Query()]
) -> StaffPipelineWorkloadResponse:
    departments = await _staff_domain_departments(db, user, "hr")
    return await staff_pipeline_stats_repo.pipeline_workload_for_domain(
        db,
        role_scope="HR_STAFF",
        domain="hr",
        user_id=int(user["sub"]),
        departments=departments,
        dataset_id=filters.dataset_id,
        days=filters.days,
    )
