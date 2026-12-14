"""Schemas for Department Manager Analytics, Quality Supervision, and Ingestion Monitoring."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Pydantic đọc các kiểu này lúc chạy nên phải import thật, không đưa vào TYPE_CHECKING.
from app.modules.manager.metric_registry import AvailabilityStatus, DomainName  # noqa: TC001
from app.modules.staff.contracts import schemas as staff_schemas  # noqa: TC001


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
    # Chỉ có ở mảng Đào tạo: số sinh viên (khoa, ngành, khóa) hoặc số lớp (học kỳ) khi chọn
    # lựa chọn này, để giao diện ẩn lựa chọn chọn vào sẽ không có dữ liệu.
    count: int | None = None
    # Khoa: số lớp học phần xác định được thuộc khoa (qua khung chương trình). 0 nghĩa là lọc
    # trang Tổ chức giảng dạy theo khoa này sẽ không ra lớp nào.
    class_count: int | None = None
    # Ngành: mã khoa chứa ngành, để chọn Khoa xong chỉ còn ngành của khoa đó.
    parent: str | None = None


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


class AdmissionInsightsFilters(ManagerDashboardFilters):
    """Bộ lọc trang phân tích tuyển sinh: thêm năm để so sánh với năm đang xem."""

    # Bỏ trống thì so với năm liền trước năm đang xem.
    compare_year: str | None = Field(default=None, max_length=50)


class AdmissionReportFilters(AdmissionInsightsFilters):
    """Báo cáo tổng hợp tuyển sinh: `json` để xem trước, `pdf` để tải về."""

    format: Literal["json", "pdf"] = "json"


class AdmissionListFilters(AdmissionInsightsFilters):
    """Danh sách tuyển sinh: `preview` để xem trước một trang, `xlsx` để tải toàn bộ."""

    format: Literal["preview", "xlsx"] = "preview"
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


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


class AdmissionYearSummary(BaseModel):
    """Số hồ sơ của một năm tuyển sinh, để so sánh giữa các năm."""

    year_label: str
    first_application: date | None = None
    applications: int
    decided: int
    admitted: int
    confirmed: int
    declined: int = 0  # trúng tuyển nhưng từ chối nhập học


class AdmissionSeasonPoint(BaseModel):
    day: int  # số ngày kể từ hồ sơ đầu tiên của năm đó
    applied_on: date
    cumulative: int


class AdmissionSeasonSeries(BaseModel):
    year_label: str
    points: list[AdmissionSeasonPoint]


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
    # Tuyển sinh: năm đang xem (mặc định năm mới nhất) và số liệu các năm để so sánh.
    selected_year: str | None = None
    admission_years: list[AdmissionYearSummary] | None = None
    admission_season: list[AdmissionSeasonSeries] | None = None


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
    stale_after_days: int = 30  # mốc thử nghiệm "lâu chưa cập nhật" cho bộ dữ liệu này
    days_since_evaluation: int | None = None
    is_stale: bool = False  # chưa từng kiểm tra, hoặc lần kiểm tra cuối đã quá mốc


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
    processing_status: staff_schemas.StaffFileStatus | None = None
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
    processing_status: staff_schemas.StaffFileStatus
    quality_summary: IngestionQualitySummary
    synchronization_status: IngestionSyncSummary
    # Mã lỗi của pipeline khi lần nhập thất bại (ví dụ IMPORT_FACULTY_REIMPORT_REQUIRED).
    processing_error: str | None = None
    # Lời giải thích cho trưởng phòng, dựng từ mã lỗi.
    error_text: str | None = None
    # Lần nhập lỗi đã được khắc phục: thời điểm có lần nhập thành công sau đó cho cùng bộ dữ liệu.
    resolved_at: datetime | None = None


class IngestionFailureItem(BaseModel):
    """Một lần nhập lỗi mà sau đó CHƯA có lần nhập thành công cho cùng bộ dữ liệu."""

    job_id: int
    file_name: str
    dataset_id: int
    dataset_name: str
    uploaded_by: str | None
    uploaded_at: datetime | None
    error_code: str | None
    error_text: str  # lý do bằng lời
    action: str  # việc cần làm tiếp
    # Hệ thống vẫn đang dùng dữ liệu của lần nhập thành công này (None: chưa từng có).
    fallback_at: datetime | None


class IngestionDatasetStatus(BaseModel):
    """Tình trạng nhập của một bộ dữ liệu: lần thành công gần nhất và lần thử gần nhất."""

    dataset_id: int
    dataset_name: str
    last_success_at: datetime | None
    last_success_file: str | None
    last_success_by: str | None
    last_success_rows: int | None  # số bản ghi đã cập nhật vào hệ thống
    latest_attempt_at: datetime | None
    latest_status: str | None  # trạng thái của lần thử gần nhất (COMPLETED, FAILED…)
    has_open_failure: bool  # lần thử gần nhất lỗi và chưa có lần thành công sau đó
    stale_after_days: int
    days_since_success: int | None
    is_stale: bool  # chưa từng nhập thành công, hoặc đã quá mốc


class IngestionSummaryResponse(BaseModel):
    window_days: int  # số ngày gần nhất dùng cho các con số "lượt nhập"
    uploads_recent: int
    succeeded_recent: int
    failed_recent: int
    uploaders_recent: int
    open_failures: list[IngestionFailureItem]
    datasets: list[IngestionDatasetStatus]
    conclusion: list[str]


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
    # Mức lấp đầy so với sức chứa: low (vắng) / mid / full (vừa đủ) / over (vượt) / no_capacity.
    fill_band: Literal["low", "mid", "full", "over", "no_capacity"] | None = None
    sort_by: Literal[
        "class_code",
        "course_name",
        "enrolled_count",
        "max_capacity",
        "semester_label",
        "fill_rate",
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
    fill_rate: float | None = None  # % sĩ số / sức chứa; None khi lớp chưa khai báo sức chứa


class TeachingFillSummary(BaseModel):
    """Mức lấp đầy của mọi lớp trong phạm vi lọc (không phụ thuộc trang, sắp xếp, lọc mức lấp đầy)."""

    low_threshold: float
    full_threshold: float
    class_count: int
    no_capacity_count: int
    enrolled_total: int
    capacity_total: int
    avg_fill_rate: float | None  # tổng sĩ số / tổng sức chứa của các lớp có sức chứa
    low_count: int
    mid_count: int
    full_count: int
    over_count: int
    attention: list[TeachingSectionItem]  # vượt sức chứa trước, rồi lớp vắng nhất; tối đa 10
    attention_total: int


class TeachingSectionsResponse(BaseModel):
    items: list[TeachingSectionItem]
    total: int
    limit: int
    offset: int
    fill_summary: TeachingFillSummary | None = None


# --- Kết quả học tập theo học phần (từ dữ liệu đã công bố) --------------------------------


class CourseResultsFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    academic_year: str | None = Field(default=None, max_length=30)
    semester_code: str | None = Field(default=None, max_length=50)


class AcademicPeriod(BaseModel):
    academic_year: str
    semester_code: str
    label: str


class CourseResultsSummary(BaseModel):
    course_count: int
    total_enrollments: int
    graded_count: int
    failed_count: int
    pending_count: int
    failure_rate: float | None
    grade_completion_rate: float | None
    courses_above_alert: int
    courses_below_completion_target: int


class CourseResultItem(BaseModel):
    course_code: str
    course_name: str | None = None
    faculty_code: str | None = None  # None: học phần chưa gắn khoa trong chương trình đào tạo
    faculty_name: str | None = None
    class_count: int = 0
    total_enrollments: int
    graded_count: int
    passed_count: int
    failed_count: int
    pending_count: int
    failure_rate: float | None
    grade_completion_rate: float | None
    avg_midterm_score: float | None = None
    avg_final_score: float | None = None
    scored_count: int = 0  # lượt có điểm tổng kết hợp lệ (0-10)
    avg_total_score: float | None = None


class ClassResultItem(BaseModel):
    course_code: str
    class_code: str
    lecturer_code: str | None = None
    lecturer_name: str | None = None
    graded_count: int
    failed_count: int
    pending_count: int
    failure_rate: float | None
    grade_completion_rate: float | None
    avg_midterm_score: float | None = None
    avg_final_score: float | None = None


class FacultyResultItem(BaseModel):
    faculty_code: str
    faculty_name: str
    course_count: int
    total_enrollments: int
    graded_count: int
    failed_count: int
    failure_rate: float | None
    courses_above_alert: int


class ScoreBandItem(BaseModel):
    """Một mức điểm theo thang chữ (điểm tổng kết hệ 10)."""

    key: Literal["A", "B", "C", "D", "F"]
    label: str  # ví dụ "8,5-10 (A)"
    min_score: float
    count: int


class CourseResultsResponse(BaseModel):
    """Số liệu cho trang tổng quan Phòng Đào tạo; cùng nguồn với trợ lý AI."""

    periods: list[AcademicPeriod]
    period: AcademicPeriod | None
    previous_period: AcademicPeriod | None
    alert_failure_rate: float
    completion_target: float
    published_at: datetime | None
    summary: CourseResultsSummary | None
    previous_summary: CourseResultsSummary | None
    courses: list[CourseResultItem]
    classes: list[ClassResultItem]
    faculties: list[FacultyResultItem] = Field(default_factory=list)
    unmapped_course_count: int = 0
    # "course": khoa quản lý học phần (qua khung chương trình); "student": khoa của sinh viên, dùng khi
    # chưa học phần nào gắn được khoa. Với "student" không lọc được học phần theo khoa.
    faculty_basis: Literal["course", "student"] = "course"
    score_bands: list[ScoreBandItem] = Field(default_factory=list)  # rỗng: chưa đọc được điểm
    scored_count: int = 0
    avg_total_score: float | None = None


# --- Độ đầy đủ & liên kết dữ liệu ------------------------------------------------------------


class DataCheckItem(BaseModel):
    check_id: str
    category: Literal["completeness", "consistency"]  # Đủ / Khớp
    title: str  # câu hỏi nghiệp vụ, ví dụ "Học phần đã gắn chương trình đào tạo chưa?"
    problem_label: str  # mô tả số bị ảnh hưởng, ví dụ "học phần chưa gắn chương trình đào tạo"
    unit: str
    affected: int | None  # None: chưa kiểm tra được
    total: int | None
    samples: list[str] = Field(default_factory=list)  # tối đa 5 mã để biết bắt đầu sửa từ đâu
    impact: list[str] = Field(default_factory=list)  # số liệu/trang có thể sai khi còn vấn đề
    fix_hint: str
    fix_dataset: str | None = None  # bộ dữ liệu cần nạp lại để sửa


class DataChecksResponse(BaseModel):
    domain: DomainName
    supported: bool  # hiện chỉ có bộ kiểm tra cho mảng Đào tạo
    checked_at: datetime
    items: list[DataCheckItem]


class SemesterReportFilters(CourseResultsFilters):
    faculty_code: str | None = Field(default=None, max_length=50)
    format: Literal["json", "pdf"] = "json"


# --- Chương trình đào tạo ---------------------------------------------------------------------


class CurriculumProgramItem(BaseModel):
    program_code: str
    program_name: str
    major_name: str | None = None
    faculty_name: str | None = None
    degree_level: str | None = None
    duration_years: float | None = None
    status: str
    curriculum_count: int  # số khung chương trình (phiên bản)
    current_curriculum: str | None = None  # phiên bản đang áp dụng mới nhất, ví dụ "2026"
    course_count: int  # học phần trong khung đang áp dụng
    required_course_count: int
    total_credits: int
    student_count: int
    active_student_count: int


class CurriculumSummary(BaseModel):
    program_count: int
    active_program_count: int
    programs_with_students: int
    curriculum_count: int
    curricula_without_courses: int
    course_count: int  # tổng số học phần trong danh mục
    courses_without_curriculum: int
    student_count: int


class CurriculumResponse(BaseModel):
    summary: CurriculumSummary
    programs: list[CurriculumProgramItem]


# --- Tuyển sinh: số liệu chi tiết cho 3 trang Phân tích / Kết quả / Nhập học -------------


class AdmissionInsightTotals(BaseModel):
    applications: int = 0
    applicants: int = 0
    first_choice: int = 0
    decided: int = 0
    admitted: int = 0
    rejected: int = 0
    pending: int = 0
    confirmed: int = 0
    declined: int = 0  # trúng tuyển nhưng từ chối hoặc rút
    awaiting: int = 0  # trúng tuyển, chưa trả lời


class AdmissionMajorInsight(AdmissionInsightTotals):
    major_code: str
    major_name: str
    previous_applications: int | None = None  # cùng kỳ năm trước
    min_admitted_score: float | None = None
    previous_min_admitted_score: float | None = None
    previous_confirmation_rate: float | None = None


class AdmissionMethodInsight(BaseModel):
    method_code: str
    method_name: str
    applications: int
    decided: int
    admitted: int


class AdmissionMethodShare(BaseModel):
    major_code: str
    method_code: str
    applications: int


class AdmissionProvinceCount(BaseModel):
    province: str
    applicants: int


class AdmissionScoreBin(BaseModel):
    score_from: float  # khoảng [score_from, score_to)
    score_to: float
    admitted: int = 0
    rejected: int = 0
    confirmed: int = 0
    declined: int = 0


class AdmissionMethodScores(BaseModel):
    """Phổ điểm của một phương thức xét tuyển: mỗi phương thức có thang điểm riêng
    (THPT/học bạ thang 30, ĐGNL thang 1200, ĐGTD thang 100) nên không gộp chung một trục."""

    method_code: str
    method_name: str
    max_score: float | None = None  # thang điểm khai báo của phương thức
    bin_width: float  # độ rộng mỗi khoảng điểm
    decided: int = 0
    admitted: int = 0
    min_admitted_score: float | None = None
    score_missing: int = 0  # hồ sơ đã có kết quả nhưng chưa có điểm
    bins: list[AdmissionScoreBin] = Field(default_factory=list)


class AdmissionCaseItem(BaseModel):
    admission_id: int
    full_name: str | None
    major_name: str | None
    method_name: str | None
    application_date: date | None
    admission_score: float | None
    days_waiting: int | None


class AdmissionMajorYear(BaseModel):
    """Trúng tuyển và trả lời nhập học của một ngành trong một năm."""

    year_label: str
    major_code: str
    major_name: str
    admitted: int = 0
    confirmed: int = 0
    declined: int = 0


class AdmissionInsights(BaseModel):
    selected_year: str | None
    previous_year: str | None
    years: list[str]
    data_freshness: datetime | None = None
    totals: AdmissionInsightTotals
    previous_totals: AdmissionInsightTotals | None = None
    # So số hồ sơ với cùng kỳ năm trước: tới cùng ngày/tháng với hồ sơ mới nhất năm đang xem.
    compare_until: date | None = None
    previous_same_period: int | None = None
    majors: list[AdmissionMajorInsight]
    methods: list[AdmissionMethodInsight]
    method_by_major: list[AdmissionMethodShare]
    provinces: list[AdmissionProvinceCount]
    province_missing: int = 0
    # Phổ điểm theo từng phương thức, phương thức nhiều hồ sơ có kết quả đứng trước.
    score_methods: list[AdmissionMethodScores] = Field(default_factory=list)
    score_missing: int = 0
    confirmation_season: list[AdmissionSeasonSeries]
    pending_cases: list[AdmissionCaseItem]
    awaiting_cases: list[AdmissionCaseItem]
    # Mọi năm, để người xem tự chọn các năm cần so sánh.
    major_years: list[AdmissionMajorYear] = Field(default_factory=list)
