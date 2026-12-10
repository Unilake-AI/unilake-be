"""Schemas for Department Manager specialized statistics APIs (Academic, Admissions, HR)."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.shared.stats_contracts import AvailabilityStatus, StatsEnvelope

# --- Filter Schemas ---


class AcademicStatsFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0)
    academic_year: str | None = Field(default=None, max_length=50)
    semester_code: str | None = Field(default=None, max_length=50)
    faculty_code: str | None = Field(default=None, max_length=50)
    major_code: str | None = Field(default=None, max_length=50)
    year_label: str | None = Field(default=None, max_length=50)


class AdmissionsStatsFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0)
    year_label: str | None = Field(default=None, max_length=50)
    major_code: str | None = Field(default=None, max_length=50)
    method_code: str | None = Field(default=None, max_length=50)
    admission_status: str | None = Field(default=None, max_length=50)
    application_from: date | None = None
    application_through: date | None = None
    granularity: Literal["day", "week", "month"] = "month"

    @model_validator(mode="after")
    def ordered_dates(self) -> AdmissionsStatsFilters:
        if (
            self.application_from
            and self.application_through
            and self.application_from > self.application_through
        ):
            raise ValueError("application_from must be <= application_through")
        return self


class HRStatsFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0)
    department_code: str | None = Field(default=None, max_length=50)
    position_code: str | None = Field(default=None, max_length=50)
    employee_status: str | None = Field(default=None, max_length=50)
    qualification_type: str | None = Field(default=None, max_length=100)
    semester_code: str | None = Field(default=None, max_length=50)


# --- Academic Manager Response Models ---


class CohortRetentionItem(BaseModel):
    year_label: str
    total_students: int
    active_count: int
    graduated_count: int
    suspended_count: int
    dropped_count: int
    other_count: int
    retention_rate_pct: float | None = None
    attrition_rate_pct: float | None = None


class AcademicRiskFacultyItem(BaseModel):
    faculty_code: str
    faculty_name: str
    total_students: int
    cohort_assigned_students: int
    suspended_or_dropped: int
    students_with_failed_grades: int
    incomplete_profiles: int


class AcademicStudentsRetentionResponse(StatsEnvelope):
    cohorts: list[CohortRetentionItem] = Field(default_factory=list)
    by_faculty: list[AcademicRiskFacultyItem] = Field(default_factory=list)


class LecturerWorkloadSummaryItem(BaseModel):
    lecturer_id: int
    employee_code: str | None
    lecturer_name: str
    classes_count: int
    total_credits: int
    assigned_enrollments: int


class AcademicTeachingCapacityResponse(StatsEnvelope):
    top_lecturers: list[LecturerWorkloadSummaryItem] = Field(default_factory=list)


class HighFailCourseItem(BaseModel):
    course_code: str
    course_name: str
    credit_hours: int
    total_enrollments: int
    graded_count: int
    failed_count: int
    fail_rate_pct: float | None = None
    avg_total_score: float | None = None


class AcademicExamsGradesResponse(StatsEnvelope):
    high_fail_courses: list[HighFailCourseItem] = Field(default_factory=list)


class ProgramCurriculumCoverageItem(BaseModel):
    program_code: str
    program_name: str
    degree_level: str
    faculty_name: str | None
    active_curricula: int
    total_curricula: int
    planned_courses_count: int
    planned_credits_sum: int
    offered_courses_count: int


class AcademicCurriculumHealthResponse(StatsEnvelope):
    programs: list[ProgramCurriculumCoverageItem] = Field(default_factory=list)


# --- Admissions Manager Response Models ---


class AdmissionsFunnelStep(BaseModel):
    step_key: str
    label: str
    count: int
    unit: str
    conversion_from_prev_pct: float | None = None


class AdmissionsYearComparisonItem(BaseModel):
    year_label: str
    unique_applicants: int
    total_applications: int
    admitted_count: int
    confirmed_count: int
    enrolled_students_count: int
    acceptance_rate_pct: float | None = None
    confirmation_rate_pct: float | None = None


class AdmissionsFunnelResponse(StatsEnvelope):
    funnel: list[AdmissionsFunnelStep] = Field(default_factory=list)
    by_year: list[AdmissionsYearComparisonItem] = Field(default_factory=list)


class MethodScoreStatsItem(BaseModel):
    method_code: str
    method_name: str
    max_score: float
    total_applications: int
    scored_applications: int
    missing_score_count: int
    min_score: float | None = None
    avg_score: float | None = None
    p50_score: float | None = None
    p75_score: float | None = None
    max_score_observed: float | None = None
    accepted_avg_score: float | None = None
    rejected_avg_score: float | None = None
    availability_status: AvailabilityStatus = "AVAILABLE"


class AdmissionsScoreDistributionResponse(StatsEnvelope):
    methods: list[MethodScoreStatsItem] = Field(default_factory=list)


class PreferenceRankStatItem(BaseModel):
    preference_bucket: str
    applications: int
    admitted_count: int
    confirmed_count: int
    acceptance_rate_pct: float | None = None
    confirmation_rate_pct: float | None = None


class MajorConversionItem(BaseModel):
    major_code: str
    major_name: str
    applications: int
    decided_count: int
    admitted_count: int
    confirmed_count: int
    acceptance_rate_pct: float | None = None
    confirmation_rate_pct: float | None = None


class AdmissionsPreferencesMajorsResponse(StatsEnvelope):
    by_preference: list[PreferenceRankStatItem] = Field(default_factory=list)
    by_major: list[MajorConversionItem] = Field(default_factory=list)


class ProvinceStatItem(BaseModel):
    province: str
    unique_applicants: int
    applications: int
    admitted_count: int
    confirmed_count: int
    confirmation_rate_pct: float | None = None


class HighSchoolStatItem(BaseModel):
    high_school_name: str
    province: str | None
    unique_applicants: int
    admitted_count: int
    confirmed_count: int


class AdmissionsGeographyResponse(StatsEnvelope):
    top_provinces: list[ProvinceStatItem] = Field(default_factory=list)
    top_high_schools: list[HighSchoolStatItem] = Field(default_factory=list)


# --- HR Manager Response Models ---


class DepartmentLecturerQualityItem(BaseModel):
    department_code: str
    department_name: str
    total_lecturers: int
    phd_count: int
    masters_count: int
    bachelor_or_other_count: int
    professor_or_assoc_count: int
    phd_rate_pct: float | None = None


class HRLecturersQualificationsResponse(StatsEnvelope):
    by_department: list[DepartmentLecturerQualityItem] = Field(default_factory=list)


class DepartmentTeachingEngagementItem(BaseModel):
    department_code: str
    department_name: str
    total_lecturers: int
    teaching_lecturers: int
    advisor_lecturers: int
    total_classes_assigned: int
    avg_classes_per_teaching_lecturer: float | None = None


class HRTeachingEngagementResponse(StatsEnvelope):
    by_department: list[DepartmentTeachingEngagementItem] = Field(default_factory=list)


class HRDatasetGovernanceItem(BaseModel):
    dataset_id: int
    dataset_code: str
    dataset_name: str
    evaluated_records: int | None = None
    valid_records: int | None = None
    quarantined_records: int | None = None
    open_issues: int = 0
    verified_issues: int = 0
    publication_status: str
    gold_updated: bool


class HRDataGovernanceResponse(StatsEnvelope):
    datasets: list[HRDatasetGovernanceItem] = Field(default_factory=list)
