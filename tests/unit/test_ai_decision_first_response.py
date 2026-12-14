"""Unit tests for Phase 7.1 Typed DecisionSupportResult, Action Plan & Success Metrics (all 7 use cases)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.modules.ai.decision_engine.recommendation import compose_decision_support
from app.modules.ai.decision_engine.schemas import (
    DecisionStatus,
    EvidenceStrength,
    PriorityLevel,
    RecommendationLevel,
)
from app.modules.ai.gold_access.evidence import EvidenceItem


def _sample_evidence() -> list[Any]:
    return [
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


@pytest.mark.parametrize(
    ("tool_name", "expected_use_case"),
    [
        ("recommend_course_review", "academic_course_review"),
        ("diagnose_course_failure", "academic_course_failure_diagnosis"),
        ("recommend_admissions_review", "admissions_review"),
        ("recommend_hr_review", "hr_review"),
        ("recommend_executive_review", "executive_review"),
        ("recommend_dataset_review", "governance_dataset_review"),
        ("recommend_staff_data_review", "staff_data_review"),
        ("recommend_system_review", "system_review"),
    ],
)
def test_compose_decision_support_covers_all_seven_use_cases_and_diagnosis(
    tool_name: str,
    expected_use_case: str,
) -> None:
    res = compose_decision_support(
        tool_name=tool_name,
        source_status="AVAILABLE",
        data=[
            {
                "finding": "Phát hiện cần rà soát.",
                "target_object": {"id": 1},
                "triggered_rules": [{"rule_id": "R1", "severity": "HIGH"}],
                "recommended_actions": ["Rà soát ngay theo quy trình."],
                "policy_version": f"exp-{expected_use_case}-v1",
            }
        ],
        evidence=_sample_evidence(),
        limitations=["Giới hạn thử nghiệm."],
    )
    assert res is not None
    assert res.metadata.use_case_id == expected_use_case
    assert res.metadata.persisted is False
    assert res.metadata.recommendation_level in (
        RecommendationLevel.LEVEL_1_RULE_BASED,
        RecommendationLevel.LEVEL_2_QUALITATIVE,
    )
    assert res.status == DecisionStatus.AVAILABLE
    assert res.problem_identification.problem_priority == PriorityLevel.HIGH
    assert res.problem_identification.decision_urgency == PriorityLevel.UNKNOWN  # Không tự bịa urgency
    assert res.evidence_strength == EvidenceStrength.STRONG
    assert res.action_plan[0].owner_is_suggestion is True
    assert res.action_plan[0].timeline_is_suggestion is True
    assert res.action_plan[0].requires_approval is True
    assert res.success_metrics[0].target_value is None  # Không tự bịa target
    assert res.requires_human_review is True


def test_compose_decision_support_returns_none_for_simple_descriptive_tools() -> None:
    assert (
        compose_decision_support(
            tool_name="get_student_distribution",
            source_status="AVAILABLE",
            data=[{"record_count": 10}],
            evidence=_sample_evidence(),
            limitations=[],
        )
        is None
    )


def test_compose_decision_support_handles_insufficient_and_partial_availability() -> None:
    insuff = compose_decision_support(
        tool_name="recommend_course_review",
        source_status="NO_PUBLISHED_DATA",
        data=[],
        evidence=[],
        limitations=[],
    )
    assert insuff is not None
    assert insuff.status == DecisionStatus.INSUFFICIENT_DATA
    assert insuff.evidence_strength == EvidenceStrength.INSUFFICIENT
    assert insuff.recommended_solution is None

    partial = compose_decision_support(
        tool_name="recommend_executive_review",
        source_status="AVAILABLE",
        data=[
            {"domain": "academic", "availability_status": "PARTIAL_FILTER_REQUIRED", "recommendations": []},
            {"domain": "admissions", "availability_status": "AVAILABLE", "recommendations": [{"finding": "OK"}]},
        ],
        evidence=_sample_evidence(),
        limitations=[],
    )
    assert partial is not None
    assert partial.status == DecisionStatus.PARTIAL_AVAILABILITY
    assert partial.evidence_strength == EvidenceStrength.MODERATE
