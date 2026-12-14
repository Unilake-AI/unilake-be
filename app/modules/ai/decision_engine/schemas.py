"""Typed schemas cho Shared AI Decision Engine."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DecisionGateStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    STALE_DATA = "STALE_DATA"
    UNSUPPORTED_USE_CASE = "UNSUPPORTED_USE_CASE"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    FORBIDDEN = "FORBIDDEN"


class CriterionDirection(StrEnum):
    BENEFIT = (
        "BENEFIT"  # Giá trị cao hơn -> điểm ưu tiên cao hơn (vd: failure_rate để ưu tiên rà soát)
    )
    COST = "COST"  # Giá trị thấp hơn -> điểm ưu tiên cao hơn


class NormalizationMethod(StrEnum):
    MIN_MAX = "MIN_MAX"
    MAX_RATIO = "MAX_RATIO"


class CriterionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_key: str
    weight: float = Field(gt=0.0, le=1.0)
    direction: CriterionDirection = CriterionDirection.BENEFIT
    normalization: NormalizationMethod = NormalizationMethod.MIN_MAX


class TriggeredRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    domain: str
    severity: str  # HIGH | MEDIUM | LOW | INFO
    explanation: str
    recommended_action: str
    policy_version: str
    evidence_references: list[str] = Field(default_factory=list)


class ScoredCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_id: str
    rank: int
    priority_score: float  # Điểm ưu tiên WSM [0, 1], KHÔNG phải xác suất rủi ro
    criteria_contributions: dict[str, float]
    raw_metrics: dict[str, Any]


class SensitivityCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    perturbed_metric: str
    delta: float
    top_candidate_changed: bool
    rank_order_changed: bool
    new_top_target_id: str | None = None


class RecommendationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recommendation_id: str
    use_case_id: str
    domain: str
    target_object: dict[str, Any]
    finding: str
    priority_score: float | None = None
    rank: int | None = None
    triggered_rules: list[TriggeredRule] = Field(default_factory=list)
    criteria_contributions: dict[str, float] = Field(default_factory=dict)
    recommended_actions: list[str] = Field(default_factory=list)
    evidence_references: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    policy_version: str
    requires_human_review: bool = True


# --- Phase 7.1: Typed Decision-First Response Models ---


class DecisionStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    PARTIAL_AVAILABILITY = "PARTIAL_AVAILABILITY"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    FORBIDDEN = "FORBIDDEN"
    UNSUPPORTED_USE_CASE = "UNSUPPORTED_USE_CASE"


class RecommendationLevel(StrEnum):
    LEVEL_1_RULE_BASED = "LEVEL_1_RULE_BASED"
    LEVEL_2_QUALITATIVE = "LEVEL_2_QUALITATIVE"
    LEVEL_3_QUANTITATIVE = "LEVEL_3_QUANTITATIVE"


class PriorityLevel(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNKNOWN = "UNKNOWN"


class EvidenceStrength(StrEnum):
    STRONG = "STRONG"
    MODERATE = "MODERATE"
    WEAK = "WEAK"
    INSUFFICIENT = "INSUFFICIENT"


class FeasibilityStatus(StrEnum):
    FEASIBLE = "FEASIBLE"
    CONDITIONAL = "CONDITIONAL"
    INFEASIBLE = "INFEASIBLE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    REQUIRES_APPROVAL = "REQUIRES_APPROVAL"


class ApprovalStatus(StrEnum):
    EXPERIMENTAL = "EXPERIMENTAL"
    EXPERT_APPROVED = "EXPERT_APPROVED"
    APPROVED_PRODUCTION = "APPROVED_PRODUCTION"


class ResourceAvailability(StrEnum):
    KNOWN_AVAILABLE = "KNOWN_AVAILABLE"
    KNOWN_UNAVAILABLE = "KNOWN_UNAVAILABLE"
    UNKNOWN = "UNKNOWN"


class ValueSource(StrEnum):
    OBSERVED_DATA = "OBSERVED_DATA"
    COMPUTED_METRIC = "COMPUTED_METRIC"
    EXPERT_INPUT = "EXPERT_INPUT"
    APPROVED_POLICY = "APPROVED_POLICY"
    SCENARIO_ASSUMPTION = "SCENARIO_ASSUMPTION"


class FeasibilityResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alternative_id: str
    overall_status: FeasibilityStatus
    passed_checks: list[str] = Field(default_factory=list)
    failed_checks: list[str] = Field(default_factory=list)
    unknown_checks: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    required_approvals: list[str] = Field(default_factory=list)
    resource_constraints: list[str] = Field(default_factory=list)
    reason_codes: list[str] = Field(default_factory=list)


class CriterionValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criterion_id: str
    value: float | None
    value_source: ValueSource
    evidence_references: list[str] = Field(default_factory=list)


class AlternativeEvaluationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_version: str
    approval_status: ApprovalStatus = ApprovalStatus.EXPERIMENTAL
    criteria: list[CriterionSpec]
    value_sources_allowed: list[ValueSource] = Field(
        default_factory=lambda: [
            ValueSource.OBSERVED_DATA,
            ValueSource.COMPUTED_METRIC,
            ValueSource.EXPERT_INPUT,
            ValueSource.APPROVED_POLICY,
        ]
    )


class QuantitativeAlternativeSelectionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str  # EVALUATED | NOT_EVALUATED | INSUFFICIENT_DATA
    policy_version: str
    approval_status: ApprovalStatus
    wsm_ranking: list[ScoredCandidate] = Field(default_factory=list)
    topsis_ranking: list[ScoredCandidate] = Field(default_factory=list)
    wsm_vs_topsis: dict[str, Any] = Field(default_factory=dict)
    sensitivity: list[SensitivityCheck] = Field(default_factory=list)
    excluded_alternatives: list[str] = Field(default_factory=list)
    contains_expert_input: bool = False
    contains_scenario_assumption: bool = False
    limitations: list[str] = Field(default_factory=list)


class DecisionMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_id: str  # Transient result ID (không phải persisted decision_id)
    use_case_id: str
    domain: str
    policy_version: str
    recommendation_level: RecommendationLevel
    persisted: bool = False


class ProblemIdentification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    affected_targets: list[str] = Field(default_factory=list)
    problem_priority: PriorityLevel = PriorityLevel.UNKNOWN
    decision_urgency: PriorityLevel = PriorityLevel.UNKNOWN
    triggered_rule_ids: list[str] = Field(default_factory=list)


class BusinessImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_description: str
    quantified_metrics: dict[str, Any] = Field(default_factory=dict)
    impact_known: bool = False


class SupportingEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    source_type: str  # BUSINESS_GOLD | GOVERNANCE_METADATA | SYSTEM_METRICS
    dataset_or_view: str
    snapshot_or_run_id: str | None = None
    observed_fact: str


class DiagnosticFindingSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observed_facts: list[str] = Field(default_factory=list)
    comparative_findings: list[str] = Field(default_factory=list)
    associated_factors: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)


class AlternativeSolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alternative_id: str
    title: str
    description: str = ""
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    potential_risks: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    feasibility_status: FeasibilityStatus = FeasibilityStatus.CONDITIONAL
    reason_codes: list[str] = Field(default_factory=list)
    suggested_owner_role: str = ""
    policy_version: str = "exp-alternatives-v1"
    approval_status: ApprovalStatus = ApprovalStatus.EXPERIMENTAL


class AlternativeEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str  # NONE | WSM | TOPSIS
    evaluated: bool = False
    note: str = "Chưa đủ dữ liệu định lượng để xếp hạng phương án."


class RecommendedSolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    level: RecommendationLevel
    summary: str


class RecommendationRationale(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observed_basis: list[str] = Field(default_factory=list)
    computed_basis: list[str] = Field(default_factory=list)
    rule_basis: list[str] = Field(default_factory=list)


class ActionPlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str
    action_description: str
    suggested_owner_role: str  # Gắn nhãn gợi ý (suggestion), không giả định đã giao việc
    owner_is_suggestion: bool = True
    prerequisites: list[str] = Field(default_factory=list)
    timeline_hint: str  # Gợi ý (suggestion)
    timeline_is_suggestion: bool = True
    required_resources: str | None = None
    success_metrics: list[str] = Field(default_factory=list)
    evidence_references: list[str] = Field(default_factory=list)
    requires_approval: bool = True


class SuccessMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric_id: str
    metric_name: str
    definition: str
    unit: str
    baseline_value: float | int | None = None
    target_value: float | int | None = None  # Không tự tạo target nếu chưa được xác nhận
    evaluation_period: str
    data_source: str
    comparability_constraints: list[str] = Field(default_factory=list)


class DecisionUncertainty(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_strength: EvidenceStrength
    problem_evidence_strength: EvidenceStrength = EvidenceStrength.INSUFFICIENT
    diagnostic_evidence_strength: EvidenceStrength = EvidenceStrength.INSUFFICIENT
    solution_evidence_strength: EvidenceStrength = EvidenceStrength.INSUFFICIENT
    missing_data_notes: list[str] = Field(default_factory=list)
    sensitivity_warning: bool = False


class DecisionSupportResult(BaseModel):
    """Unified Decision-First Response Contract (Phase 7.1)."""

    model_config = ConfigDict(extra="forbid")

    metadata: DecisionMetadata
    status: DecisionStatus
    executive_summary: str
    decision_question: str
    problem_identification: ProblemIdentification
    business_impact: BusinessImpact
    supporting_evidence: list[SupportingEvidence] = Field(default_factory=list)
    diagnostic_findings: DiagnosticFindingSummary | None = None
    alternative_solutions: list[AlternativeSolution] = Field(default_factory=list)
    alternative_evaluation: AlternativeEvaluation
    recommended_solution: RecommendedSolution | None = None
    recommendation_rationale: RecommendationRationale
    action_plan: list[ActionPlanItem] = Field(default_factory=list)
    success_metrics: list[SuccessMetric] = Field(default_factory=list)
    evidence_strength: EvidenceStrength
    uncertainty: DecisionUncertainty
    assumptions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    requires_human_review: bool = True
