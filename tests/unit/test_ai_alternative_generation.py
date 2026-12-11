"""Unit & security tests for Phase 7.2 Alternative Generation, Feasibility Gate & Evidence Strength."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.roles import RoleCode
from app.modules.ai.decision_engine.alternatives import (
    ALTERNATIVE_CATALOG,
    evaluate_feasibility,
    generate_and_evaluate_alternatives,
)
from app.modules.ai.decision_engine.recommendation import compose_decision_support
from app.modules.ai.decision_engine.schemas import (
    ApprovalStatus,
    EvidenceStrength,
    FeasibilityStatus,
    PriorityLevel,
)
from app.modules.ai.gold_access.evidence import EvidenceItem


def test_feasibility_gate_hard_constraints_roles_missing_evidence_and_unknown_resources() -> None:
    alt_acad_1 = next(a for a in ALTERNATIVE_CATALOG if a.alternative_id == "ALT-ACAD-01")
    alt_acad_2 = next(a for a in ALTERNATIVE_CATALOG if a.alternative_id == "ALT-ACAD-02")

    # 1. Unauthorized role -> INFEASIBLE
    st, reasons, _ = evaluate_feasibility(
        alt_acad_1,
        available_evidence_sources={"gold.course_performance"},
        user_roles=frozenset({RoleCode.HR_MANAGER}),
    )
    assert st == FeasibilityStatus.INFEASIBLE
    assert "ROLE_NOT_AUTHORIZED" in reasons

    # 2. Hard constraint violated -> INFEASIBLE
    st2, reasons2, _ = evaluate_feasibility(
        alt_acad_1,
        available_evidence_sources={"gold.course_performance"},
        user_roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
        hard_constraint_violated=True,
    )
    assert st2 == FeasibilityStatus.INFEASIBLE
    assert "HARD_CONSTRAINT_VIOLATED" in reasons2

    # 3. Missing required evidence (class_level_breakdown) -> INSUFFICIENT_EVIDENCE
    st3, reasons3, missing3 = evaluate_feasibility(
        alt_acad_2,
        available_evidence_sources={"gold.course_performance"},
        user_roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
    )
    assert st3 == FeasibilityStatus.INSUFFICIENT_EVIDENCE
    assert "class_level_breakdown" in missing3

    # 4. Unknown resource_requirements -> CONDITIONAL (never auto-assumed FEASIBLE)
    st4, reasons4, _ = evaluate_feasibility(
        alt_acad_2,
        available_evidence_sources={"gold.course_performance", "class_level_breakdown"},
        user_roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
    )
    assert st4 == FeasibilityStatus.CONDITIONAL
    assert "UNKNOWN_RESOURCE_AVAILABILITY" in reasons4

    # 5. Valid evidence + known resources + requires_formal_approval -> REQUIRES_APPROVAL
    st5, reasons5, _ = evaluate_feasibility(
        alt_acad_1,
        available_evidence_sources={"gold.course_performance"},
        user_roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
    )
    assert st5 == FeasibilityStatus.REQUIRES_APPROVAL
    assert "REQUIRES_HUMAN_APPROVAL" in reasons5


@pytest.mark.parametrize(
    "use_case_id",
    [
        "academic_course_review",
        "admissions_review",
        "hr_review",
        "executive_review",
        "governance_dataset_review",
        "staff_data_review",
        "system_review",
    ],
)
def test_alternative_generation_covers_all_seven_use_cases_as_experimental(use_case_id: str) -> None:
    alts = generate_and_evaluate_alternatives(
        use_case_id=use_case_id,
        available_evidence_sources=set(),
        triggered_rule_ids=set(),
    )
    assert len(alts) >= 1
    assert all(a.approval_status == ApprovalStatus.EXPERIMENTAL for a in alts)


def test_evidence_strength_separation_and_urgency_not_auto_high() -> None:
    ev = [
        EvidenceItem(
            dataset_key="gold.course_performance",
            dataset_id=10,
            domain="academic",
            scope="department:100",
            gold_snapshot_id="mart-1",
            silver_snapshot_id="g-1",
            recipe_version="course-performance-mart-v1",
            published_at=datetime.now(UTC),
            metric_key="course_performance",
            metric_value=50,
            counting_unit="enrollments",
            dimensions={"course_code": "CS101"},
            filters_applied={},
            row_count=1,
        )
    ]
    res = compose_decision_support(
        tool_name="recommend_course_review",
        source_status="AVAILABLE",
        data=[
            {
                "finding": "CS101 có tỷ lệ không đạt 40%.",
                "target_object": {"course_code": "CS101"},
                "triggered_rules": [{"rule_id": "ACAD_HIGH_FAILURE_RATE", "severity": "HIGH"}],
                "recommended_actions": ["Rà soát đánh giá học phần."],
            }
        ],
        evidence=ev,
        limitations=[],
    )
    assert res is not None
    assert len(res.alternative_solutions) == 2
    assert res.alternative_evaluation.evaluated is False  # Không tạo điểm WSM/TOPSIS giả cho phương án
    assert res.problem_identification.decision_urgency == PriorityLevel.UNKNOWN
    # Problem evidence STRONG nhưng Diagnostic evidence INSUFFICIENT và Solution evidence MODERATE
    assert res.uncertainty.problem_evidence_strength == EvidenceStrength.STRONG
    assert res.uncertainty.diagnostic_evidence_strength == EvidenceStrength.INSUFFICIENT
    assert res.uncertainty.solution_evidence_strength == EvidenceStrength.MODERATE
