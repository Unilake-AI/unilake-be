"""Decision Use Case Registry bất biến cho toàn bộ 6 lĩnh vực của UniLake AI.

- Trọng số & ngưỡng thử nghiệm được gắn nhãn `exp-*` rõ ràng.
- Không để LLM tự định nghĩa trọng số hay business rules.
- Không công bố use case chưa implement là AVAILABLE.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.academic_thresholds import FAILURE_RATE_ALERT_PCT, GRADE_COMPLETION_TARGET_PCT
from app.core.roles import RoleCode
from app.modules.ai.access.role_policy import AICapability, DataSourceClass
from app.modules.ai.access.tool_permission import ToolAvailabilityStatus
from app.modules.ai.decision_engine.data_gate import DataSufficiencyPolicy
from app.modules.ai.decision_engine.rule_engine import RuleDefinition
from app.modules.ai.decision_engine.schemas import (
    CriterionDirection,
    CriterionSpec,
    NormalizationMethod,
)


@dataclass(frozen=True)
class DecisionUseCaseSpec:
    use_case_id: str
    domain: str
    required_capabilities: frozenset[AICapability]
    allowed_roles: frozenset[RoleCode]
    required_tools: tuple[str, ...]
    required_data_sources: frozenset[DataSourceClass]
    required_metrics: tuple[str, ...]
    data_sufficiency_policy: DataSufficiencyPolicy
    evaluation_criteria: tuple[CriterionSpec, ...]
    rule_set: tuple[RuleDefinition, ...]
    policy_version: str
    experimental: bool
    availability_status: ToolAvailabilityStatus


# Ngưỡng dùng chung với trang tổng quan của trưởng phòng (app/core/academic_thresholds.py).
ACAD_FAILURE_RATE_ALERT_PCT = FAILURE_RATE_ALERT_PCT

ACADEMIC_COURSE_REVIEW_RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        rule_id="ACAD_HIGH_FAILURE_RATE",
        domain="academic",
        required_metrics=("failure_rate",),
        severity="HIGH",
        policy_version="exp-academic-course-review-v1",
        predicate=lambda r: float(r["failure_rate"]) >= ACAD_FAILURE_RATE_ALERT_PCT,
        explanation_builder=lambda r: (
            f"Học phần {r.get('course_code')} có tỷ lệ không đạt {r['failure_rate']}% "
            "(>= ngưỡng thử nghiệm 25%)."
        ),
        recommended_action="Rà soát đề cương, chuẩn đầu ra, đề thi và tổ chức phụ đạo cho học phần.",
    ),
    RuleDefinition(
        rule_id="ACAD_LOW_GRADE_COMPLETION",
        domain="academic",
        required_metrics=("grade_completion_rate",),
        severity="MEDIUM",
        policy_version="exp-academic-course-review-v1",
        predicate=lambda r: float(r["grade_completion_rate"]) < GRADE_COMPLETION_TARGET_PCT,
        explanation_builder=lambda r: (
            f"Học phần {r.get('course_code')} mới hoàn tất nhập điểm {r['grade_completion_rate']}% "
            "(< ngưỡng thử nghiệm 90%)."
        ),
        recommended_action="Đôn đốc giảng viên hoàn tất nhập điểm trước khi chốt đánh giá cuối kỳ.",
    ),
)

GOVERNANCE_DATASET_REVIEW_RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        rule_id="GOV_QUARANTINE_PRESENT",
        domain="governance",
        required_metrics=("quarantined_record_count",),
        severity="MEDIUM",
        policy_version="exp-governance-dataset-review-v1",
        predicate=lambda r: int(r["quarantined_record_count"]) > 0,
        explanation_builder=lambda r: (
            f"Dataset {r.get('dataset_id')} có {r['quarantined_record_count']} bản ghi bị cách ly "
            "(chưa có mẫu số tổng dòng nên không tính tỷ lệ lỗi)."
        ),
        recommended_action="Kiểm tra mã lỗi quarantine và phối hợp Staff chuẩn hóa lại nguồn dữ liệu.",
    ),
    RuleDefinition(
        rule_id="GOV_OPEN_DQ_ISSUES",
        domain="governance",
        required_metrics=("open_issue_count",),
        severity="MEDIUM",
        policy_version="exp-governance-dataset-review-v1",
        predicate=lambda r: int(r["open_issue_count"]) > 0,
        explanation_builder=lambda r: (
            f"Dataset {r.get('dataset_id')} còn {r['open_issue_count']} Data Quality issue chưa xác minh."
        ),
        recommended_action="Phân công rà soát và xác minh các Data Quality issue đang mở.",
    ),
    RuleDefinition(
        rule_id="GOV_PUBLICATION_BLOCKED_OR_FAILED",
        domain="governance",
        required_metrics=("has_blocked_or_failed_publication",),
        severity="HIGH",
        policy_version="exp-governance-dataset-review-v1",
        predicate=lambda r: bool(r["has_blocked_or_failed_publication"]),
        explanation_builder=lambda r: (
            f"Dataset {r.get('dataset_id')} có lần chạy xuất bản/đồng bộ Gold bị BLOCKED hoặc FAILED."
        ),
        recommended_action="Kiểm tra trạng thái cleaning/sync và xử lý lỗi khóa ngoại hoặc contract trước khi xuất bản lại.",
    ),
)

DECISION_USE_CASE_REGISTRY: dict[str, DecisionUseCaseSpec] = {
    "academic_course_review": DecisionUseCaseSpec(
        use_case_id="academic_course_review",
        domain="academic",
        required_capabilities=frozenset(
            {AICapability.DOMAIN_DECISION_SUPPORT, AICapability.EXECUTIVE_DECISION_SUPPORT}
        ),
        allowed_roles=frozenset({RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}),
        required_tools=("get_course_performance",),
        required_data_sources=frozenset({DataSourceClass.BUSINESS_GOLD}),
        required_metrics=(
            "failure_rate",
            "failed_count",
            "grade_completion_rate",
            "total_enrollments",
        ),
        data_sufficiency_policy=DataSufficiencyPolicy(
            required_metrics=("failure_rate", "failed_count"),
            min_sample_size=5,
            sample_size_field="total_enrollments",
            min_graded_count=5,
            graded_count_field="graded_count",
            min_completion_rate=50.0,
            completion_rate_field="grade_completion_rate",
        ),
        # Trọng số thử nghiệm (experimental): failure_rate 60%, failed_count 40%
        evaluation_criteria=(
            CriterionSpec(
                metric_key="failure_rate",
                weight=0.60,
                direction=CriterionDirection.BENEFIT,
                normalization=NormalizationMethod.MIN_MAX,
            ),
            CriterionSpec(
                metric_key="failed_count",
                weight=0.40,
                direction=CriterionDirection.BENEFIT,
                normalization=NormalizationMethod.MIN_MAX,
            ),
        ),
        rule_set=ACADEMIC_COURSE_REVIEW_RULES,
        policy_version="exp-academic-course-review-v1",
        experimental=True,
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "governance_dataset_review": DecisionUseCaseSpec(
        use_case_id="governance_dataset_review",
        domain="governance",
        required_capabilities=frozenset({AICapability.DATA_GOVERNANCE}),
        allowed_roles=frozenset({RoleCode.DATA_ADMIN}),
        required_tools=(
            "get_data_quality_summary",
            "get_quarantine_summary",
            "get_dataset_publication_status",
        ),
        required_data_sources=frozenset({DataSourceClass.GOVERNANCE_METADATA}),
        required_metrics=("quarantined_record_count", "open_issue_count"),
        data_sufficiency_policy=DataSufficiencyPolicy(required_metrics=()),
        # Chưa đủ metadata severity & mẫu số -> chỉ dùng Rule Engine, chưa dùng MCDA
        evaluation_criteria=(),
        rule_set=GOVERNANCE_DATASET_REVIEW_RULES,
        policy_version="exp-governance-dataset-review-v1",
        experimental=True,
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    # --- Phase 5.2 Multi-Domain Decision Use Cases ---
    "admissions_review": DecisionUseCaseSpec(
        use_case_id="admissions_review",
        domain="admissions",
        required_capabilities=frozenset(
            {AICapability.DOMAIN_DECISION_SUPPORT, AICapability.EXECUTIVE_DECISION_SUPPORT}
        ),
        allowed_roles=frozenset({RoleCode.ADMISSIONS_MANAGER, RoleCode.VIEWER}),
        required_tools=("get_application_distribution", "get_admission_status_summary"),
        required_data_sources=frozenset({DataSourceClass.BUSINESS_GOLD}),
        required_metrics=("record_count",),
        data_sufficiency_policy=DataSufficiencyPolicy(required_metrics=()),
        evaluation_criteria=(),
        rule_set=(),
        policy_version="exp-admissions-review-v1",
        experimental=True,
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "hr_review": DecisionUseCaseSpec(
        use_case_id="hr_review",
        domain="hr",
        required_capabilities=frozenset(
            {AICapability.DOMAIN_DECISION_SUPPORT, AICapability.EXECUTIVE_DECISION_SUPPORT}
        ),
        allowed_roles=frozenset({RoleCode.HR_MANAGER, RoleCode.VIEWER}),
        required_tools=(
            "get_employee_distribution",
            "get_lecturer_distribution",
            "get_assignment_distribution",
        ),
        required_data_sources=frozenset({DataSourceClass.BUSINESS_GOLD}),
        required_metrics=("record_count",),
        data_sufficiency_policy=DataSufficiencyPolicy(required_metrics=()),
        evaluation_criteria=(),
        rule_set=(),
        policy_version="exp-hr-review-v1",
        experimental=True,
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "staff_data_review": DecisionUseCaseSpec(
        use_case_id="staff_data_review",
        domain="governance",
        required_capabilities=frozenset({AICapability.OPERATIONAL_ASSISTANCE}),
        allowed_roles=frozenset(
            {RoleCode.ACADEMIC_STAFF, RoleCode.ADMISSIONS_STAFF, RoleCode.HR_STAFF}
        ),
        required_tools=(
            "get_data_quality_summary",
            "get_quarantine_summary",
            "get_dataset_publication_status",
        ),
        required_data_sources=frozenset({DataSourceClass.GOVERNANCE_METADATA}),
        required_metrics=(),
        data_sufficiency_policy=DataSufficiencyPolicy(required_metrics=()),
        evaluation_criteria=(),
        rule_set=GOVERNANCE_DATASET_REVIEW_RULES,
        policy_version="exp-staff-data-review-v1",
        experimental=True,
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "system_review": DecisionUseCaseSpec(
        use_case_id="system_review",
        domain="system",
        required_capabilities=frozenset({AICapability.SYSTEM_MONITORING}),
        allowed_roles=frozenset({RoleCode.ADMIN}),
        required_tools=("get_pipeline_health", "get_worker_health", "get_failed_jobs_summary"),
        required_data_sources=frozenset({DataSourceClass.SYSTEM_METRICS}),
        required_metrics=(),
        data_sufficiency_policy=DataSufficiencyPolicy(required_metrics=()),
        evaluation_criteria=(),
        rule_set=(),
        policy_version="exp-system-review-v1",
        experimental=True,
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "executive_review": DecisionUseCaseSpec(
        use_case_id="executive_review",
        domain="executive",
        required_capabilities=frozenset({AICapability.EXECUTIVE_DECISION_SUPPORT}),
        allowed_roles=frozenset({RoleCode.VIEWER}),
        required_tools=(
            "recommend_course_review",
            "recommend_admissions_review",
            "recommend_hr_review",
        ),
        required_data_sources=frozenset({DataSourceClass.BUSINESS_GOLD}),
        required_metrics=(),
        data_sufficiency_policy=DataSufficiencyPolicy(required_metrics=()),
        evaluation_criteria=(),
        rule_set=(),
        policy_version="exp-executive-review-v1",
        experimental=True,
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
}
