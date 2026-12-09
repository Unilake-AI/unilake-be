"""Schemas for Department Manager Analytics, Quality Supervision, and Ingestion Monitoring."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.manager.metric_registry import AvailabilityStatus, DomainName
from app.modules.staff.schemas import StaffFileStatus


class MetricDefinitionRead(BaseModel):
    metric_key: str
    domain: DomainName
    business_label: str
    business_definition: str
    counting_unit: str
    unit_label: str
    data_source: str
    aggregation_formula: str
    supported_filters: list[str]
    required_permissions: list[str]
    availability_status: AvailabilityStatus
    note: str | None = None


class ManagerMetricValue(BaseModel):
    metric_key: str
    business_label: str
    business_definition: str
    counting_unit: str
    unit_label: str
    data_source: str
    aggregation_formula: str
    supported_filters: list[str]
    required_permissions: list[str]
    value: int | float | None
    availability_status: AvailabilityStatus
    data_freshness: datetime | None = None
    note: str | None = None


class BreakdownItem(BaseModel):
    key: str | None
    label: str
    value: int
    extra: dict[str, int | float | str | None] = Field(default_factory=dict)


class ManagerChart(BaseModel):
    chart_id: str
    label: str
    counting_unit: str
    unit_label: str
    data_source: str
    items: list[BreakdownItem]


class FilterOption(BaseModel):
    value: str
    label: str | None


class FilterGroup(BaseModel):
    key: str
    label: str
    options: list[FilterOption]


class ManagerDashboardFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: DomainName | None = None
    dataset_id: int | None = Field(default=None, gt=0)
    granularity: Literal["day", "week", "month"] = "month"
    # HR filters
    department_code: str | None = Field(default=None, max_length=50)
    position_code: str | None = Field(default=None, max_length=50)
    employee_status: str | None = Field(default=None, max_length=50)
    qualification_type: str | None = Field(default=None, max_length=100)
    # Academic filters
    academic_year: str | None = Field(default=None, max_length=50)
    semester_code: str | None = Field(default=None, max_length=50)
    faculty_code: str | None = Field(default=None, max_length=50)
    major_code: str | None = Field(default=None, max_length=50)
    year_label: str | None = Field(default=None, max_length=50)
    # Admissions filters
    method_code: str | None = Field(default=None, max_length=50)
    admission_status: str | None = Field(default=None, max_length=50)
    application_from: date | None = None
    application_through: date | None = None


class StudentEnrollmentTrendItem(BaseModel):
    semester_code: str
    semester_name: str
    academic_year: str
    student_count: int
    period_order: int
    start_date: date | None = None


class StudentEnrollmentTrendSection(BaseModel):
    availability_status: AvailabilityStatus
    items: list[StudentEnrollmentTrendItem] = Field(default_factory=list)
    note: str | None = None


class LecturerAssignmentSummary(BaseModel):
    sections_requiring_lecturer: int
    assigned_sections: int
    unassigned_sections: int
    assignment_rate: float | None = None
    availability_status: AvailabilityStatus
    note: str | None = None


class MajorPassRateItem(BaseModel):
    major_code: str
    major_name: str
    total_enrollments: int
    graded_count: int
    passed_count: int
    failed_count: int
    pending_count: int
    pass_rate: float | None = None
    grade_completion_rate: float | None = None
    availability_status: AvailabilityStatus


class MissingFieldGroupItem(BaseModel):
    group_key: str
    group_label: str
    fields: list[str] = Field(default_factory=list)
    affected_students: int


class StudentProfileCompletenessAlert(BaseModel):
    alert_key: str = "incomplete_student_profiles"
    incomplete_student_count: int | None = None
    total_students_evaluated: int = 0
    missing_field_groups: list[MissingFieldGroupItem] = Field(default_factory=list)
    availability_status: AvailabilityStatus
    scope_note: str = (
        "Đánh giá trên hồ sơ nghiệp vụ hiện hành (app.student) theo các trường bắt buộc của "
        "Import Contract academic_student; tách biệt với bản ghi đang bị cách ly."
    )


class FacultyPerformanceItem(BaseModel):
    department_code: str
    department_name: str
    student_count: int
    total_enrollments: int
    graded_count: int
    passed_count: int
    failed_count: int
    pending_count: int
    pass_rate: float | None = None
    grade_completion_rate: float | None = None
    previous_pass_rate: float | None = None
    change_pp: float | None = None
    availability_status: AvailabilityStatus


class ManagerDashboardResponse(BaseModel):
    domain: DomainName
    dataset_id: int | None
    data_freshness: datetime | None
    filters: list[FilterGroup]
    metrics: list[ManagerMetricValue]
    charts: list[ManagerChart]
    note: str | None = None
    student_enrollment_trend: StudentEnrollmentTrendSection | None = None
    lecturer_assignment: LecturerAssignmentSummary | None = None
    pass_rate_by_major: list[MajorPassRateItem] | None = None
    incomplete_student_profiles: StudentProfileCompletenessAlert | None = None
    faculty_performance: list[FacultyPerformanceItem] | None = None


class DatasetQualitySummaryItem(BaseModel):
    dataset_id: int
    dataset_code: str
    dataset_name: str
    domain: DomainName
    evaluated_records: int | None
    valid_records: int | None
    invalid_records: int | None
    quarantined_records: int | None
    open_issues: int
    verified_issues: int
    last_evaluation_time: datetime | None
    publication_status: str
    gold_sync_status: str
    gold_updated: bool


class DatasetQualitySupervisionResponse(BaseModel):
    items: list[DatasetQualitySummaryItem]
    total: int
    note: str = (
        "Tổng hợp chất lượng theo từng bộ dữ liệu. "
        "Không tính tỷ lệ chất lượng gộp toàn phòng ban để tránh đếm trùng mẫu số. "
        "Phân biệt trạng thái VERIFIED của phiếu xử lý với GOLD_UPDATED."
    )


class ManagerIngestionFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: DomainName | None = None
    dataset_id: int | None = Field(default=None, gt=0)
    processing_status: StaffFileStatus | None = None
    search: str | None = Field(default=None, max_length=150)
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class IngestionQualitySummary(BaseModel):
    valid_rows: int | None = None
    merged_rows: int | None = None
    rows_to_fix: int | None = None


class IngestionSyncSummary(BaseModel):
    gold_status: str | None = None
    business_sync_status: str | None = None
    synced_records: int | None = None


class ManagerIngestionItem(BaseModel):
    job_id: int
    file_name: str
    dataset_id: int
    dataset_name: str
    domain: DomainName
    uploaded_by: str | None
    uploaded_at: datetime | None
    processing_status: StaffFileStatus
    quality_summary: IngestionQualitySummary
    synchronization_status: IngestionSyncSummary


class ManagerIngestionPage(BaseModel):
    items: list[ManagerIngestionItem]
    total: int
    limit: int
    offset: int


# --- Academic Teaching Organization (/manager/academic/teaching/*) ---


class TeachingBaseFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0)
    academic_year: str | None = Field(default=None, max_length=50)
    semester_code: str | None = Field(default=None, max_length=50)
    faculty_code: str | None = Field(default=None, max_length=50)
    course_code: str | None = Field(default=None, max_length=50)
    search: str | None = Field(default=None, max_length=150)
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class TeachingCourseItem(BaseModel):
    course_code: str
    course_name: str
    section_count: int
    enrollment_count: int
    unique_students: int


class TeachingCoursesResponse(BaseModel):
    items: list[TeachingCourseItem]
    total: int
    limit: int
    offset: int


class TeachingLecturerItem(BaseModel):
    lecturer_id: int
    employee_code: str | None
    lecturer_name: str
    classes_count: int
    assigned_enrollments_count: int
    faculties: list[str] = Field(default_factory=list)


class TeachingLecturersResponse(BaseModel):
    assigned_lecturers_count: int
    items: list[TeachingLecturerItem]
    total: int
    limit: int
    offset: int


class TeachingSectionsFilters(TeachingBaseFilters):
    class_status: str | None = Field(default=None, max_length=50)
    unassigned_only: bool = False
    sort_by: Literal[
        "class_code", "course_name", "enrolled_count", "max_capacity", "semester_label"
    ] = "class_code"
    sort_dir: Literal["asc", "desc"] = "asc"


class TeachingSectionItem(BaseModel):
    class_id: int
    class_code: str
    course_code: str
    course_name: str
    faculty_code: str | None
    faculty_name: str | None
    lecturer_name: str | None
    enrolled_count: int
    max_capacity: int | None
    semester_label: str
    academic_year: str
    class_status: str


class TeachingSectionsResponse(BaseModel):
    items: list[TeachingSectionItem]
    total: int
    limit: int
    offset: int

