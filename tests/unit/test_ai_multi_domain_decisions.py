"""Unit, algorithm & 9-role security tests for Phase 5.2 Multi-Domain Decision Support."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access.authorization import AIAuthContext
from app.modules.ai.access.domain_scope import AuthorizedScope
from app.modules.ai.access.role_policy import ROLE_CAPABILITIES, ROLE_DATA_SOURCES
from app.modules.ai.decision_engine.data_gate import DataSufficiencyPolicy, evaluate_data_sufficiency
from app.modules.ai.decision_engine.mcda import compare_wsm_and_topsis, score_and_rank_topsis
from app.modules.ai.decision_engine.schemas import CriterionSpec, DecisionGateStatus
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus
from app.modules.ai.schemas import AnalyticsQueryRequest
from app.modules.ai.service import execute_analytics_tool


def _auth(role: RoleCode, domains: tuple[str, ...] = (), ds_ids: frozenset[int] = frozenset()) -> AIAuthContext:
    scopes = tuple(
        AuthorizedScope(
            role=role,
            domain=d,
            department_id=100,
            dataset_ids=ds_ids,
            capabilities=ROLE_CAPABILITIES[role],
        )
        for d in domains
    )
    return AIAuthContext(
        user_id=1,
        roles=frozenset({role}),
        allowed_domains=frozenset(domains),
        department_ids=frozenset({100}) if domains else frozenset(),
        allowed_dataset_ids=ds_ids,
        authorized_scopes=scopes,
        allowed_capabilities=ROLE_CAPABILITIES[role],
        allowed_data_sources=ROLE_DATA_SOURCES[role],
    )


def test_topsis_and_wsm_comparison_metrics() -> None:
    criteria = [
        CriterionSpec(metric_key="failure_rate", weight=0.60),
        CriterionSpec(metric_key="failed_count", weight=0.40),
    ]
    candidates = [
        {"course_code": "CS101", "failure_rate": 45.0, "failed_count": 30},
        {"course_code": "CS102", "failure_rate": 25.0, "failed_count": 15},
        {"course_code": "CS103", "failure_rate": 10.0, "failed_count": 5},
        {"course_code": "CS104", "failure_rate": None, "failed_count": 5},
    ]
    topsis_ranked, excluded = score_and_rank_topsis(candidates, id_field="course_code", criteria=criteria)
    assert excluded == ["CS104"]
    assert [r.target_id for r in topsis_ranked] == ["CS101", "CS102", "CS103"]

    cmp = compare_wsm_and_topsis(candidates, id_field="course_code", criteria=criteria, top_k=2)
    assert cmp["candidate_count"] == 3
    assert cmp["spearman_rho"] == 1.0
    assert cmp["kendall_tau"] == 1.0
    assert cmp["top_k_agreement"] == 1.0


def test_data_gate_enforces_min_graded_count() -> None:
    policy = DataSufficiencyPolicy(
        required_metrics=("failure_rate",),
        min_sample_size=5,
        sample_size_field="total_enrollments",
        min_graded_count=5,
        graded_count_field="graded_count",
        min_completion_rate=50.0,
        completion_rate_field="grade_completion_rate",
    )
    res = evaluate_data_sufficiency(
        source_status=PublicationGateStatus.AVAILABLE,
        rows=[{"course_code": "C1", "failure_rate": 20.0, "total_enrollments": 6, "graded_count": 3, "grade_completion_rate": 50.0}],
        policy=policy,
    )
    assert res.status == DecisionGateStatus.INSUFFICIENT_DATA


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> tuple[int] | None:
        return (1,) if self._rows else None


class _MultiViewSession:
    def __init__(self, rows_by_keyword: dict[str, list[dict[str, Any]]]) -> None:
        self._map = rows_by_keyword

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        for key, rows in self._map.items():
            if key in sql:
                if "SELECT 1 FROM" in sql:
                    return _FakeResult([{"one": 1}] if rows else [])
                return _FakeResult(rows)
        return _FakeResult([])


@pytest.mark.asyncio
async def test_admissions_hr_staff_system_and_executive_recommendations() -> None:
    now = datetime.now(UTC) - timedelta(hours=1)

    # 1. Admissions Manager
    adm_mgr = _auth(RoleCode.ADMISSIONS_MANAGER, ("admissions",), frozenset({20}))
    adm_session = _MultiViewSession(
        {
            "gold.admissions_summary": [
                {
                    "dataset_id": 20,
                    "domain": "admissions",
                    "scope": "adm:20",
                    "gold_snapshot_id": "g-adm-1",
                    "silver_snapshot_id": "s-adm-1",
                    "recipe_version": "group-counts-v2",
                    "finished_at": now,
                    "entity": "admission",
                    "metric": "record_count_by_admission_status",
                    "dimensions": {"admission_status": "PENDING"},
                    "value": 40,
                },
                {
                    "dataset_id": 20,
                    "domain": "admissions",
                    "scope": "adm:20",
                    "gold_snapshot_id": "g-adm-1",
                    "silver_snapshot_id": "s-adm-1",
                    "recipe_version": "group-counts-v2",
                    "finished_at": now,
                    "entity": "admission",
                    "metric": "record_count_by_admission_status",
                    "dimensions": {"admission_status": "ADMITTED"},
                    "value": 60,
                },
            ]
        }
    )
    adm_resp = await execute_analytics_tool(
        adm_session,  # type: ignore[arg-type]
        adm_mgr,
        AnalyticsQueryRequest(tool_name="recommend_admissions_review", arguments={}),
        request_id="req-adm",
    )
    assert adm_resp.status == PublicationGateStatus.AVAILABLE
    assert adm_resp.data[0]["triggered_rules"][0]["rule_id"] == "ADM_HIGH_PENDING_SHARE"

    # 2. HR Manager
    hr_mgr = _auth(RoleCode.HR_MANAGER, ("hr",), frozenset({30}))
    hr_session = _MultiViewSession(
        {
            "gold.hr_summary": [
                {
                    "dataset_id": 30,
                    "domain": "hr",
                    "scope": "hr:30",
                    "gold_snapshot_id": "g-hr-1",
                    "silver_snapshot_id": "s-hr-1",
                    "recipe_version": "group-counts-v2",
                    "finished_at": now,
                    "entity": "employee",
                    "metric": "record_count_by_employee_status",
                    "dimensions": {"employee_status": "ACTIVE"},
                    "value": 100,
                }
            ]
        }
    )
    hr_resp = await execute_analytics_tool(
        hr_session,  # type: ignore[arg-type]
        hr_mgr,
        AnalyticsQueryRequest(tool_name="recommend_hr_review", arguments={}),
        request_id="req-hr",
    )
    assert hr_resp.status == PublicationGateStatus.AVAILABLE
    assert hr_resp.data[0]["use_case_id"] == "hr_review"

    # 3. System Admin
    admin = _auth(RoleCode.ADMIN)
    sys_session = _MultiViewSession(
        {
            "worker_health": [{"worker_id": "gw-1", "heartbeat_at": now, "seconds_since_heartbeat": 120}],
            "pipeline_jobs_summary": [
                {"job_id": "j-1", "dataset_id": 10, "domain": "academic", "status": "FAILED", "attempt_number": 3, "error_code": "GOLD_ERR", "created_at": now, "finished_at": now}
            ],
        }
    )
    sys_resp = await execute_analytics_tool(
        sys_session,  # type: ignore[arg-type]
        admin,
        AnalyticsQueryRequest(tool_name="recommend_system_review", arguments={}),
        request_id="req-sys",
    )
    assert sys_resp.status == PublicationGateStatus.AVAILABLE
    rule_ids = {r["rule_id"] for r in sys_resp.data[0]["triggered_rules"]}
    assert rule_ids == {"SYS_STALE_WORKER_HEARTBEAT", "SYS_FAILED_PIPELINE_JOBS"}

    # 4. Executive (VIEWER) — partial availability (no academic_year filter)
    viewer = _auth(RoleCode.VIEWER, ("academic", "admissions", "hr"), frozenset({10, 20, 30}))
    exec_session = _MultiViewSession({**adm_session._map, **hr_session._map})
    exec_resp = await execute_analytics_tool(
        exec_session,  # type: ignore[arg-type]
        viewer,
        AnalyticsQueryRequest(tool_name="recommend_executive_review", arguments={}),
        request_id="req-exec",
    )
    assert exec_resp.status == PublicationGateStatus.AVAILABLE
    by_dom = {s["domain"]: s for s in exec_resp.data}
    assert by_dom["academic"]["availability_status"] == "PARTIAL_FILTER_REQUIRED"
    assert by_dom["admissions"]["availability_status"] == "AVAILABLE"
    assert by_dom["hr"]["availability_status"] == "AVAILABLE"

    # Cross-domain / unauthorized check: HR_MANAGER denied recommend_executive_review
    with pytest.raises(AppException) as exc:
        await execute_analytics_tool(
            exec_session,  # type: ignore[arg-type]
            hr_mgr,
            AnalyticsQueryRequest(tool_name="recommend_executive_review", arguments={}),
            request_id="req-deny",
        )
    assert exc.value.code == "FORBIDDEN"
