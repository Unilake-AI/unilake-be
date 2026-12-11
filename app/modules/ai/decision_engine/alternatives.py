"""Alternative Catalog, Alternative Generation & Deterministic Feasibility Gate (Phase 7.2).

- Quản lý danh mục phương án theo version (`policy_version`) và trạng thái phê duyệt (`EXPERIMENTAL`).
- Không tự tạo chi phí, thời gian triển khai, ROI hay điểm số WSM/TOPSIS giả.
- Feasibility Gate kiểm tra role/domain, hard constraints, prerequisites, evidence và approval.
- Điều kiện chưa biết KHÔNG được tự động đánh giá là đạt.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.roles import RoleCode
from app.modules.ai.decision_engine.mcda import (
    compare_wsm_and_topsis,
    score_and_rank_topsis,
    score_and_rank_wsm,
)
from app.modules.ai.decision_engine.schemas import (
    AlternativeEvaluationPolicy,
    AlternativeSolution,
    ApprovalStatus,
    CriterionValue,
    FeasibilityResult,
    FeasibilityStatus,
    QuantitativeAlternativeSelectionResult,
    ResourceAvailability,
    ValueSource,
)
from app.modules.ai.decision_engine.sensitivity import run_weight_sensitivity


@dataclass(frozen=True)
class AlternativeDefinition:
    alternative_id: str
    use_case_id: str
    domain: str
    allowed_roles: frozenset[RoleCode]
    title: str
    description: str
    applicable_problem_types: tuple[str, ...]
    triggering_findings: tuple[str, ...]
    required_evidence: tuple[str, ...]
    prerequisites: tuple[str, ...]
    hard_constraints: tuple[str, ...]
    expected_benefits: tuple[str, ...]
    potential_risks: tuple[str, ...]
    resource_requirements: str | None  # Yêu cầu nguồn lực (khác với nguồn lực thực tế đã có)
    suggested_owner_role: str
    suggested_actions: tuple[str, ...]
    success_metrics: tuple[str, ...]
    policy_version: str = "exp-alternatives-v1"
    approval_status: ApprovalStatus = ApprovalStatus.EXPERIMENTAL
    requires_formal_approval: bool = True
    resource_availability: ResourceAvailability = ResourceAvailability.UNKNOWN
    resource_evidence: str | None = None


ALTERNATIVE_CATALOG: tuple[AlternativeDefinition, ...] = (
    # --- ACADEMIC ---
    AlternativeDefinition(
        alternative_id="ALT-ACAD-01",
        use_case_id="academic_course_review",
        domain="academic",
        allowed_roles=frozenset({RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}),
        title="Rà soát công tác đánh giá và kiểm tra kết quả theo lớp học phần",
        description="Kiểm tra chênh lệch kết quả giữa các lớp học phần, đề thi và tiến độ nhập điểm.",
        applicable_problem_types=("HIGH_FAILURE_RATE", "LOW_GRADE_COMPLETION"),
        triggering_findings=("ACAD_HIGH_FAILURE_RATE", "ACAD_LOW_GRADE_COMPLETION"),
        required_evidence=("gold.course_performance",),
        prerequisites=("Xác nhận tiến độ nhập điểm của học phần.",),
        hard_constraints=("Không tự động thay đổi điểm sinh viên.",),
        expected_benefits=(
            "Xác định nguyên nhân cục bộ theo lớp học phần mà không gây xáo trộn chương trình.",
        ),
        potential_risks=("Cần thêm dữ liệu cấp lớp học phần chưa có trong Gold v1.",),
        resource_requirements="Nhân lực rà soát của Phòng Đào tạo và Bộ môn (chưa định lượng giờ công).",
        suggested_owner_role="ACADEMIC_MANAGER (gợi ý)",
        suggested_actions=(
            "Yêu cầu bộ môn tổng hợp kết quả theo lớp học phần và phổ điểm thành phần.",
        ),
        success_metrics=("grade_completion_rate", "failure_rate"),
    ),
    AlternativeDefinition(
        alternative_id="ALT-ACAD-02",
        use_case_id="academic_course_review",
        domain="academic",
        allowed_roles=frozenset({RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}),
        title="Tổ chức phụ đạo / hỗ trợ học tập bổ sung cho học phần",
        description="Tổ chức các buổi phụ đạo cho nhóm sinh viên gặp khó khăn khi đủ điều kiện nguồn lực.",
        applicable_problem_types=("HIGH_FAILURE_RATE",),
        triggering_findings=("ACAD_HIGH_FAILURE_RATE",),
        required_evidence=("gold.course_performance", "class_level_breakdown"),
        prerequisites=("Xác nhận phân bổ giảng viên và ngân sách/phòng học.",),
        hard_constraints=("Cần phê duyệt nguồn lực giảng dạy trước khi triển khai.",),
        expected_benefits=("Hỗ trợ sinh viên nắm vững kiến thức cốt lõi.",),
        potential_risks=("Tăng tải giảng dạy nếu chưa kiểm tra định mức giảng viên.",),
        resource_requirements=None,  # Chưa biết nguồn lực -> Feasibility Gate không tự đánh giá đạt
        suggested_owner_role="ACADEMIC_MANAGER (gợi ý)",
        suggested_actions=(
            "Đề xuất kế hoạch phụ đạo kèm nhu cầu giảng viên gửi Ban Giám hiệu phê duyệt.",
        ),
        success_metrics=("pass_rate", "failure_rate"),
    ),
    # --- ADMISSIONS ---
    AlternativeDefinition(
        alternative_id="ALT-ADM-01",
        use_case_id="admissions_review",
        domain="admissions",
        allowed_roles=frozenset({RoleCode.ADMISSIONS_MANAGER, RoleCode.VIEWER}),
        title="Rà soát hồ sơ tồn đọng và xác minh chất lượng dữ liệu tuyển sinh",
        description="Kiểm tra các hồ sơ ở trạng thái PENDING/SUBMITTED và đối chiếu quy trình xét duyệt.",
        applicable_problem_types=("HIGH_PENDING_SHARE",),
        triggering_findings=("ADM_HIGH_PENDING_SHARE",),
        required_evidence=("gold.admissions_summary",),
        prerequisites=("Xác nhận lịch xét tuyển hiện hành của Phòng Tuyển sinh.",),
        hard_constraints=(
            "Không tự động thay đổi trạng thái trúng tuyển hoặc hạ tiêu chí xét tuyển.",
        ),
        expected_benefits=("Giảm tồn đọng hồ sơ trước mốc công bố kết quả.",),
        potential_risks=("Chưa có dữ liệu chỉ tiêu tuyển sinh để đánh giá tỷ lệ lấp đầy.",),
        resource_requirements="Cán bộ xét duyệt Phòng Tuyển sinh.",
        suggested_owner_role="ADMISSIONS_MANAGER (gợi ý)",
        suggested_actions=("Rà soát danh sách hồ sơ tồn đọng theo từng phương thức xét tuyển.",),
        success_metrics=("pending_share_pct",),
    ),
    # --- HR ---
    AlternativeDefinition(
        alternative_id="ALT-HR-01",
        use_case_id="hr_review",
        domain="hr",
        allowed_roles=frozenset({RoleCode.HR_MANAGER, RoleCode.VIEWER}),
        title="Rà soát cơ cấu đội ngũ và kiểm tra phân bổ công việc tổng hợp",
        description="Đối chiếu cơ cấu học vị/học hàm và tình trạng phân công ở mức tổng hợp đơn vị.",
        applicable_problem_types=("HR_STRUCTURE_REVIEW",),
        triggering_findings=(),
        required_evidence=("gold.hr_summary",),
        prerequisites=("Cần bổ sung định mức biên chế để đánh giá thiếu/thừa.",),
        hard_constraints=(
            "Không đánh giá, xếp hạng hoặc đề xuất điều chuyển/loại bỏ cá nhân cụ thể.",
        ),
        expected_benefits=("Tạo cơ sở tổng hợp cho kế hoạch phát triển đội ngũ dài hạn.",),
        potential_risks=("Thiếu định mức biên chế và dữ liệu bằng cấp chi tiết trong Gold.",),
        resource_requirements="Cán bộ Phòng Nhân sự.",
        suggested_owner_role="HR_MANAGER (gợi ý)",
        suggested_actions=("Tổng hợp nhu cầu đào tạo sau đại học theo từng khoa/đơn vị.",),
        success_metrics=("lecturer_degree_distribution",),
    ),
    # --- GOVERNANCE & STAFF ---
    AlternativeDefinition(
        alternative_id="ALT-GOV-01",
        use_case_id="governance_dataset_review",
        domain="governance",
        allowed_roles=frozenset({RoleCode.DATA_ADMIN}),
        title="Rà soát lỗi quarantine, publication blockers và chuẩn hóa contract dữ liệu",
        description="Kiểm tra các dataset bị BLOCKED/FAILED hoặc có bản ghi cách ly và phối hợp Staff khắc phục.",
        applicable_problem_types=("QUARANTINE_PRESENT", "PUBLICATION_BLOCKED"),
        triggering_findings=(
            "GOV_QUARANTINE_PRESENT",
            "GOV_PUBLICATION_BLOCKED_OR_FAILED",
            "GOV_OPEN_DQ_ISSUES",
        ),
        required_evidence=("gov_meta.data_quality_summary",),
        prerequisites=("Xác minh quyền sở hữu dataset và lịch đồng bộ.",),
        hard_constraints=("AI không tự sửa dữ liệu hoặc tự phê duyệt xuất bản.",),
        expected_benefits=("Khôi phục tính liên tục và độ tin cậy của tầng Gold.",),
        potential_risks=("Thiếu metadata severity để xếp thứ tự mức độ nghiêm trọng định lượng.",),
        resource_requirements="Data Admin và Staff phụ trách nguồn dữ liệu.",
        suggested_owner_role="DATA_ADMIN (gợi ý)",
        suggested_actions=(
            "Kiểm tra mã lỗi quarantine/sync và gửi yêu cầu chuẩn hóa nguồn cho Staff.",
        ),
        success_metrics=("published_datasets_count", "quarantined_record_count"),
    ),
    AlternativeDefinition(
        alternative_id="ALT-STAFF-01",
        use_case_id="staff_data_review",
        domain="governance",
        allowed_roles=frozenset(
            {RoleCode.ACADEMIC_STAFF, RoleCode.ADMISSIONS_STAFF, RoleCode.HR_STAFF}
        ),
        title="Xác minh dữ liệu nguồn và chuẩn hóa lại tệp tải lên thuộc phòng ban",
        description="Kiểm tra các mã lỗi chất lượng/quarantine trong phạm vi dataset được cấp quyền.",
        applicable_problem_types=("QUARANTINE_PRESENT", "OPEN_DQ_ISSUES"),
        triggering_findings=("GOV_QUARANTINE_PRESENT", "GOV_OPEN_DQ_ISSUES"),
        required_evidence=("gov_meta.quarantine_summary",),
        prerequisites=("Đối chiếu với biểu mẫu/contract chuẩn của phòng ban.",),
        hard_constraints=(
            "Staff chỉ được xử lý dataset trong đúng phạm vi phòng ban; AI không tự sửa dữ liệu.",
        ),
        expected_benefits=("Giảm bản ghi bị cách ly ở lần tải lên tiếp theo.",),
        potential_risks=("Cần kiểm tra thủ công tệp gốc do AI không đọc raw PII payload.",),
        resource_requirements="Nhân viên phụ trách dữ liệu của phòng ban.",
        suggested_owner_role="Staff phụ trách dataset (gợi ý)",
        suggested_actions=("Tải lại tệp đã chuẩn hóa theo đúng mã lỗi được báo cáo.",),
        success_metrics=("quarantined_record_count",),
    ),
    # --- SYSTEM ---
    AlternativeDefinition(
        alternative_id="ALT-SYS-01",
        use_case_id="system_review",
        domain="system",
        allowed_roles=frozenset({RoleCode.ADMIN}),
        title="Kiểm tra trạng thái worker, hàng đợi job và kết nối cơ sở dữ liệu",
        description="Rà soát worker chậm heartbeat và các Gold job ở trạng thái FAILED/RETRY_WAIT.",
        applicable_problem_types=("STALE_WORKER", "FAILED_JOBS"),
        triggering_findings=("SYS_STALE_WORKER_HEARTBEAT", "SYS_FAILED_PIPELINE_JOBS"),
        required_evidence=("gov_meta.worker_health",),
        prerequisites=("Kiểm tra hạ tầng container và tài nguyên máy chủ.",),
        hard_constraints=("AI không tự restart worker hoặc thay đổi cấu hình hệ thống.",),
        expected_benefits=("Phát hiện sớm nghẽn cổ chai xử lý pipeline.",),
        potential_risks=(
            "Không có raw log chi tiết trong AI boundary (cần Admin kiểm tra trực tiếp trên server).",
        ),
        resource_requirements="System Admin.",
        suggested_owner_role="ADMIN (gợi ý)",
        suggested_actions=("Kiểm tra log container gold-worker và kết nối PostgreSQL/MinIO.",),
        success_metrics=("seconds_since_heartbeat", "failed_jobs_count"),
    ),
    # --- EXECUTIVE ---
    AlternativeDefinition(
        alternative_id="ALT-EXEC-01",
        use_case_id="executive_review",
        domain="executive",
        allowed_roles=frozenset({RoleCode.VIEWER}),
        title="Yêu cầu các phòng ban báo cáo chuyên sâu theo từng lĩnh vực có cảnh báo",
        description="Tổng hợp phương án theo từng domain độc lập; hỗ trợ partial availability, không phụ thuộc cố định một domain duy nhất.",
        applicable_problem_types=("EXECUTIVE_OVERVIEW",),
        triggering_findings=(),
        required_evidence=(),  # Động theo các domain hiện có (hỗ trợ partial domain availability)
        prerequisites=("Xác nhận phạm vi học kỳ và đợt tuyển sinh cần đối chiếu.",),
        hard_constraints=("Không tự gộp điểm WSM giữa các domain có tiêu chí khác nhau.",),
        expected_benefits=(
            "Định hướng kiểm tra có trọng tâm mà không suy diễn liên ngành thiếu căn cứ.",
        ),
        potential_risks=("Một số domain có thể ở trạng thái partial availability.",),
        resource_requirements="Ban Giám hiệu và các Trưởng phòng.",
        suggested_owner_role="VIEWER / Ban Giám hiệu (gợi ý)",
        suggested_actions=("Giao các Trưởng phòng rà soát chi tiết theo từng khuyến nghị domain.",),
        success_metrics=("domain_kpi_follow_up",),
    ),
)


def evaluate_feasibility_detailed(
    alt: AlternativeDefinition,
    *,
    available_evidence_sources: set[str],
    user_roles: frozenset[RoleCode] | None = None,
    hard_constraint_violated: bool = False,
) -> FeasibilityResult:
    """Đánh giá đầy đủ mọi điều kiện khả thi (không dừng ở lỗi đầu tiên)."""
    passed: list[str] = []
    failed: list[str] = []
    unknown: list[str] = []
    reason_codes: list[str] = []
    missing_ev = [e for e in alt.required_evidence if e not in available_evidence_sources]
    req_approvals = ["HUMAN_MANAGER_APPROVAL"] if alt.requires_formal_approval else []
    res_constraints: list[str] = []

    if user_roles is not None:
        if user_roles & alt.allowed_roles:
            passed.append("ROLE_AUTHORIZED")
        else:
            failed.append("ROLE_NOT_AUTHORIZED")
            reason_codes.append("ROLE_NOT_AUTHORIZED")

    if hard_constraint_violated:
        failed.append("HARD_CONSTRAINT_VIOLATED")
        reason_codes.append("HARD_CONSTRAINT_VIOLATED")
    else:
        passed.append("HARD_CONSTRAINTS_OK")

    if missing_ev:
        failed.append("MISSING_REQUIRED_EVIDENCE")
        reason_codes.append("MISSING_REQUIRED_EVIDENCE")
    else:
        passed.append("EVIDENCE_PRESENT")

    if (
        alt.resource_requirements is None
        or alt.resource_availability == ResourceAvailability.UNKNOWN
    ):
        unknown.append("RESOURCE_AVAILABILITY_UNKNOWN")
        res_constraints.append("Nguồn lực thực tế chưa được xác minh.")
        if alt.resource_requirements is None:
            reason_codes.append("UNKNOWN_RESOURCE_AVAILABILITY")
    elif alt.resource_availability == ResourceAvailability.KNOWN_UNAVAILABLE:
        failed.append("RESOURCE_UNAVAILABLE")
        res_constraints.append("Nguồn lực bắt buộc hiện không sẵn có.")
        reason_codes.append("RESOURCE_UNAVAILABLE")
    else:
        passed.append("RESOURCE_AVAILABLE")

    if (
        "ROLE_NOT_AUTHORIZED" in failed
        or "HARD_CONSTRAINT_VIOLATED" in failed
        or "RESOURCE_UNAVAILABLE" in failed
    ):
        overall = FeasibilityStatus.INFEASIBLE
    elif missing_ev:
        overall = FeasibilityStatus.INSUFFICIENT_EVIDENCE
    elif alt.resource_requirements is None:
        overall = FeasibilityStatus.CONDITIONAL
    elif alt.requires_formal_approval:
        reason_codes.append("REQUIRES_HUMAN_APPROVAL")
        overall = FeasibilityStatus.REQUIRES_APPROVAL
    else:
        reason_codes.append("ALL_CHECKS_PASSED")
        overall = FeasibilityStatus.FEASIBLE

    return FeasibilityResult(
        alternative_id=alt.alternative_id,
        overall_status=overall,
        passed_checks=passed,
        failed_checks=failed,
        unknown_checks=unknown,
        missing_evidence=missing_ev,
        required_approvals=req_approvals,
        resource_constraints=res_constraints,
        reason_codes=reason_codes,
    )


def evaluate_feasibility(
    alt: AlternativeDefinition,
    *,
    available_evidence_sources: set[str],
    user_roles: frozenset[RoleCode] | None = None,
    hard_constraint_violated: bool = False,
) -> tuple[FeasibilityStatus, list[str], list[str]]:
    """Deterministic Feasibility Gate (tương thích ngược Phase 7.2)."""
    detailed = evaluate_feasibility_detailed(
        alt,
        available_evidence_sources=available_evidence_sources,
        user_roles=user_roles,
        hard_constraint_violated=hard_constraint_violated,
    )
    return detailed.overall_status, detailed.reason_codes, detailed.missing_evidence


def evaluate_alternatives_quantitative(
    *,
    policy: AlternativeEvaluationPolicy,
    feasible_alternative_ids: list[str],
    decision_matrix: dict[str, list[CriterionValue]],
) -> QuantitativeAlternativeSelectionResult:
    """Quantitative Alternative Selection bằng WSM + TOPSIS + Sensitivity Analysis.

    Chỉ xếp hạng khi có >= 2 phương án khả thi, đủ giá trị cho mọi tiêu chí và trọng số hợp lệ.
    Nếu thiếu dữ liệu -> trả NOT_EVALUATED / INSUFFICIENT_DATA (không tạo điểm giả).
    """
    limitations = [
        f"Chính sách đánh giá phương án '{policy.policy_version}' có trạng thái {policy.approval_status.value}.",
        "Điểm WSM/TOPSIS là điểm ưu tiên tương đối, KHÔNG phải xác suất thành công.",
    ]
    if len(feasible_alternative_ids) < 2:
        limitations.append("Cần ít nhất 2 phương án khả thi để thực hiện xếp hạng định lượng.")
        return QuantitativeAlternativeSelectionResult(
            status="NOT_EVALUATED",
            policy_version=policy.policy_version,
            approval_status=policy.approval_status,
            excluded_alternatives=list(feasible_alternative_ids),
            limitations=limitations,
        )

    criterion_keys = [c.metric_key for c in policy.criteria]
    candidates: list[dict[str, Any]] = []
    excluded: list[str] = []
    has_expert = False
    has_scenario = False

    for alt_id in feasible_alternative_ids:
        vals = {cv.criterion_id: cv for cv in decision_matrix.get(alt_id, [])}
        row: dict[str, Any] = {"alternative_id": alt_id}
        missing = False
        for key in criterion_keys:
            cv = vals.get(key)
            if cv is None or cv.value is None:
                missing = True
                break
            if cv.value_source == ValueSource.EXPERT_INPUT:
                has_expert = True
            if cv.value_source == ValueSource.SCENARIO_ASSUMPTION:
                has_scenario = True
            row[key] = cv.value
        if missing:
            excluded.append(alt_id)
        else:
            candidates.append(row)

    if len(candidates) < 2:
        limitations.append(
            "Ma trận quyết định thiếu dữ liệu định lượng cho ít nhất 2 phương án; chuyển sang đánh giá định tính."
        )
        return QuantitativeAlternativeSelectionResult(
            status="INSUFFICIENT_DATA",
            policy_version=policy.policy_version,
            approval_status=policy.approval_status,
            excluded_alternatives=excluded,
            contains_expert_input=has_expert,
            contains_scenario_assumption=has_scenario,
            limitations=limitations,
        )

    wsm_ranked, _ = score_and_rank_wsm(
        candidates, id_field="alternative_id", criteria=policy.criteria
    )
    topsis_ranked, _ = score_and_rank_topsis(
        candidates, id_field="alternative_id", criteria=policy.criteria
    )
    cmp = compare_wsm_and_topsis(
        candidates, id_field="alternative_id", criteria=policy.criteria, top_k=2
    )
    sens = run_weight_sensitivity(
        candidates, id_field="alternative_id", criteria=policy.criteria, delta=0.10
    )

    if has_expert:
        limitations.append("Ma trận đánh giá có sử dụng điểm đầu vào từ chuyên gia (EXPERT_INPUT).")
    if has_scenario:
        limitations.append("Ma trận đánh giá có sử dụng giá trị giả định (SCENARIO_ASSUMPTION).")

    return QuantitativeAlternativeSelectionResult(
        status="EVALUATED",
        policy_version=policy.policy_version,
        approval_status=policy.approval_status,
        wsm_ranking=wsm_ranked,
        topsis_ranking=topsis_ranked,
        wsm_vs_topsis=cmp,
        sensitivity=sens,
        excluded_alternatives=excluded,
        contains_expert_input=has_expert,
        contains_scenario_assumption=has_scenario,
        limitations=limitations,
    )


def generate_and_evaluate_alternatives(
    *,
    use_case_id: str,
    available_evidence_sources: set[str],
    triggered_rule_ids: set[str],
    user_roles: frozenset[RoleCode] | None = None,
) -> list[AlternativeSolution]:
    """Sinh và đánh giá định tính các phương án phù hợp với use case và bằng chứng hiện có."""
    matched = [
        alt
        for alt in ALTERNATIVE_CATALOG
        if alt.use_case_id == use_case_id
        or (
            use_case_id == "academic_course_failure_diagnosis"
            and alt.use_case_id == "academic_course_review"
        )
    ]
    results: list[AlternativeSolution] = []
    for alt in matched:
        # Nếu phương án có triggering_findings cụ thể và có rule đã kích hoạt nhưng không khớp -> bỏ qua
        if (
            alt.triggering_findings
            and triggered_rule_ids
            and not (set(alt.triggering_findings) & triggered_rule_ids)
        ):
            continue
        status, reasons, missing_ev = evaluate_feasibility(
            alt,
            available_evidence_sources=available_evidence_sources,
            user_roles=user_roles,
        )
        results.append(
            AlternativeSolution(
                alternative_id=alt.alternative_id,
                title=alt.title,
                description=alt.description,
                pros=list(alt.expected_benefits),
                cons=[f"Yêu cầu điều kiện: {p}" for p in alt.prerequisites],
                preconditions=list(alt.prerequisites),
                potential_risks=list(alt.potential_risks),
                missing_evidence=missing_ev,
                feasibility_status=status,
                reason_codes=reasons,
                suggested_owner_role=alt.suggested_owner_role,
                policy_version=alt.policy_version,
                approval_status=alt.approval_status,
            )
        )
    return results
