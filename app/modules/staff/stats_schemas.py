"""Schemas for Department Staff operational statistics APIs (Academic, Admissions, HR)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.shared.stats_contracts import StatsEnvelope

# --- Filter Schemas ---


class StaffAcademicStatsFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0)
    academic_year: str | None = Field(default=None, max_length=50)
    semester_code: str | None = Field(default=None, max_length=50)
    faculty_code: str | None = Field(default=None, max_length=50)
    major_code: str | None = Field(default=None, max_length=50)
    year_label: str | None = Field(default=None, max_length=50)
    granularity: Literal["day", "week", "month"] = "week"


class StaffAdmissionsStatsFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0)
    year_label: str | None = Field(default=None, max_length=50)
    major_code: str | None = Field(default=None, max_length=50)
    method_code: str | None = Field(default=None, max_length=50)
    admission_status: str | None = Field(default=None, max_length=50)
    application_from: date | None = None
    application_through: date | None = None
    granularity: Literal["day", "week", "month"] = "day"

    @model_validator(mode="after")
    def ordered_dates(self) -> StaffAdmissionsStatsFilters:
        if (
            self.application_from
            and self.application_through
            and self.application_from > self.application_through
        ):
            raise ValueError("application_from must be <= application_through")
        return self


class StaffHRStatsFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0)
    department_code: str | None = Field(default=None, max_length=50)
    position_code: str | None = Field(default=None, max_length=50)
    employee_status: str | None = Field(default=None, max_length=50)
    expiring_within_days: int = Field(default=60, ge=7, le=180)


class StaffPipelineStatsFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0)
    days: int = Field(default=30, ge=1, le=365)


# --- Shared Pipeline Workload Models ---


class QuarantineErrorCodeItem(BaseModel):
    error_code: str
    affected_records: int


class StaffPipelineWorkloadResponse(StatsEnvelope):
    top_error_codes: list[QuarantineErrorCodeItem] = Field(default_factory=list)


# --- Academic Staff Operational Models ---


class UngradedClassActionItem(BaseModel):
    class_id: int
    class_code: str
    course_code: str
    course_name: str
    semester_code: str
    class_status: str
    lecturer_names: str | None = None
    enrolled_count: int
    graded_count: int
    ungraded_count: int


class StaffAcademicGradeProgressResponse(StatsEnvelope):
    classes_needing_grades: list[UngradedClassActionItem] = Field(default_factory=list)


class OperationalClassAlertItem(BaseModel):
    class_id: int
    class_code: str
    course_code: str
    course_name: str
    semester_code: str
    class_status: str
    enrolled_count: int
    max_capacity: int | None = None
    room: str | None = None
    has_lecturer: bool
    alert_reasons: list[str] = Field(default_factory=list)


class StaffAcademicClassOperationsResponse(StatsEnvelope):
    classes_needing_attention: list[OperationalClassAlertItem] = Field(default_factory=list)


class CohortAdvisorAlertItem(BaseModel):
    cohort_class_id: int
    cohort_code: str
    cohort_name: str
    program_code: str
    year_label: str
    student_count: int
    has_advisor: bool


class StaffAcademicStudentReadinessResponse(StatsEnvelope):
    cohorts_without_advisor: list[CohortAdvisorAlertItem] = Field(default_factory=list)


# --- Admissions Staff Operational Models ---


class AdmissionsPendingUnitItem(BaseModel):
    major_code: str
    major_name: str
    method_code: str | None
    method_name: str
    pending_review_count: int
    pending_confirmation_count: int
    missing_score_count: int


class StaffAdmissionsBacklogResponse(StatsEnvelope):
    backlog_items: list[AdmissionsPendingUnitItem] = Field(default_factory=list)


class RecentCorrectionItem(BaseModel):
    correction_id: str
    dataset_id: int
    operation: str
    status: str
    created_at: datetime | None = None


class StaffAdmissionsCorrectionsResponse(StatsEnvelope):
    recent_corrections: list[RecentCorrectionItem] = Field(default_factory=list)


# --- HR Staff Operational Models ---


class ExpiringAssignmentItem(BaseModel):
    assignment_id: int
    employee_code: str
    full_name: str
    department_name: str
    position_name: str
    start_date: date
    end_date: date | None = None
    days_remaining: int | None = None
    issue_type: str


class StaffHRAssignmentMonitoringResponse(StatsEnvelope):
    action_items: list[ExpiringAssignmentItem] = Field(default_factory=list)
