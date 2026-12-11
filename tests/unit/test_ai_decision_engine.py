"""Unit & security tests for Phase 5.1 Shared AI Decision Engine, Use Case A & Use Case B."""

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
from app.modules.ai.decision_engine.data_gate import DataSufficiencyPolicy, evaluate_data_sufficiency
from app.modules.ai.decision_engine.mcda import score_and_rank_wsm, validate_weights
from app.modules.ai.decision_engine.normalization import normalize_values
from app.modules.ai.decision_engine.schemas import (
    CriterionDirection,
    CriterionSpec,
    DecisionGateStatus,
    NormalizationMethod,
)
from app.modules.ai.decision_engine.sensitivity import run_weight_sensitivity
from app.modules.ai.decision_engine.statistics import (
    descriptive_summary,
    percentage_point_diff,
    safe_percentage,
    safe_ratio,
    weighted_average,
)
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus
from app.modules.ai.schemas import AnalyticsQueryRequest
from app.modules.ai.service import execute_analytics_tool


def test_statistics_zero_denominator_and_null_handling() -> None:
    assert safe_ratio(10, 0) is None
    assert safe_ratio(None, 5) is None
    assert safe_percentage(1, 4) == 25.0
    assert safe_percentage(1, 0) is None
    assert weighted_average([80.0, 60.0, None], [2.0, 1.0, 5.0]) == round((160 + 60) / 3, 4)
    assert weighted_average([None], [1.0]) is None
    assert percentage_point_diff(45.5, 30.0) == 15.5
    summary = descriptive_summary([10.0, 20.0, None])
    assert summary["count"] == 2
    assert summary["missing_count"] == 1
    assert summary["mean"] == 15.0


def test_normalization_and_invalid_weights() -> None:
    assert normalize_values([10.0, 20.0, None], direction=CriterionDirection.BENEFIT) == [0.0, 1.0, None]
    assert normalize_values([10.0, 20.0], direction=CriterionDirection.COST) == [1.0, 0.0]
    assert normalize_values([5.0, 5.0], method=NormalizationMethod.MIN_MAX) == [1.0, 1.0]

    with pytest.raises(ValueError, match="MCDA_INVALID_WEIGHTS"):
        validate_weights([CriterionSpec(metric_key="a", weight=0.7)])


def test_wsm_reproducibility_tie_handling_and_sensitivity() -> None:
    criteria = [
        CriterionSpec(metric_key="failure_rate", weight=0.60),
        CriterionSpec(metric_key="failed_count", weight=0.40),
    ]
    candidates = [
        {"course_code": "CS101", "failure_rate": 40.0, "failed_count": 20},
        {"course_code": "CS102", "failure_rate": 40.0, "failed_count": 20},  # Tie with CS101
        {"course_code": "CS103", "failure_rate": 10.0, "failed_count": 5},
        {"course_code": "CS104", "failure_rate": None, "failed_count": 5},  # Excluded (null)
    ]
    ranked1, excluded = score_and_rank_wsm(candidates, id_field="course_code", criteria=criteria)
    ranked2, _ = score_and_rank_wsm(candidates, id_field="course_code", criteria=criteria)
    assert ranked1 == ranked2  # Reproducible
    assert excluded == ["CS104"]
    assert [(r.target_id, r.rank) for r in ranked1] == [("CS101", 1), ("CS102", 1), ("CS103", 3)]

    checks = run_weight_sensitivity(candidates, id_field="course_code", criteria=criteria, delta=0.10)
    assert len(checks) > 0


def test_data_gate_insufficient_and_truncation_warning() -> None:
    policy = DataSufficiencyPolicy(
        required_metrics=("failure_rate",),
        min_sample_size=5,
        sample_size_field="total_enrollments",
        min_completion_rate=50.0,
        completion_rate_field="grade_completion_rate",
    )
    res_insuff = evaluate_data_sufficiency(
        source_status=PublicationGateStatus.AVAILABLE,
        rows=[{"course_code": "X", "failure_rate": 20.0, "total_enrollments": 2, "grade_completion_rate": 100.0}],
        policy=policy,
        requested_limit=10,
    )
    assert res_insuff.status == DecisionGateStatus.INSUFFICIENT_DATA

    res_trunc = evaluate_data_sufficiency(
        source_status=PublicationGateStatus.AVAILABLE,
        rows=[{"course_code": "X", "failure_rate": 20.0, "total_enrollments": 10, "grade_completion_rate": 100.0}],
        policy=policy,
        requested_limit=1,
    )
    assert any("cắt ngắn" in lim for lim in res_trunc.limitations)


class _FakeMappingsResult:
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
            return _FakeMappingsResult([{"one": 1}] if self._rows else [])
        return _FakeMappingsResult(self._rows)


