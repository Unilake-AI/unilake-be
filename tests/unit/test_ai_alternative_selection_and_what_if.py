"""Unit & security tests for Phase 7.3 Quantitative Alternative Selection & What-if Analysis."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access.authorization import AIAuthContext
from app.modules.ai.access.domain_scope import AuthorizedScope
from app.modules.ai.access.role_policy import ROLE_CAPABILITIES, ROLE_DATA_SOURCES
from app.modules.ai.decision_engine.alternatives import (
    ALTERNATIVE_CATALOG,
    evaluate_alternatives_quantitative,
    evaluate_feasibility_detailed,
)
from app.modules.ai.decision_engine.schemas import (
    AlternativeEvaluationPolicy,
    ApprovalStatus,
    CriterionDirection,
    CriterionSpec,
    CriterionValue,
    FeasibilityStatus,
    ValueSource,
)
from app.modules.ai.decision_engine.what_if import WhatIfRequest, run_what_if_scenario


def test_detailed_feasibility_reports_multiple_checks_and_dynamic_executive() -> None:
    alt_acad_2 = next(a for a in ALTERNATIVE_CATALOG if a.alternative_id == "ALT-ACAD-02")
    detailed = evaluate_feasibility_detailed(
        alt_acad_2,
        available_evidence_sources=set(),
        user_roles=frozenset({RoleCode.HR_MANAGER}),
        hard_constraint_violated=True,
    )
    assert detailed.overall_status == FeasibilityStatus.INFEASIBLE
    assert "ROLE_NOT_AUTHORIZED" in detailed.failed_checks
    assert "HARD_CONSTRAINT_VIOLATED" in detailed.failed_checks
    assert "MISSING_REQUIRED_EVIDENCE" in detailed.failed_checks
    assert "RESOURCE_AVAILABILITY_UNKNOWN" in detailed.unknown_checks

    # ALT-EXEC-01 hỗ trợ partial domain availability (không cố định gold.admissions_summary)
    alt_exec = next(a for a in ALTERNATIVE_CATALOG if a.alternative_id == "ALT-EXEC-01")
    exec_det = evaluate_feasibility_detailed(
        alt_exec,
        available_evidence_sources={"gold.hr_summary"},
        user_roles=frozenset({RoleCode.VIEWER}),
    )
    assert exec_det.overall_status == FeasibilityStatus.REQUIRES_APPROVAL
    assert exec_det.missing_evidence == []


def test_quantitative_alternative_selection_wsm_topsis_sensitivity_and_insufficient() -> None:
    policy = AlternativeEvaluationPolicy(
        policy_version="exp-alt-select-v1",
        approval_status=ApprovalStatus.EXPERIMENTAL,
        criteria=[
            CriterionSpec(metric_key="implementation_ease", weight=0.60, direction=CriterionDirection.BENEFIT),
            CriterionSpec(metric_key="disruption_level", weight=0.40, direction=CriterionDirection.COST),
        ],
    )

    # Đủ dữ liệu (2 phương án) -> EVALUATED với WSM + TOPSIS + Sensitivity
    matrix = {
        "ALT-ACAD-01": [
            CriterionValue(criterion_id="implementation_ease", value=8.0, value_source=ValueSource.EXPERT_INPUT),
            CriterionValue(criterion_id="disruption_level", value=2.0, value_source=ValueSource.EXPERT_INPUT),
        ],
        "ALT-ACAD-02": [
            CriterionValue(criterion_id="implementation_ease", value=4.0, value_source=ValueSource.EXPERT_INPUT),
            CriterionValue(criterion_id="disruption_level", value=6.0, value_source=ValueSource.EXPERT_INPUT),
        ],
    }
    res = evaluate_alternatives_quantitative(
        policy=policy,
        feasible_alternative_ids=["ALT-ACAD-01", "ALT-ACAD-02"],
        decision_matrix=matrix,
    )
    assert res.status == "EVALUATED"
    assert res.wsm_ranking[0].target_id == "ALT-ACAD-01"
    assert res.topsis_ranking[0].target_id == "ALT-ACAD-01"
    assert res.contains_expert_input is True
    assert len(res.sensitivity) > 0

    # Thiếu ma trận quyết định -> INSUFFICIENT_DATA (không tạo điểm giả)
    insuff = evaluate_alternatives_quantitative(
        policy=policy,
        feasible_alternative_ids=["ALT-ACAD-01", "ALT-ACAD-02"],
        decision_matrix={"ALT-ACAD-01": matrix["ALT-ACAD-01"]},
    )
    assert insuff.status == "INSUFFICIENT_DATA"
    assert insuff.wsm_ranking == []


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> tuple[int] | None:
        return (1,) if self._rows else None


class _FakeSession:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        if "SELECT 1 FROM" in str(statement):
            return _FakeResult([{"one": 1}] if self._rows else [])
        return _FakeResult(self._rows)


@pytest.mark.asyncio
async def test_what_if_academic_pending_grade_outcome_and_rbac() -> None:
    acad_mgr = AIAuthContext(
        user_id=1,
        roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
        allowed_domains=frozenset({"academic"}),
        department_ids=frozenset({100}),
        allowed_dataset_ids=frozenset({10}),
        authorized_scopes=(
            AuthorizedScope(
                role=RoleCode.ACADEMIC_MANAGER,
                domain="academic",
                department_id=100,
                dataset_ids=frozenset({10}),
                capabilities=ROLE_CAPABILITIES[RoleCode.ACADEMIC_MANAGER],
            ),
        ),
        allowed_capabilities=ROLE_CAPABILITIES[RoleCode.ACADEMIC_MANAGER],
        allowed_data_sources=ROLE_DATA_SOURCES[RoleCode.ACADEMIC_MANAGER],
    )
    now = datetime.now(UTC) - timedelta(hours=1)
    session = _FakeSession(
        [
            {
                "owner_department_id": 100,
                "course_code": "CS101",
                "course_name": "Intro CS",
                "semester_code": "2025-HK1",
                "academic_year": "2025-2026",
                "total_enrollments": 50,
                "graded_count": 40,
                "passed_count": 20,
                "failed_count": 20,
                "pending_count": 10,
                "pass_rate": Decimal("50.00"),
                "failure_rate": Decimal("50.00"),
                "grade_completion_rate": Decimal("80.00"),
                "mart_snapshot_id": "mart-1",
                "source_gold_snapshot_ids": ["g-1"],
                "source_dataset_ids": [10],
                "recipe_version": "course-performance-mart-v1",
                "published_at": now,
                "quality_limitations": [],
            }
        ]
    )

    resp = await run_what_if_scenario(
        auth=acad_mgr,
        payload=WhatIfRequest(
            scenario_id="academic_pending_grade_outcome",
            entity_filters={"academic_year": "2025-2026", "semester_code": "2025-HK1", "course_code": "CS101"},
            parameters={"assumed_pending_pass_pct": 100.0},
        ),
        request_id="req-wi-1",
        session=session,  # type: ignore[arg-type]
    )
    assert resp.status == "COMPUTED"
    assert resp.value_source == ValueSource.SCENARIO_ASSUMPTION
    # Baseline: 20/40 = 50% pass; if all 10 pending pass -> 30/50 = 60% pass (+10.0 pp)
    assert resp.computed_results["projected_pass_rate"] == 60.0
    assert resp.differences["pass_rate_delta_pp"] == 10.0
    assert resp.requires_human_review is True

    # Invalid parameter (> 100) -> 422
    with pytest.raises(AppException) as exc_p:
        await run_what_if_scenario(
            auth=acad_mgr,
            payload=WhatIfRequest(
                scenario_id="academic_pending_grade_outcome",
                entity_filters={"academic_year": "2025-2026", "semester_code": "2025-HK1", "course_code": "CS101"},
                parameters={"assumed_pending_pass_pct": 150.0},
            ),
            request_id="req-wi-bad",
            session=session,  # type: ignore[arg-type]
        )
    assert exc_p.value.code == "INVALID_SCENARIO_PARAMETERS"

    # HR_MANAGER bị chặn chạy scenario Academic -> 403
    hr_mgr = AIAuthContext(
        user_id=2,
        roles=frozenset({RoleCode.HR_MANAGER}),
        allowed_domains=frozenset({"hr"}),
        department_ids=frozenset({200}),
        allowed_dataset_ids=frozenset({30}),
        allowed_capabilities=ROLE_CAPABILITIES[RoleCode.HR_MANAGER],
        allowed_data_sources=ROLE_DATA_SOURCES[RoleCode.HR_MANAGER],
    )
    with pytest.raises(AppException) as exc_r:
        await run_what_if_scenario(
            auth=hr_mgr,
            payload=WhatIfRequest(
                scenario_id="academic_pending_grade_outcome",
                entity_filters={"academic_year": "2025-2026", "semester_code": "2025-HK1", "course_code": "CS101"},
                parameters={"assumed_pending_pass_pct": 50.0},
            ),
            request_id="req-wi-deny",
            session=session,  # type: ignore[arg-type]
        )
    assert exc_r.value.code == "FORBIDDEN"
