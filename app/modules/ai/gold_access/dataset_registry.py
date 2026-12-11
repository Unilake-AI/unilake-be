"""Danh mục Dataset được phép (Allowlist bất biến) cho các Gold view đã xuất bản.

Chỉ các dataset được khai báo trong registry này mới được AI tools truy vấn.
Toàn bộ entity, metric và dimension đều được đối chiếu trực tiếp với
`app/modules/pipeline/services/gold_engine.py`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.core.exceptions import AppException
from app.core.roles import RoleCode

DomainName = Literal["academic", "admissions", "hr"]


@dataclass(frozen=True)
class GoldDatasetSpec:
    dataset_key: str
    domain: DomainName
    view_name: str
    allowed_entities: frozenset[str]
    allowed_metrics: dict[str, frozenset[str]]  # entity -> allowed metric keys
    allowed_dimensions: dict[str, frozenset[str]]  # entity -> allowed group_by keys
    supported_filters: frozenset[str]
    required_permissions: frozenset[RoleCode]
    granularity: str
    aggregation_semantics: str
    cross_scope_aggregation_allowed: bool
    cross_scope_restriction_note: str
    max_staleness_hours: int
    contains_pii: bool = False


GOLD_DATASET_REGISTRY: dict[str, GoldDatasetSpec] = {
    "gold.academic_summary": GoldDatasetSpec(
        dataset_key="gold.academic_summary",
        domain="academic",
        view_name="gold.academic_summary",
        allowed_entities=frozenset(
            {
                "student",
                "class",
                "enrollment",
                "semester",
                "course",
                "import_academic_curriculum_v1",
                "import_academic_faculty_v2",
                "import_academic_major_v2",
                "import_academic_cohort_class_v1",
                "import_academic_program_v1",
            }
        ),
        allowed_metrics={
            "student": frozenset(
                {
                    "record_count",
                    "record_count_by_gender",
                    "record_count_by_student_status",
                    "record_count_by_program_id",
                    "record_count_by_admission_year_id",
                }
            ),
            "class": frozenset(
                {
                    "record_count",
                    "record_count_by_course_id",
                    "record_count_by_semester_id",
                    "record_count_by_class_status",
                }
            ),
            "enrollment": frozenset(
                {
                    "record_count",
                    "record_count_by_class_id",
                    "record_count_by_enrollment_status",
                }
            ),
            "semester": frozenset(
                {
                    "record_count",
                    "record_count_by_academic_year",
                    "record_count_by_status",
                }
            ),
            "course": frozenset({"record_count", "record_count_by_status"}),
            "import_academic_faculty_v2": frozenset({"record_count", "record_count_by_status"}),
            "import_academic_major_v2": frozenset(
                {"record_count", "record_count_by_faculty_code", "record_count_by_status"}
            ),
            "import_academic_program_v1": frozenset(
                {
                    "record_count",
                    "record_count_by_major_code",
                    "record_count_by_degree_level",
                    "record_count_by_status",
                }
            ),
        },
        allowed_dimensions={
            "student": frozenset({"gender", "student_status", "program_id", "admission_year_id"}),
            "class": frozenset({"course_id", "semester_id", "class_status"}),
            "enrollment": frozenset({"class_id", "enrollment_status"}),
            "semester": frozenset({"academic_year", "status"}),
            "course": frozenset({"status"}),
        },
        supported_filters=frozenset({"dataset_id", "scope", "entity", "metric", "dimension"}),
        required_permissions=frozenset({RoleCode.ACADEMIC_MANAGER}),
        granularity="per-scope-per-dimension-group-count",
        aggregation_semantics=(
            "Pre-aggregated record counts per (scope, entity, metric, dimensions). "
            "Do NOT SUM(value) across different metrics or dimensions."
        ),
        cross_scope_aggregation_allowed=False,
        cross_scope_restriction_note=(
            "Số liệu được thống kê riêng theo từng bộ dữ liệu, chưa gộp trùng giữa các nguồn "
            "nên không nên cộng dồn trực tiếp thành tổng duy nhất toàn đơn vị."
        ),
        max_staleness_hours=168,
        contains_pii=False,
    ),
    "gold.admissions_summary": GoldDatasetSpec(
        dataset_key="gold.admissions_summary",
        domain="admissions",
        view_name="gold.admissions_summary",
        allowed_entities=frozenset(
            {
                "applicant",
                "admission",
                "program",
                "major",
                "import_admissions_registration_v1",
            }
        ),
        allowed_metrics={
            "applicant": frozenset(
                {"record_count", "record_count_by_gender", "record_count_by_province"}
            ),
            "admission": frozenset(
                {
                    "record_count",
                    "record_count_by_program_id",
                    "record_count_by_admission_year_id",
                    "record_count_by_admission_method_id",
                    "record_count_by_admission_status",
                }
            ),
            "import_admissions_registration_v1": frozenset(
                {
                    "record_count",
                    "distinct_applicant_count",
                    "registration_count",
                    "record_count_by_program_code",
                    "record_count_by_year_label",
                    "record_count_by_method_code",
                    "record_count_by_admission_status",
                }
            ),
        },
        allowed_dimensions={
            "applicant": frozenset({"gender", "province"}),
            "admission": frozenset(
                {"program_id", "admission_year_id", "admission_method_id", "admission_status"}
            ),
            "import_admissions_registration_v1": frozenset(
                {"program_code", "year_label", "method_code", "admission_status"}
            ),
        },
        supported_filters=frozenset({"dataset_id", "scope", "entity", "metric", "dimension"}),
        required_permissions=frozenset({RoleCode.ADMISSIONS_MANAGER}),
        granularity="per-scope-per-dimension-group-count",
        aggregation_semantics=(
            "Pre-aggregated record counts per (scope, entity, metric, dimensions). "
            "Do NOT SUM(value) across different metrics or dimensions."
        ),
        cross_scope_aggregation_allowed=False,
        cross_scope_restriction_note=(
            "Số liệu được thống kê riêng theo từng bộ dữ liệu, chưa gộp trùng giữa các nguồn."
        ),
        max_staleness_hours=168,
        contains_pii=False,
    ),
    "gold.hr_summary": GoldDatasetSpec(
        dataset_key="gold.hr_summary",
        domain="hr",
        view_name="gold.hr_summary",
        allowed_entities=frozenset(
            {
                "employee",
                "assignment",
                "lecturer",
                "import_hr_employee_v1",
                "import_hr_assignment_v1",
            }
        ),
        allowed_metrics={
            "employee": frozenset(
                {
                    "record_count",
                    "record_count_by_gender",
                    "record_count_by_employee_status",
                    "record_count_by_birth_year",
                }
            ),
            "assignment": frozenset(
                {
                    "record_count",
                    "record_count_by_department_id",
                    "record_count_by_position_id",
                    "record_count_by_assignment_status",
                }
            ),
            "lecturer": frozenset(
                {
                    "record_count",
                    "record_count_by_academic_degree",
                    "record_count_by_academic_title",
                }
            ),
            "import_hr_employee_v1": frozenset(
                {
                    "record_count",
                    "distinct_employee_count",
                    "record_count_by_gender",
                    "record_count_by_employee_status",
                    "record_count_by_academic_degree",
                    "record_count_by_academic_title",
                }
            ),
            "import_hr_assignment_v1": frozenset(
                {
                    "record_count",
                    "record_count_by_department_code",
                    "record_count_by_position_code",
                    "record_count_by_assignment_status",
                }
            ),
        },
        allowed_dimensions={
            "employee": frozenset({"gender", "employee_status", "birth_year"}),
            "assignment": frozenset({"department_id", "position_id", "assignment_status"}),
            "lecturer": frozenset({"academic_degree", "academic_title"}),
            "import_hr_employee_v1": frozenset(
                {"gender", "employee_status", "academic_degree", "academic_title"}
            ),
            "import_hr_assignment_v1": frozenset(
                {"department_code", "position_code", "assignment_status"}
            ),
        },
        supported_filters=frozenset({"dataset_id", "scope", "entity", "metric", "dimension"}),
        required_permissions=frozenset({RoleCode.HR_MANAGER}),
        granularity="per-scope-per-dimension-group-count",
        aggregation_semantics=(
            "Pre-aggregated record counts per (scope, entity, metric, dimensions). "
            "Do NOT SUM(value) across different metrics or dimensions."
        ),
        cross_scope_aggregation_allowed=False,
        cross_scope_restriction_note=(
            "Số liệu được thống kê riêng theo từng bộ dữ liệu, chưa gộp trùng giữa các nguồn."
        ),
        max_staleness_hours=168,
        contains_pii=False,
    ),
    "gold.course_performance": GoldDatasetSpec(
        dataset_key="gold.course_performance",
        domain="academic",
        view_name="gold.course_performance",
        allowed_entities=frozenset({"course_performance"}),
        allowed_metrics={
            "course_performance": frozenset(
                {
                    "total_enrollments",
                    "graded_count",
                    "passed_count",
                    "failed_count",
                    "pending_count",
                    "pass_rate",
                    "failure_rate",
                    "grade_completion_rate",
                }
            )
        },
        allowed_dimensions={
            "course_performance": frozenset({"academic_year", "semester_code", "course_code"})
        },
        supported_filters=frozenset({"academic_year", "semester_code", "course_code"}),
        required_permissions=frozenset({RoleCode.ACADEMIC_MANAGER}),
        granularity="per-department-per-academic_year-per-semester-per-course",
        aggregation_semantics=(
            "Pre-computed course performance metrics per (owner_department_id, academic_year, "
            "semester_code, course_code) from active published Gold detailed snapshots. "
            "Rates return null when denominator is 0; never treat null score as 0 or failed."
        ),
        cross_scope_aggregation_allowed=False,
        cross_scope_restriction_note=(
            "Số liệu thuộc phạm vi quản lý của đơn vị; không nên lấy trung bình cộng tỷ lệ "
            "giữa các học phần mà không tính trọng số theo quy mô."
        ),
        max_staleness_hours=168,
        contains_pii=False,
    ),
    "gold.course_class_performance": GoldDatasetSpec(
        dataset_key="gold.course_class_performance",
        domain="academic",
        view_name="gold.course_class_performance",
        allowed_entities=frozenset({"course_class_performance"}),
        allowed_metrics={
            "course_class_performance": frozenset(
                {
                    "total_enrollments",
                    "graded_count",
                    "passed_count",
                    "failed_count",
                    "pending_count",
                    "failure_rate",
                    "grade_completion_rate",
                    "midterm_count",
                    "avg_midterm_score",
                    "final_count",
                    "avg_final_score",
                    "avg_total_score",
                }
            )
        },
        allowed_dimensions={
            "course_class_performance": frozenset(
                {
                    "academic_year",
                    "semester_code",
                    "course_code",
                    "class_code",
                    "primary_lecturer_code",
                }
            )
        },
        supported_filters=frozenset({"academic_year", "semester_code", "course_code"}),
        required_permissions=frozenset({RoleCode.ACADEMIC_MANAGER}),
        granularity="per-department-per-academic_year-per-semester-per-course-per-class",
        aggregation_semantics=(
            "Pre-computed class-section performance per (owner_department_id, academic_year, "
            "semester_code, course_code, class_code) with primary lecturer code and average "
            "midterm/final scores over enrollments that have that score. Rates and averages are "
            "null when nothing was recorded; never treat null as 0."
        ),
        cross_scope_aggregation_allowed=False,
        cross_scope_restriction_note=(
            "Số liệu theo từng lớp học phần trong phạm vi phòng quản lý; khi so sánh giữa các lớp "
            "cần lưu ý sĩ số khác nhau, không lấy trung bình cộng tỷ lệ của các lớp."
        ),
        max_staleness_hours=168,
        contains_pii=False,
    ),
    "gold.academic_entity_counts": GoldDatasetSpec(
        dataset_key="gold.academic_entity_counts",
        domain="academic",
        view_name="gold.academic_entity_counts",
        allowed_entities=frozenset({"academic_entity_count"}),
        allowed_metrics={
            "academic_entity_count": frozenset({"distinct_count", "source_upload_count"})
        },
        allowed_dimensions={"academic_entity_count": frozenset({"entity"})},
        supported_filters=frozenset({"entity"}),
        required_permissions=frozenset(
            {RoleCode.ACADEMIC_STAFF, RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}
        ),
        granularity="per-department-per-entity",
        aggregation_semantics=(
            "Distinct business-code counts (student_code, course_code, class_code, semester_code, "
            "student_code|class_code, faculty_code, major_code, program_code) across every active "
            "published academic Gold scope of the owner department."
        ),
        cross_scope_aggregation_allowed=False,
        cross_scope_restriction_note=(
            "Số lượng được đếm theo mã không trùng trong phạm vi phòng quản lý dữ liệu; "
            "không cộng số liệu giữa các phòng vì một mã có thể thuộc nhiều phòng."
        ),
        max_staleness_hours=168,
        contains_pii=False,
    ),
}


def get_dataset_spec(dataset_key: str) -> GoldDatasetSpec:
    """Tra cứu đặc tả dataset trong allowlist; từ chối nếu không nằm trong danh mục."""
    spec = GOLD_DATASET_REGISTRY.get(dataset_key)
    if spec is None:
        raise AppException(
            f"Dataset '{dataset_key}' is not in the approved Gold allowlist.",
            code="DATASET_NOT_ALLOWED",
            status_code=400,
        )
    return spec


def validate_query_spec(
    dataset_key: str,
    entity: str,
    metric: str,
    dimension: str | None = None,
) -> GoldDatasetSpec:
    """Xác thực dataset, entity, metric và dimension (nếu có) theo allowlist trước khi truy vấn."""
    spec = get_dataset_spec(dataset_key)
    if entity not in spec.allowed_entities:
        raise AppException(
            f"Entity '{entity}' is not allowed for dataset '{dataset_key}'.",
            code="ENTITY_NOT_ALLOWED",
            status_code=400,
        )
    entity_metrics = spec.allowed_metrics.get(entity, frozenset())
    if metric not in entity_metrics:
        raise AppException(
            f"Metric '{metric}' is not supported for entity '{entity}' in '{dataset_key}'.",
            code="UNSUPPORTED_METRIC",
            status_code=400,
        )
    if dimension is not None:
        entity_dims = spec.allowed_dimensions.get(entity, frozenset())
        if dimension not in entity_dims:
            raise AppException(
                f"Dimension '{dimension}' is not supported for entity '{entity}' in '{dataset_key}'.",
                code="DIMENSION_NOT_ALLOWED",
                status_code=400,
            )
    return spec
