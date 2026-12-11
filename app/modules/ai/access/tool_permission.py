"""Tool Registry bất biến dùng chung cho toàn bộ 6 nhóm AI Tools.

- Phân biệt rõ tool đã implement (AVAILABLE), chưa implement (NOT_IMPLEMENTED),
  và chưa có dữ liệu (DATA_UNAVAILABLE).
- Không công bố tool chưa hoạt động là AVAILABLE.
- Kiểm tra quyền 2 lớp: khi cấp tool context và tại thời điểm thực thi tool.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access.role_policy import AICapability, DataSourceClass

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.modules.ai.access.domain_scope import AuthorizedScope


class ToolAuthSubject(Protocol):
    """Phần ngữ cảnh phân quyền mà bước cấp quyền tool cần đọc.

    AIAuthContext khớp theo cấu trúc. Khai báo riêng để module này không phụ thuộc ngược
    vào authorization, nơi gọi get_allowed_tools khi dựng ngữ cảnh.
    """

    @property
    def roles(self) -> frozenset[RoleCode]: ...
    @property
    def allowed_domains(self) -> frozenset[str]: ...
    @property
    def authorized_scopes(self) -> Sequence[AuthorizedScope]: ...
    @property
    def allowed_capabilities(self) -> frozenset[AICapability]: ...
    @property
    def allowed_data_sources(self) -> frozenset[DataSourceClass]: ...


class ToolAvailabilityStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
    DATA_UNAVAILABLE = "DATA_UNAVAILABLE"


@dataclass(frozen=True)
class ToolSpec:
    tool_name: str
    tool_group: str  # academic | admissions | hr | executive | governance | system
    description: str
    required_capabilities: frozenset[AICapability]
    required_domains: frozenset[str]
    allowed_roles: frozenset[RoleCode]
    data_source_class: DataSourceClass
    required_dataset_permissions: frozenset[str]
    input_schema: str
    output_schema: str
    evidence_requirements: str
    availability_status: ToolAvailabilityStatus
    # Tùy chọn: yêu cầu có ÍT NHẤT 1 capability trong tập này (dùng cho decision tools hỗ trợ cả Manager & Viewer)
    required_any_capabilities: frozenset[AICapability] = frozenset()


TOOL_REGISTRY: dict[str, ToolSpec] = {
    # --- ACADEMIC TOOLS ---
    "get_student_distribution": ToolSpec(
        tool_name="get_student_distribution",
        tool_group="academic",
        description="Phân bố sinh viên theo gender, student_status, program_id, admission_year_id từ gold.academic_summary.",
        required_capabilities=frozenset({AICapability.BUSINESS_ANALYTICS}),
        required_domains=frozenset({"academic"}),
        allowed_roles=frozenset(
            {RoleCode.ACADEMIC_STAFF, RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}
        ),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.academic_summary"}),
        input_schema="StudentDistributionArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem per active Gold snapshot",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_academic_entity_counts": ToolSpec(
        tool_name="get_academic_entity_counts",
        tool_group="academic",
        description="Số lượng sinh viên, học phần, lớp học phần, học kỳ, lượt đăng ký, khoa, ngành, chương trình đào tạo (đếm theo mã không trùng trên mọi file đã công bố).",
        required_capabilities=frozenset({AICapability.BUSINESS_ANALYTICS}),
        required_domains=frozenset({"academic"}),
        allowed_roles=frozenset(
            {RoleCode.ACADEMIC_STAFF, RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}
        ),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset(
            {"gold.academic_entity_counts", "gold.academic_summary"}
        ),
        input_schema="AcademicEntityCountsArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem per active Gold snapshot",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_course_performance": ToolSpec(
        tool_name="get_course_performance",
        tool_group="academic",
        description="Đọc số liệu kết quả học tập, tỷ lệ đạt/trượt và tiến độ nhập điểm theo học phần từ gold.course_performance.",
        required_capabilities=frozenset({AICapability.BUSINESS_ANALYTICS}),
        required_domains=frozenset({"academic"}),
        allowed_roles=frozenset({RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.course_performance"}),
        input_schema="CoursePerformanceArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem with mart_snapshot_id & source snapshots",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "recommend_course_review": ToolSpec(
        tool_name="recommend_course_review",
        tool_group="academic",
        description="Xếp hạng học phần cần ưu tiên rà soát bằng WSM thử nghiệm (60% failure_rate, 40% failed_count) + Rule Engine.",
        required_capabilities=frozenset(),
        required_any_capabilities=frozenset(
            {AICapability.DOMAIN_DECISION_SUPPORT, AICapability.EXECUTIVE_DECISION_SUPPORT}
        ),
        required_domains=frozenset({"academic"}),
        allowed_roles=frozenset({RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.course_performance"}),
        input_schema="CoursePerformanceArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="MCDA / Rule Engine recommendation grounded in gold.course_performance Evidence",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "diagnose_course_failure": ToolSpec(
        tool_name="diagnose_course_failure",
        tool_group="academic",
        description="Phân tích chẩn đoán tỷ lệ không đạt của học phần (so sánh cùng kỳ, so sánh các lớp học phần và giảng viên, điểm giữa kỳ so với cuối kỳ, tiến độ nhập điểm, bất thường IQR, nêu rõ missing evidence).",
        required_capabilities=frozenset(),
        required_any_capabilities=frozenset(
            {AICapability.DOMAIN_DECISION_SUPPORT, AICapability.EXECUTIVE_DECISION_SUPPORT}
        ),
        required_domains=frozenset({"academic"}),
        allowed_roles=frozenset({RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset(
            {"gold.course_performance", "gold.course_class_performance"}
        ),
        input_schema="DiagnoseCourseFailureArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="DiagnosticResult grounded in gold.course_performance and gold.course_class_performance Evidence",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    # --- ADMISSIONS TOOLS ---
    "get_application_distribution": ToolSpec(
        tool_name="get_application_distribution",
        tool_group="admissions",
        description="Phân bố hồ sơ/thí sinh tuyển sinh từ gold.admissions_summary.",
        required_capabilities=frozenset({AICapability.BUSINESS_ANALYTICS}),
        required_domains=frozenset({"admissions"}),
        allowed_roles=frozenset(
            {RoleCode.ADMISSIONS_STAFF, RoleCode.ADMISSIONS_MANAGER, RoleCode.VIEWER}
        ),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.admissions_summary"}),
        input_schema="ApplicationDistributionArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem per active Gold snapshot",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_admission_status_summary": ToolSpec(
        tool_name="get_admission_status_summary",
        tool_group="admissions",
        description="Tổng hợp trạng thái xét tuyển từ gold.admissions_summary.",
        required_capabilities=frozenset({AICapability.BUSINESS_ANALYTICS}),
        required_domains=frozenset({"admissions"}),
        allowed_roles=frozenset(
            {RoleCode.ADMISSIONS_STAFF, RoleCode.ADMISSIONS_MANAGER, RoleCode.VIEWER}
        ),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.admissions_summary"}),
        input_schema="AdmissionStatusSummaryArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem per active Gold snapshot",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "recommend_admissions_review": ToolSpec(
        tool_name="recommend_admissions_review",
        tool_group="admissions",
        description="Hỗ trợ rà soát phân bố hồ sơ tuyển sinh từ gold.admissions_summary (Statistical + Rule Engine).",
        required_capabilities=frozenset(),
        required_any_capabilities=frozenset(
            {AICapability.DOMAIN_DECISION_SUPPORT, AICapability.EXECUTIVE_DECISION_SUPPORT}
        ),
        required_domains=frozenset({"admissions"}),
        allowed_roles=frozenset({RoleCode.ADMISSIONS_MANAGER, RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.admissions_summary"}),
        input_schema="AdmissionStatusSummaryArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem per active Gold snapshot",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    # --- HR TOOLS ---
    "get_employee_distribution": ToolSpec(
        tool_name="get_employee_distribution",
        tool_group="hr",
        description="Phân bố nhân sự theo gender, employee_status, birth_year từ gold.hr_summary.",
        required_capabilities=frozenset({AICapability.BUSINESS_ANALYTICS}),
        required_domains=frozenset({"hr"}),
        allowed_roles=frozenset({RoleCode.HR_STAFF, RoleCode.HR_MANAGER, RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.hr_summary"}),
        input_schema="EmployeeDistributionArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem per active Gold snapshot",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_lecturer_distribution": ToolSpec(
        tool_name="get_lecturer_distribution",
        tool_group="hr",
        description="Phân bố giảng viên theo academic_degree, academic_title từ gold.hr_summary.",
        required_capabilities=frozenset({AICapability.BUSINESS_ANALYTICS}),
        required_domains=frozenset({"hr"}),
        allowed_roles=frozenset({RoleCode.HR_STAFF, RoleCode.HR_MANAGER, RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.hr_summary"}),
        input_schema="LecturerDistributionArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem per active Gold snapshot",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_assignment_distribution": ToolSpec(
        tool_name="get_assignment_distribution",
        tool_group="hr",
        description="Phân bố phân công công tác theo department_id, position_id, assignment_status từ gold.hr_summary.",
        required_capabilities=frozenset({AICapability.BUSINESS_ANALYTICS}),
        required_domains=frozenset({"hr"}),
        allowed_roles=frozenset({RoleCode.HR_STAFF, RoleCode.HR_MANAGER, RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.hr_summary"}),
        input_schema="AssignmentDistributionArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem per active Gold snapshot",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "recommend_hr_review": ToolSpec(
        tool_name="recommend_hr_review",
        tool_group="hr",
        description="Hỗ trợ rà soát cơ cấu nhân sự & giảng viên từ gold.hr_summary (không xếp hạng cá nhân).",
        required_capabilities=frozenset(),
        required_any_capabilities=frozenset(
            {AICapability.DOMAIN_DECISION_SUPPORT, AICapability.EXECUTIVE_DECISION_SUPPORT}
        ),
        required_domains=frozenset({"hr"}),
        allowed_roles=frozenset({RoleCode.HR_MANAGER, RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset({"gold.hr_summary"}),
        input_schema="HRReviewArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Deterministic EvidenceItem per active Gold snapshot",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    # --- EXECUTIVE TOOLS ---
    "get_cross_domain_overview": ToolSpec(
        tool_name="get_cross_domain_overview",
        tool_group="executive",
        description="Tổng hợp song song số liệu Gold của 3 lĩnh vực Academic, Admissions, HR cho Hiệu trưởng (không join giả).",
        required_capabilities=frozenset({AICapability.CROSS_DOMAIN_ANALYTICS}),
        required_domains=frozenset({"academic", "admissions", "hr"}),
        allowed_roles=frozenset({RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset(
            {"gold.academic_summary", "gold.admissions_summary", "gold.hr_summary"}
        ),
        input_schema="CrossDomainOverviewArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Separate EvidenceItem list & snapshot metadata per domain",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "recommend_executive_review": ToolSpec(
        tool_name="recommend_executive_review",
        tool_group="executive",
        description="Tổng hợp khuyến nghị cấp Hiệu trưởng riêng theo từng domain (không join giả, không so sánh điểm WSM chéo).",
        required_capabilities=frozenset({AICapability.EXECUTIVE_DECISION_SUPPORT}),
        required_domains=frozenset({"academic", "admissions", "hr"}),
        allowed_roles=frozenset({RoleCode.VIEWER}),
        data_source_class=DataSourceClass.BUSINESS_GOLD,
        required_dataset_permissions=frozenset(
            {"gold.course_performance", "gold.admissions_summary", "gold.hr_summary"}
        ),
        input_schema="ExecutiveReviewArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="Separate EvidenceItem list per domain",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    # --- GOVERNANCE TOOLS (Phase 4 — AVAILABLE qua ai_governance_reader) ---
    "get_data_quality_summary": ToolSpec(
        tool_name="get_data_quality_summary",
        tool_group="governance",
        description="Tổng hợp số lượng Data Quality issues theo dataset/domain/status từ gov_meta.data_quality_summary.",
        required_capabilities=frozenset({AICapability.DATA_QUALITY_ANALYSIS}),
        required_domains=frozenset(),
        allowed_roles=frozenset(
            {
                RoleCode.DATA_ADMIN,
                RoleCode.ACADEMIC_STAFF,
                RoleCode.ADMISSIONS_STAFF,
                RoleCode.HR_STAFF,
            }
        ),
        data_source_class=DataSourceClass.GOVERNANCE_METADATA,
        required_dataset_permissions=frozenset({"gov_meta.data_quality_summary"}),
        input_schema="GovernanceScopedArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=GOVERNANCE_METADATA)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_quarantine_summary": ToolSpec(
        tool_name="get_quarantine_summary",
        tool_group="governance",
        description="Tổng hợp số bản ghi bị cách ly theo error_code từ gov_meta.quarantine_summary (không raw payload).",
        required_capabilities=frozenset({AICapability.DATA_QUALITY_ANALYSIS}),
        required_domains=frozenset(),
        allowed_roles=frozenset(
            {
                RoleCode.DATA_ADMIN,
                RoleCode.ACADEMIC_STAFF,
                RoleCode.ADMISSIONS_STAFF,
                RoleCode.HR_STAFF,
            }
        ),
        data_source_class=DataSourceClass.GOVERNANCE_METADATA,
        required_dataset_permissions=frozenset({"gov_meta.quarantine_summary"}),
        input_schema="GovernanceScopedArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=GOVERNANCE_METADATA)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_dataset_publication_status": ToolSpec(
        tool_name="get_dataset_publication_status",
        tool_group="governance",
        description="Trạng thái cleaning, publication, Gold job và Gold sync từ gov_meta.dataset_publication_status.",
        required_capabilities=frozenset(),
        required_any_capabilities=frozenset(
            {AICapability.DATA_GOVERNANCE, AICapability.DATA_QUALITY_ANALYSIS}
        ),
        required_domains=frozenset(),
        allowed_roles=frozenset(
            {
                RoleCode.DATA_ADMIN,
                RoleCode.ACADEMIC_STAFF,
                RoleCode.ADMISSIONS_STAFF,
                RoleCode.HR_STAFF,
            }
        ),
        data_source_class=DataSourceClass.GOVERNANCE_METADATA,
        required_dataset_permissions=frozenset({"gov_meta.dataset_publication_status"}),
        input_schema="GovernanceScopedArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=GOVERNANCE_METADATA)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_dataset_lineage": ToolSpec(
        tool_name="get_dataset_lineage",
        tool_group="governance",
        description="Truy vết các cạnh lineage Bronze -> Silver -> Gold từ gov_meta.pipeline_lineage.",
        required_capabilities=frozenset({AICapability.LINEAGE_ANALYSIS}),
        required_domains=frozenset(),
        allowed_roles=frozenset({RoleCode.DATA_ADMIN}),
        data_source_class=DataSourceClass.GOVERNANCE_METADATA,
        required_dataset_permissions=frozenset({"gov_meta.pipeline_lineage"}),
        input_schema="GovernanceScopedArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=GOVERNANCE_METADATA)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "recommend_dataset_review": ToolSpec(
        tool_name="recommend_dataset_review",
        tool_group="governance",
        description="Đề xuất dataset cần rà soát chất lượng/xuất bản cho DATA_ADMIN (chỉ dùng Rule Engine).",
        required_capabilities=frozenset({AICapability.DATA_GOVERNANCE}),
        required_domains=frozenset(),
        allowed_roles=frozenset({RoleCode.DATA_ADMIN}),
        data_source_class=DataSourceClass.GOVERNANCE_METADATA,
        required_dataset_permissions=frozenset(
            {
                "gov_meta.data_quality_summary",
                "gov_meta.quarantine_summary",
                "gov_meta.dataset_publication_status",
            }
        ),
        input_schema="GovernanceScopedArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=GOVERNANCE_METADATA)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "recommend_staff_data_review": ToolSpec(
        tool_name="recommend_staff_data_review",
        tool_group="governance",
        description="Hỗ trợ tác nghiệp Staff kiểm tra dataset lỗi/quarantine/blocked trong đúng phạm vi được cấp quyền.",
        required_capabilities=frozenset({AICapability.OPERATIONAL_ASSISTANCE}),
        required_domains=frozenset(),
        allowed_roles=frozenset(
            {RoleCode.ACADEMIC_STAFF, RoleCode.ADMISSIONS_STAFF, RoleCode.HR_STAFF}
        ),
        data_source_class=DataSourceClass.GOVERNANCE_METADATA,
        required_dataset_permissions=frozenset(
            {
                "gov_meta.data_quality_summary",
                "gov_meta.quarantine_summary",
                "gov_meta.dataset_publication_status",
            }
        ),
        input_schema="GovernanceScopedArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=GOVERNANCE_METADATA)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    # --- SYSTEM TOOLS (Phase 4 — AVAILABLE qua ai_governance_reader / SYSTEM_METRICS) ---
    "get_pipeline_health": ToolSpec(
        tool_name="get_pipeline_health",
        tool_group="system",
        description="Tổng hợp số lượng Gold job theo trạng thái kỹ thuật từ gov_meta.pipeline_jobs_summary.",
        required_capabilities=frozenset({AICapability.SYSTEM_MONITORING}),
        required_domains=frozenset(),
        allowed_roles=frozenset({RoleCode.ADMIN}),
        data_source_class=DataSourceClass.SYSTEM_METRICS,
        required_dataset_permissions=frozenset({"gov_meta.pipeline_jobs_summary"}),
        input_schema="SystemPipelineArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=SYSTEM_METRICS)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_worker_health": ToolSpec(
        tool_name="get_worker_health",
        tool_group="system",
        description="Giám sát heartbeat và độ trễ của các Gold worker từ gov_meta.worker_health.",
        required_capabilities=frozenset({AICapability.SYSTEM_MONITORING}),
        required_domains=frozenset(),
        allowed_roles=frozenset({RoleCode.ADMIN}),
        data_source_class=DataSourceClass.SYSTEM_METRICS,
        required_dataset_permissions=frozenset({"gov_meta.worker_health"}),
        input_schema="SystemWorkerArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=SYSTEM_METRICS)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "get_failed_jobs_summary": ToolSpec(
        tool_name="get_failed_jobs_summary",
        tool_group="system",
        description="Danh sách job FAILED/RETRY_WAIT kèm mã lỗi kỹ thuật đã redact.",
        required_capabilities=frozenset({AICapability.SYSTEM_MONITORING}),
        required_domains=frozenset(),
        allowed_roles=frozenset({RoleCode.ADMIN}),
        data_source_class=DataSourceClass.SYSTEM_METRICS,
        required_dataset_permissions=frozenset({"gov_meta.pipeline_jobs_summary"}),
        input_schema="SystemPipelineArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=SYSTEM_METRICS)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
    "recommend_system_review": ToolSpec(
        tool_name="recommend_system_review",
        tool_group="system",
        description="Đề xuất kiểm tra sự cố kỹ thuật worker & Gold job cho System Admin (Rule Engine).",
        required_capabilities=frozenset({AICapability.SYSTEM_MONITORING}),
        required_domains=frozenset(),
        allowed_roles=frozenset({RoleCode.ADMIN}),
        data_source_class=DataSourceClass.SYSTEM_METRICS,
        required_dataset_permissions=frozenset(
            {"gov_meta.worker_health", "gov_meta.pipeline_jobs_summary"}
        ),
        input_schema="SystemPipelineArgs",
        output_schema="AnalyticsQueryResponse",
        evidence_requirements="GovernanceEvidenceItem (source_type=SYSTEM_METRICS)",
        availability_status=ToolAvailabilityStatus.AVAILABLE,
    ),
}

# Tương thích ngược với Phase 1/2
TOOL_ALLOWED_ROLES: dict[str, frozenset[RoleCode]] = {
    name: spec.allowed_roles for name, spec in TOOL_REGISTRY.items()
}


def _capabilities_satisfied(
    user_caps: frozenset[AICapability],
    spec: ToolSpec,
) -> bool:
    """Kiểm tra chặt chẽ required_capabilities (tất cả) và required_any_capabilities (ít nhất 1)."""
    if not (spec.required_capabilities <= user_caps):
        return False
    if spec.required_any_capabilities and not (user_caps & spec.required_any_capabilities):
        return False
    return True


def is_tool_authorized(auth: ToolAuthSubject, spec: ToolSpec) -> bool:
    """Kiểm tra quyền thực thi tool đồng nhất cho cả 9 roles (không có ngoại lệ đặc biệt cho Viewer)."""
    if not (auth.roles & spec.allowed_roles):
        return False
    if spec.data_source_class not in auth.allowed_data_sources:
        return False

    # Với các tool gắn 1 domain cụ thể: PHẢI tồn tại ít nhất 1 AuthorizedScope
    # đồng thời thỏa mãn role + domain + capability (chống ghép chéo quyền ở multi-role user).
    if spec.required_domains:
        if len(spec.required_domains) == 1:
            target_domain = next(iter(spec.required_domains))
            for scope in auth.authorized_scopes:
                if (
                    scope.role in spec.allowed_roles
                    and scope.domain == target_domain
                    and _capabilities_satisfied(scope.capabilities, spec)
                ):
                    return True
            return False
        # Multi-domain tool (vd: get_cross_domain_overview) yêu cầu đủ toàn bộ domain & capability
        return spec.required_domains <= auth.allowed_domains and _capabilities_satisfied(
            auth.allowed_capabilities, spec
        )

    # Governance / System tools không ràng buộc 1 domain nghiệp vụ
    return _capabilities_satisfied(auth.allowed_capabilities, spec)


def get_allowed_tools(auth: ToolAuthSubject, *, executable_only: bool = True) -> tuple[str, ...]:
    """Trả về danh sách tên tool được cấp quyền cho user hiện tại."""
    allowed: list[str] = []
    for name, spec in TOOL_REGISTRY.items():
        if executable_only and spec.availability_status != ToolAvailabilityStatus.AVAILABLE:
            continue
        if is_tool_authorized(auth, spec):
            allowed.append(name)
    return tuple(allowed)


def authorize_tool_execution(auth: ToolAuthSubject, tool_name: str) -> ToolSpec:
    """Kiểm tra allowlist, trạng thái availability và quyền thực thi tool."""
    spec = TOOL_REGISTRY.get(tool_name)
    if spec is None:
        raise AppException(
            f"Tool '{tool_name}' không nằm trong Tool Registry được phê duyệt.",
            code="UNSUPPORTED_TOOL",
            status_code=400,
        )
    if not is_tool_authorized(auth, spec):
        raise AppException(
            f"Bạn không có quyền thực thi tool '{tool_name}'.",
            code="FORBIDDEN",
            status_code=403,
        )
    if spec.availability_status != ToolAvailabilityStatus.AVAILABLE:
        raise AppException(
            f"Tool '{tool_name}' hiện chưa khả dụng ({spec.availability_status.value}).",
            code="UNSUPPORTED",
            status_code=501,
        )
    return spec
