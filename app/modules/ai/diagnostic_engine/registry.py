"""Registry dùng chung cho Diagnostic Use Cases trên toàn bộ 6 lĩnh vực."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.roles import RoleCode
from app.modules.ai.access.role_policy import AICapability, DataSourceClass
from app.modules.ai.access.tool_permission import ToolAvailabilityStatus


@dataclass(frozen=True)
class DiagnosticUseCaseSpec:
    use_case_id: str
    domain: str
    allowed_roles: frozenset[RoleCode]
    required_capabilities: frozenset[AICapability]
    data_source_class: DataSourceClass
    supported_methods: tuple[str, ...]
    missing_sources: tuple[str, ...]
    availability_status: ToolAvailabilityStatus


DIAGNOSTIC_USE_CASE_REGISTRY: dict[str, DiagnosticUseCaseSpec] = {
    "academic_course_failure_diagnosis": DiagnosticUseCaseSpec(
        use_case_id="academic_course_failure_diagnosis",
        domain="academic",
        allowed_roles=frozenset({RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}),
        required_capabilities=frozenset(
            {AICapability.DOMAIN_DECISION_SUPPORT, AICapability.EXECUTIVE_DECISION_SUPPORT}
        ),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        supported_methods=(
            "comparative_analysis",
            "grade_completion_check",
            "anomaly_detection",
            "class_section_comparison",
            "component_score_comparison",
        ),
        # Nguồn chưa có trong Gold. Phân tách theo lớp/giảng viên và điểm thành phần lấy từ
        # `gold.course_class_performance`; chỉ được ghi là thiếu khi mart đó chưa có số liệu.
        missing_sources=(
            "Dữ liệu chuyên cần của sinh viên (attendance)",
            "Kết quả học phần tiên quyết của sinh viên (prerequisite_course_id)",
        ),
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "admissions_conversion_diagnosis": DiagnosticUseCaseSpec(
        use_case_id="admissions_conversion_diagnosis",
        domain="admissions",
        allowed_roles=frozenset({RoleCode.ADMISSIONS_MANAGER, RoleCode.VIEWER}),
        required_capabilities=frozenset({AICapability.DOMAIN_DECISION_SUPPORT}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        supported_methods=(),
        missing_sources=("gold.admission_performance", "gold.confirmation_performance"),
        availability_status=ToolAvailabilityStatus.NOT_IMPLEMENTED,
    ),
    "hr_attrition_or_workload_diagnosis": DiagnosticUseCaseSpec(
        use_case_id="hr_attrition_or_workload_diagnosis",
        domain="hr",
        allowed_roles=frozenset({RoleCode.HR_MANAGER, RoleCode.VIEWER}),
        required_capabilities=frozenset({AICapability.DOMAIN_DECISION_SUPPORT}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        supported_methods=(),
        missing_sources=("gold.teaching_allocation", "gold.personnel_assignment"),
        availability_status=ToolAvailabilityStatus.NOT_IMPLEMENTED,
    ),
}
