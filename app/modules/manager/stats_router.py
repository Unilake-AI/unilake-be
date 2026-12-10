"""Role-specific statistics endpoints for the 3 Department Managers (PDT, PTS, PNS)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.modules.manager.dependencies import DB as DB  # noqa: TC001
from app.modules.manager.dependencies import Manager as Manager  # noqa: TC001
from app.modules.manager.stats_schemas import (
    AcademicCurriculumHealthResponse,
    AcademicExamsGradesResponse,
    AcademicStatsFilters,
    AcademicStudentsRetentionResponse,
    AcademicTeachingCapacityResponse,
    AdmissionsFunnelResponse,
    AdmissionsGeographyResponse,
    AdmissionsPreferencesMajorsResponse,
    AdmissionsScoreDistributionResponse,
    AdmissionsStatsFilters,
    HRDataGovernanceResponse,
    HRLecturersQualificationsResponse,
    HRStatsFilters,
    HRTeachingEngagementResponse,
)
from app.repositories import (
    manager_academic_stats_repo,
    manager_admissions_stats_repo,
    manager_hr_stats_repo,
)
from app.shared.stats_contracts import StatsEnvelope

router = APIRouter()


# --- ACADEMIC_MANAGER (Phòng Đào tạo - PDT) ---


@router.get("/academic/stats/overview", response_model=StatsEnvelope)
async def academic_stats_overview(
    db: DB, manager: Manager, filters: Annotated[AcademicStatsFilters, Query()]
) -> StatsEnvelope:
    return await manager_academic_stats_repo.academic_overview(db, manager, filters)


@router.get(
    "/academic/stats/students-retention", response_model=AcademicStudentsRetentionResponse
)
async def academic_stats_students_retention(
    db: DB, manager: Manager, filters: Annotated[AcademicStatsFilters, Query()]
) -> AcademicStudentsRetentionResponse:
    return await manager_academic_stats_repo.academic_students_retention(db, manager, filters)


@router.get("/academic/stats/teaching-capacity", response_model=AcademicTeachingCapacityResponse)
async def academic_stats_teaching_capacity(
    db: DB, manager: Manager, filters: Annotated[AcademicStatsFilters, Query()]
) -> AcademicTeachingCapacityResponse:
    return await manager_academic_stats_repo.academic_teaching_capacity(db, manager, filters)


@router.get("/academic/stats/exams-grades", response_model=AcademicExamsGradesResponse)
async def academic_stats_exams_grades(
    db: DB, manager: Manager, filters: Annotated[AcademicStatsFilters, Query()]
) -> AcademicExamsGradesResponse:
    return await manager_academic_stats_repo.academic_exams_grades(db, manager, filters)


@router.get("/academic/stats/curriculum-health", response_model=AcademicCurriculumHealthResponse)
async def academic_stats_curriculum_health(
    db: DB, manager: Manager, filters: Annotated[AcademicStatsFilters, Query()]
) -> AcademicCurriculumHealthResponse:
    return await manager_academic_stats_repo.academic_curriculum_health(db, manager, filters)


# --- ADMISSIONS_MANAGER (Phòng Tuyển sinh - PTS) ---


@router.get("/admissions/stats/funnel", response_model=AdmissionsFunnelResponse)
async def admissions_stats_funnel(
    db: DB, manager: Manager, filters: Annotated[AdmissionsStatsFilters, Query()]
) -> AdmissionsFunnelResponse:
    return await manager_admissions_stats_repo.admissions_funnel(db, manager, filters)


@router.get(
    "/admissions/stats/score-distribution", response_model=AdmissionsScoreDistributionResponse
)
async def admissions_stats_score_distribution(
    db: DB, manager: Manager, filters: Annotated[AdmissionsStatsFilters, Query()]
) -> AdmissionsScoreDistributionResponse:
    return await manager_admissions_stats_repo.admissions_score_distribution(db, manager, filters)


@router.get(
    "/admissions/stats/preferences-and-majors",
    response_model=AdmissionsPreferencesMajorsResponse,
)
async def admissions_stats_preferences_and_majors(
    db: DB, manager: Manager, filters: Annotated[AdmissionsStatsFilters, Query()]
) -> AdmissionsPreferencesMajorsResponse:
    return await manager_admissions_stats_repo.admissions_preferences_and_majors(
        db, manager, filters
    )


@router.get("/admissions/stats/geography-demographics", response_model=AdmissionsGeographyResponse)
async def admissions_stats_geography_demographics(
    db: DB, manager: Manager, filters: Annotated[AdmissionsStatsFilters, Query()]
) -> AdmissionsGeographyResponse:
    return await manager_admissions_stats_repo.admissions_geography_demographics(
        db, manager, filters
    )


@router.get("/admissions/stats/timeline-and-quality", response_model=StatsEnvelope)
async def admissions_stats_timeline_and_quality(
    db: DB, manager: Manager, filters: Annotated[AdmissionsStatsFilters, Query()]
) -> StatsEnvelope:
    return await manager_admissions_stats_repo.admissions_timeline_and_quality(
        db, manager, filters
    )


# --- HR_MANAGER (Phòng Nhân sự - PNS) ---


@router.get("/hr/stats/workforce-overview", response_model=StatsEnvelope)
async def hr_stats_workforce_overview(
    db: DB, manager: Manager, filters: Annotated[HRStatsFilters, Query()]
) -> StatsEnvelope:
    return await manager_hr_stats_repo.hr_workforce_overview(db, manager, filters)


@router.get("/hr/stats/organization-and-assignments", response_model=StatsEnvelope)
async def hr_stats_organization_and_assignments(
    db: DB, manager: Manager, filters: Annotated[HRStatsFilters, Query()]
) -> StatsEnvelope:
    return await manager_hr_stats_repo.hr_organization_and_assignments(db, manager, filters)


@router.get(
    "/hr/stats/lecturers-and-qualifications", response_model=HRLecturersQualificationsResponse
)
async def hr_stats_lecturers_and_qualifications(
    db: DB, manager: Manager, filters: Annotated[HRStatsFilters, Query()]
) -> HRLecturersQualificationsResponse:
    return await manager_hr_stats_repo.hr_lecturers_and_qualifications(db, manager, filters)


@router.get("/hr/stats/teaching-engagement", response_model=HRTeachingEngagementResponse)
async def hr_stats_teaching_engagement(
    db: DB, manager: Manager, filters: Annotated[HRStatsFilters, Query()]
) -> HRTeachingEngagementResponse:
    return await manager_hr_stats_repo.hr_teaching_engagement(db, manager, filters)


@router.get("/hr/stats/data-governance", response_model=HRDataGovernanceResponse)
async def hr_stats_data_governance(
    db: DB, manager: Manager, filters: Annotated[HRStatsFilters, Query()]
) -> HRDataGovernanceResponse:
    return await manager_hr_stats_repo.hr_data_governance(db, manager, filters)
