"""Recommendation Builder cho Shared Decision Engine.

Mọi khuyến nghị luôn có `requires_human_review = True` — AI không tự thực hiện quyết định
hay thay đổi dữ liệu hệ thống.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from app.modules.ai.decision_engine.schemas import (
    RecommendationItem,
    ScoredCandidate,
    TriggeredRule,
)


def build_recommendation(
    *,
    use_case_id: str,
    domain: str,
    target_object: dict[str, Any],
    finding: str,
    policy_version: str,
    triggered_rules: list[TriggeredRule],
    evidence_references: list[str],
    limitations: list[str],
    scored: ScoredCandidate | None = None,
) -> RecommendationItem:
    """Đóng gói một RecommendationItem chuẩn có bằng chứng và giới hạn."""
    actions = list(dict.fromkeys(r.recommended_action for r in triggered_rules))
    if not actions:
        actions = ["Tiếp tục theo dõi định kỳ theo chu kỳ xuất bản dữ liệu."]

    return RecommendationItem(
        recommendation_id=str(uuid4()),
        use_case_id=use_case_id,
        domain=domain,
        target_object=target_object,
        finding=finding,
        priority_score=scored.priority_score if scored else None,
        rank=scored.rank if scored else None,
        triggered_rules=triggered_rules,
        criteria_contributions=scored.criteria_contributions if scored else {},
        recommended_actions=actions,
        evidence_references=evidence_references,
        limitations=limitations,
        policy_version=policy_version,
        requires_human_review=True,
    )


_USE_CASE_QUESTIONS: dict[str, tuple[str, str, str]] = {
    # tool_name -> (use_case_id, domain, decision_question)
    "recommend_course_review": (
        "academic_course_review",
        "academic",
        "Những học phần nào cần được ưu tiên rà soát trong học kỳ này?",
    ),
    "diagnose_course_failure": (
        "academic_course_failure_diagnosis",
        "academic",
        "Những yếu tố nào liên quan đến tỷ lệ không đạt của học phần này và cần kiểm tra thêm gì?",
    ),
    "recommend_admissions_review": (
        "admissions_review",
        "admissions",
        "Tình trạng xử lý hồ sơ tuyển sinh hiện tại có điểm nghẽn nào cần rà soát?",
    ),
    "recommend_hr_review": (
        "hr_review",
        "hr",
        "Cơ cấu nhân sự và giảng viên hiện tại có điểm nào cần Phòng Nhân sự lưu ý?",
    ),
    "recommend_executive_review": (
        "executive_review",
        "executive",
        "Những vấn đề trọng tâm nào ở các lĩnh vực Đào tạo, Tuyển sinh, Nhân sự cần Hiệu trưởng quan tâm?",
    ),
    "recommend_dataset_review": (
        "governance_dataset_review",
        "governance",
        "Những dataset nào đang gặp lỗi chất lượng, quarantine hoặc chặn xuất bản cần Data Admin ưu tiên xử lý?",
    ),
    "recommend_staff_data_review": (
        "staff_data_review",
        "governance",
        "Những dataset nào thuộc phòng ban đang có lỗi cần nhân viên rà soát và chuẩn hóa lại?",
    ),
    "recommend_system_review": (
        "system_review",
        "system",
        "Hệ thống pipeline và worker hiện có sự cố kỹ thuật nào cần System Admin can thiệp?",
    ),
}

_SUGGESTED_OWNER_BY_DOMAIN: dict[str, str] = {
    "academic": "ACADEMIC_MANAGER (gợi ý)",
    "admissions": "ADMISSIONS_MANAGER (gợi ý)",
    "hr": "HR_MANAGER (gợi ý)",
    "executive": "VIEWER / Ban Giám hiệu (gợi ý)",
    "governance": "DATA_ADMIN / Staff phụ trách dataset (gợi ý)",
    "system": "ADMIN (gợi ý)",
}


def compute_evidence_strength(
    *,
    evidence_count: int,
    has_missing_evidence: bool,
    has_freshness_warning: bool,
) -> Any:
    """Tính độ mạnh bằng chứng xác định từ Data Sufficiency (không dựa vào cảm nhận LLM)."""
    from app.modules.ai.decision_engine.schemas import EvidenceStrength

    if evidence_count == 0:
        return EvidenceStrength.INSUFFICIENT
    if has_freshness_warning:
        return EvidenceStrength.WEAK
    if has_missing_evidence:
        return EvidenceStrength.MODERATE
    return EvidenceStrength.STRONG


def compose_decision_support(
    *,
    tool_name: str,
    source_status: str,
    data: list[dict[str, Any]],
    evidence: list[Any],
    limitations: list[str],
) -> Any | None:
    """DecisionSupportComposer: tổng hợp kết quả Decision-First chuẩn hóa cho 7 use cases + chẩn đoán."""
    from app.modules.ai.decision_engine.schemas import (
        ActionPlanItem,
        AlternativeEvaluation,
        BusinessImpact,
        DecisionMetadata,
        DecisionStatus,
        DecisionSupportResult,
        DecisionUncertainty,
        DiagnosticFindingSummary,
        PriorityLevel,
        ProblemIdentification,
        RecommendationLevel,
        RecommendationRationale,
        RecommendedSolution,
        SuccessMetric,
        SupportingEvidence,
    )

    meta_info = _USE_CASE_QUESTIONS.get(tool_name)
    if meta_info is None:
        return None
    use_case_id, domain, question = meta_info

    # Chuyển đổi SupportingEvidence xác định từ evidence thực tế
    sup_evidence: list[SupportingEvidence] = []
    ev_ids: list[str] = []
    for ev in evidence:
        eid = str(getattr(ev, "evidence_id", ""))
        if eid:
            ev_ids.append(eid)
        src_type = str(getattr(ev, "source_type", "BUSINESS_GOLD"))
        ds_or_view = str(getattr(ev, "dataset_key", None) or getattr(ev, "view_key", "unknown"))
        snap = (
            getattr(ev, "gold_snapshot_id", None)
            or getattr(ev, "cleaning_run_id", None)
            or getattr(ev, "job_id", None)
        )
        val = getattr(ev, "metric_value", None)
        sup_evidence.append(
            SupportingEvidence(
                evidence_id=eid or str(uuid4()),
                source_type=src_type,
                dataset_or_view=ds_or_view,
                snapshot_or_run_id=str(snap) if snap else None,
                observed_fact=f"Nguồn {ds_or_view} ghi nhận giá trị định lượng={val}.",
            )
        )

    # Thu thập findings, rules, actions và diagnostic summary
    findings: list[str] = []
    rule_ids: list[str] = []
    severities: set[str] = set()
    actions_raw: list[str] = []
    affected: list[str] = []
    policy_version = f"exp-{use_case_id}-v1"
    diag_summary: DiagnosticFindingSummary | None = None
    partial_domains = False

    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("policy_version"):
            policy_version = str(item["policy_version"])
        if item.get("finding"):
            findings.append(str(item["finding"]))
        if item.get("target_object"):
            affected.append(str(item["target_object"]))
        for r in item.get("triggered_rules") or []:
            if isinstance(r, dict):
                if r.get("rule_id"):
                    rule_ids.append(str(r["rule_id"]))
                if r.get("severity"):
                    severities.add(str(r["severity"]).upper())
        for act in item.get("recommended_actions") or []:
            if act not in actions_raw:
                actions_raw.append(str(act))
        # Executive review sections
        if "recommendations" in item and "domain" in item:
            if item.get("availability_status") != "AVAILABLE":
                partial_domains = True
            for sub in item.get("recommendations") or []:
                if isinstance(sub, dict) and sub.get("finding"):
                    findings.append(f"[{item['domain']}] {sub['finding']}")
        # Diagnostic output
        if "observed_facts" in item and "missing_evidence" in item:
            diag_summary = DiagnosticFindingSummary(
                observed_facts=list(item.get("observed_facts") or []),
                comparative_findings=list(item.get("comparative_findings") or []),
                associated_factors=list(item.get("associated_factors") or []),
                missing_evidence=list(item.get("missing_evidence") or []),
            )
            findings.extend(list(item.get("observed_facts") or [])[:2])

    # Xác định Priority & Urgency có căn cứ (thiếu căn cứ -> UNKNOWN)
    if "HIGH" in severities:
        priority = PriorityLevel.HIGH
    elif "MEDIUM" in severities:
        priority = PriorityLevel.MEDIUM
    elif "LOW" in severities:
        priority = PriorityLevel.LOW
    else:
        priority = PriorityLevel.UNKNOWN

    # Urgency Policy (Phase 7.2): KHÔNG mặc định mọi publication failure hay stale worker là HIGH
    # khi chưa có xác nhận deadline nghiệp vụ hoặc mức độ ảnh hưởng dependency.
    urgency = PriorityLevel.UNKNOWN

    # Trạng thái DecisionStatus
    # Đủ dữ liệu nhưng không có mục nào cần xử lý là một kết luận, không phải thiếu dữ liệu.
    no_issue = not data and source_status in ("AVAILABLE", "STALE_DATA")
    if source_status in ("NO_PUBLISHED_DATA", "NO_MATCHING_DATA", "SOURCE_UNAVAILABLE") or (
        not data and not no_issue
    ):
        dec_status = DecisionStatus.INSUFFICIENT_DATA
    elif partial_domains:
        dec_status = DecisionStatus.PARTIAL_AVAILABILITY
    else:
        dec_status = DecisionStatus.AVAILABLE

    # Tách biệt 3 loại Evidence Strength (Problem vs Diagnostic vs Solution)
    from app.modules.ai.decision_engine.alternatives import generate_and_evaluate_alternatives
    from app.modules.ai.decision_engine.schemas import EvidenceStrength, FeasibilityStatus

    has_missing_diag = bool(diag_summary and diag_summary.missing_evidence)
    has_stale = source_status == "STALE_DATA"
    problem_ev_strength = compute_evidence_strength(
        evidence_count=len(sup_evidence),
        has_missing_evidence=partial_domains,
        has_freshness_warning=has_stale,
    )
    diagnostic_ev_strength = (
        compute_evidence_strength(
            evidence_count=len(sup_evidence),
            has_missing_evidence=has_missing_diag,
            has_freshness_warning=has_stale,
        )
        if diag_summary is not None
        else EvidenceStrength.INSUFFICIENT
    )

    available_sources = {e.dataset_or_view for e in sup_evidence}
    alternatives = (
        []
        if no_issue
        else generate_and_evaluate_alternatives(
            use_case_id=use_case_id,
            available_evidence_sources=available_sources,
            triggered_rule_ids=set(rule_ids),
        )
    )
    feasible_alts = [
        a
        for a in alternatives
        if a.feasibility_status in (FeasibilityStatus.FEASIBLE, FeasibilityStatus.REQUIRES_APPROVAL)
    ]
    solution_ev_strength = (
        EvidenceStrength.MODERATE
        if feasible_alts
        else (EvidenceStrength.WEAK if alternatives else EvidenceStrength.INSUFFICIENT)
    )
    ev_strength = problem_ev_strength
    rec_level = (
        RecommendationLevel.LEVEL_2_QUALITATIVE
        if alternatives
        else RecommendationLevel.LEVEL_1_RULE_BASED
    )

    owner_hint = _SUGGESTED_OWNER_BY_DOMAIN.get(domain, "Quản lý phụ trách (gợi ý)")
    action_plan = [
        ActionPlanItem(
            action_id=f"ACT-{idx}",
            action_description=act,
            suggested_owner_role=owner_hint,
            owner_is_suggestion=True,
            prerequisites=["Xác nhận số liệu thực tế với đơn vị liên quan trước khi triển khai."],
            timeline_hint="Trong chu kỳ rà soát gần nhất (gợi ý)",
            timeline_is_suggestion=True,
            required_resources=None,
            success_metrics=[f"KPI-{domain}-01"],
            evidence_references=ev_ids[:5],
            requires_approval=True,
        )
        for idx, act in enumerate(actions_raw[:5], start=1)
    ]

    success_metrics = [
        SuccessMetric(
            metric_id=f"KPI-{domain}-01",
            metric_name=f"Chỉ số theo dõi sau rà soát ({domain})",
            definition="So sánh chỉ số nghiệp vụ/quản trị ở chu kỳ xuất bản Gold/Governance tiếp theo.",
            unit="tùy theo chỉ số gốc",
            baseline_value=None,
            target_value=None,  # Không tự tạo target khi chưa được nhà trường phê duyệt
            evaluation_period="Chu kỳ học kỳ / đợt xuất bản tiếp theo",
            data_source="gold.* / gov_meta.*",
            comparability_constraints=[
                "Không đồng nhất việc giảm tỷ lệ không đạt với cải thiện chất lượng đào tạo nếu chưa đối chiếu chuẩn đầu ra.",
                "Không tự tạo mục tiêu định lượng (target_value) khi chưa có quyết định phê duyệt chính thức.",
            ],
        )
    ]

    rec_solution = (
        RecommendedSolution(
            title=feasible_alts[0].title
            if feasible_alts
            else f"Thực hiện rà soát ưu tiên theo quy tắc ({use_case_id})",
            level=rec_level,
            summary=findings[0]
            if findings
            else "Thực hiện kiểm tra định kỳ theo bằng chứng hiện có.",
        )
        if dec_status in (DecisionStatus.AVAILABLE, DecisionStatus.PARTIAL_AVAILABILITY)
        and not no_issue
        else None
    )
    no_issue_text = "Không phát hiện vấn đề nào cần xử lý trên dữ liệu đã công bố."
    missing_text = "Chưa đủ dữ liệu đã xuất bản để đưa ra khuyến nghị hành động cụ thể."

    return DecisionSupportResult(
        metadata=DecisionMetadata(
            result_id=str(uuid4()),
            use_case_id=use_case_id,
            domain=domain,
            policy_version=policy_version,
            recommendation_level=rec_level,
            persisted=False,
        ),
        status=dec_status,
        executive_summary=(
            findings[0] if findings else (no_issue_text if no_issue else missing_text)
        ),
        decision_question=question,
        problem_identification=ProblemIdentification(
            summary=findings[0]
            if findings
            else (no_issue_text if no_issue else "Chưa xác định vấn đề đủ căn cứ dữ liệu."),
            affected_targets=affected[:5],
            problem_priority=priority,
            decision_urgency=urgency,
            triggered_rule_ids=sorted(set(rule_ids)),
        ),
        business_impact=BusinessImpact(
            scope_description=f"Phạm vi phân tích thuộc domain '{domain}' trên {len(data)} mục kết quả.",
            quantified_metrics={
                "result_items_count": len(data),
                "evidence_count": len(sup_evidence),
            },
            impact_known=bool(sup_evidence),
        ),
        supporting_evidence=sup_evidence,
        diagnostic_findings=diag_summary,
        alternative_solutions=alternatives,
        alternative_evaluation=AlternativeEvaluation(
            method="NONE",
            evaluated=False,
            note="Phase 7.2 đánh giá định tính và kiểm tra Feasibility Gate; chưa xếp hạng định lượng WSM/TOPSIS cho phương án.",
        ),
        recommended_solution=rec_solution,
        recommendation_rationale=RecommendationRationale(
            observed_basis=[e.observed_fact for e in sup_evidence[:3]],
            computed_basis=findings[:3],
            rule_basis=sorted(set(rule_ids)),
        ),
        action_plan=action_plan,
        success_metrics=success_metrics,
        evidence_strength=ev_strength,
        uncertainty=DecisionUncertainty(
            evidence_strength=ev_strength,
            problem_evidence_strength=problem_ev_strength,
            diagnostic_evidence_strength=diagnostic_ev_strength,
            solution_evidence_strength=solution_ev_strength,
            missing_data_notes=list(diag_summary.missing_evidence) if diag_summary else [],
            sensitivity_warning=any("độ nhạy" in lim for lim in limitations),
        ),
        assumptions=[
            f"Các ngưỡng đánh giá và trọng số thuộc chính sách thử nghiệm ({policy_version}), chưa phải quy định chính thức."
        ],
        limitations=list(limitations),
        requires_human_review=True,
    )