@pytest.mark.asyncio
async def test_use_case_a_recommend_course_review_and_rbac() -> None:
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
                "graded_count": 48,
                "passed_count": 30,
                "failed_count": 18,
                "pending_count": 2,
                "pass_rate": Decimal("62.50"),
                "failure_rate": Decimal("37.50"),
                "grade_completion_rate": Decimal("96.00"),
                "mart_snapshot_id": "mart-1",
                "source_gold_snapshot_ids": ["gold-1"],
                "source_dataset_ids": [10],
                "recipe_version": "course-performance-mart-v1",
                "published_at": now,
                "quality_limitations": [],
            },
            {
                "owner_department_id": 100,
                "course_code": "CS102",
                "course_name": "Algorithms",
                "semester_code": "2025-HK1",
                "academic_year": "2025-2026",
                "total_enrollments": 40,
                "graded_count": 40,
                "passed_count": 36,
                "failed_count": 4,
                "pending_count": 0,
                "pass_rate": Decimal("90.00"),
                "failure_rate": Decimal("10.00"),
                "grade_completion_rate": Decimal("100.00"),
                "mart_snapshot_id": "mart-1",
                "source_gold_snapshot_ids": ["gold-1"],
                "source_dataset_ids": [10],
                "recipe_version": "course-performance-mart-v1",
                "published_at": now,
                "quality_limitations": [],
            },
        ]
    )

    resp = await execute_analytics_tool(
        session,  # type: ignore[arg-type]
        acad_mgr,
        AnalyticsQueryRequest(
            tool_name="recommend_course_review",
            arguments={"academic_year": "2025-2026", "semester_code": "2025-HK1"},
        ),
        request_id="req-rec-a",
    )
    assert resp.status == PublicationGateStatus.AVAILABLE
    assert len(resp.data) == 2
    assert resp.data[0]["target_object"]["course_code"] == "CS101"
    assert resp.data[0]["rank"] == 1
    assert resp.data[0]["requires_human_review"] is True
    assert any(r["rule_id"] == "ACAD_HIGH_FAILURE_RATE" for r in resp.data[0]["triggered_rules"])


@pytest.mark.asyncio
async def test_use_case_b_recommend_dataset_review_for_data_admin_only() -> None:
    data_admin = AIAuthContext(
        user_id=2,
        roles=frozenset({RoleCode.DATA_ADMIN}),
        allowed_domains=frozenset(),
        department_ids=frozenset(),
        allowed_dataset_ids=frozenset(),
        authorized_scopes=(),
        allowed_capabilities=ROLE_CAPABILITIES[RoleCode.DATA_ADMIN],
        allowed_data_sources=ROLE_DATA_SOURCES[RoleCode.DATA_ADMIN],
    )

    class _GovMultiSession:
        async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
            sql = str(statement)
            now = datetime.now(UTC)
            if "data_quality_summary" in sql:
                return _FakeMappingsResult(
                    [{"dataset_id": 10, "department_id": 100, "domain": "academic", "status": "ASSIGNED", "issue_count": 3, "latest_updated_at": now}]
                )
            if "quarantine_summary" in sql:
                return _FakeMappingsResult(
                    [{"dataset_id": 10, "domain": "academic", "cleaning_run_id": "run-1", "publication_status": "PUBLISHED_WITH_QUARANTINE", "error_code": "IMPORT_VALUE_INVALID", "quarantined_record_count": 4, "observed_at": now}]
                )
            return _FakeMappingsResult([])

    resp = await execute_analytics_tool(
        _GovMultiSession(),  # type: ignore[arg-type]
        data_admin,
        AnalyticsQueryRequest(tool_name="recommend_dataset_review", arguments={}),
        request_id="req-rec-b",
    )
    assert resp.status == PublicationGateStatus.AVAILABLE
    assert len(resp.data) == 1
    assert resp.data[0]["priority_score"] is None  # Rule Engine only, no MCDA
    assert resp.data[0]["requires_human_review"] is True
    assert all(ev.source_type == "GOVERNANCE_METADATA" for ev in resp.evidence)  # type: ignore[union-attr]

    # ACADEMIC_MANAGER bị chặn gọi recommend_dataset_review
    acad_mgr = AIAuthContext(
        user_id=1,
        roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
        allowed_domains=frozenset({"academic"}),
        department_ids=frozenset({100}),
        allowed_dataset_ids=frozenset({10}),
        allowed_capabilities=ROLE_CAPABILITIES[RoleCode.ACADEMIC_MANAGER],
        allowed_data_sources=ROLE_DATA_SOURCES[RoleCode.ACADEMIC_MANAGER],
    )
    with pytest.raises(AppException) as exc:
        await execute_analytics_tool(
            _GovMultiSession(),  # type: ignore[arg-type]
            acad_mgr,
            AnalyticsQueryRequest(tool_name="recommend_dataset_review", arguments={}),
            request_id="req-rec-b-deny",
        )
    assert exc.value.code == "FORBIDDEN"
