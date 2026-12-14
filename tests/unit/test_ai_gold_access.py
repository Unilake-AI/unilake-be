"""Unit tests for AI Gold-only Data Access Foundation and get_student_distribution."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import settings
from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access import AIAuthContext
from app.modules.ai.gold_access.connection import ai_gold_readonly_session, reset_ai_gold_engine
from app.modules.ai.gold_access.dataset_registry import get_dataset_spec, validate_query_spec
from app.modules.ai.gold_access.publication_gate import (
    PublicationGateStatus,
    validate_published_rows,
)
from app.modules.ai.gold_access.repository import query_gold_metric
from app.modules.ai.schemas import AnalyticsQueryRequest
from app.modules.ai.service import execute_analytics_tool
from app.modules.ai.tools.academic_tools import StudentDistributionArgs, get_student_distribution


class _FakeMappingsResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> tuple[int] | None:
        return (1,) if self._rows else None


class _FakeAsyncSession:
    def __init__(self, query_rows: list[dict[str, Any]], exists_in_domain: bool = True) -> None:
        self._query_rows = query_rows
        self._exists_in_domain = exists_in_domain
        self.executed_sql: list[str] = []

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        self.executed_sql.append(sql)
        if "SELECT 1 FROM" in sql:
            return _FakeMappingsResult([{"one": 1}] if self._exists_in_domain else [])
        return _FakeMappingsResult(self._query_rows)


def _academic_auth(dataset_ids: frozenset[int] = frozenset({10, 11})) -> AIAuthContext:
    return AIAuthContext(
        user_id=1,
        roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
        allowed_domains=frozenset({"academic"}),
        department_ids=frozenset({100}),
        allowed_dataset_ids=dataset_ids,
    )


def _sample_gold_row(
    *,
    dataset_id: int = 10,
    scope: str = "academic:ds-10",
    group_key: str = "student_status",
    group_val: str = "ACTIVE",
    value: int = 120,
    finished_at: datetime | None = None,
) -> dict[str, Any]:
    return {
        "dataset_id": dataset_id,
        "domain": "academic",
        "scope": scope,
        "gold_snapshot_id": "gold-snap-001",
        "silver_snapshot_id": "silver-snap-001",
        "recipe_version": "group-counts-v2",
        "finished_at": finished_at or datetime.now(UTC) - timedelta(hours=2),
        "entity": "student",
        "metric": f"record_count_by_{group_key}",
        "dimensions": {group_key: group_val},
        "value": value,
    }


def test_unknown_dataset_denied() -> None:
    with pytest.raises(AppException) as exc:
        validate_query_spec("gold.aggregate", "student", "record_count")
    assert exc.value.code == "DATASET_NOT_ALLOWED"


def test_unknown_entity_denied() -> None:
    with pytest.raises(AppException) as exc:
        validate_query_spec("gold.academic_summary", "enrollment_grade", "record_count")
    assert exc.value.code == "ENTITY_NOT_ALLOWED"


def test_unknown_metric_denied() -> None:
    with pytest.raises(AppException) as exc:
        validate_query_spec("gold.academic_summary", "student", "pass_rate")
    assert exc.value.code == "UNSUPPORTED_METRIC"


def test_unknown_dimension_denied() -> None:
    with pytest.raises(AppException) as exc:
        validate_query_spec("gold.academic_summary", "student", "record_count", "faculty")
    assert exc.value.code == "DIMENSION_NOT_ALLOWED"

    with pytest.raises(ValidationError):
        StudentDistributionArgs(group_by="faculty")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_unauthorized_domain_denied() -> None:
    auth = _academic_auth()
    session = _FakeAsyncSession([])
    with pytest.raises(AppException) as exc:
        await query_gold_metric(
            session,  # type: ignore[arg-type]
            auth,
            dataset_key="gold.hr_summary",
            entity="employee",
            metric="record_count",
        )
    assert exc.value.code == "FORBIDDEN"
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_unauthorized_dataset_denied() -> None:
    auth = _academic_auth(dataset_ids=frozenset({10}))
    session = _FakeAsyncSession([])
    with pytest.raises(AppException) as exc:
        await query_gold_metric(
            session,  # type: ignore[arg-type]
            auth,
            dataset_key="gold.academic_summary",
            entity="student",
            metric="record_count_by_student_status",
            dimension="student_status",
            dataset_id=999,
        )
    assert exc.value.code == "FORBIDDEN"


@pytest.mark.asyncio
async def test_empty_result_distinguishes_no_published_vs_no_matching() -> None:
    auth = _academic_auth()

    no_pub_session = _FakeAsyncSession([], exists_in_domain=False)
    res1 = await query_gold_metric(
        no_pub_session,  # type: ignore[arg-type]
        auth,
        dataset_key="gold.academic_summary",
        entity="student",
        metric="record_count_by_student_status",
        dimension="student_status",
    )
    assert res1.status == PublicationGateStatus.NO_PUBLISHED_DATA

    no_match_session = _FakeAsyncSession([], exists_in_domain=True)
    res2 = await query_gold_metric(
        no_match_session,  # type: ignore[arg-type]
        auth,
        dataset_key="gold.academic_summary",
        entity="student",
        metric="record_count_by_student_status",
        dimension="student_status",
        scope="academic:nonexistent",
    )
    assert res2.status == PublicationGateStatus.NO_MATCHING_DATA


def test_missing_publication_metadata_rejected() -> None:
    spec = get_dataset_spec("gold.academic_summary")
    bad_row = _sample_gold_row()
    bad_row["gold_snapshot_id"] = None
    validation = validate_published_rows(
        rows=[bad_row],
        spec=spec,
        has_any_published_in_domain=True,
    )
    assert validation.status == PublicationGateStatus.NO_PUBLISHED_DATA
    assert validation.valid_rows == ()


def test_stale_data_handling() -> None:
    spec = get_dataset_spec("gold.academic_summary")
    old_row = _sample_gold_row(finished_at=datetime.now(UTC) - timedelta(hours=200))
    validation = validate_published_rows(
        rows=[old_row],
        spec=spec,
        has_any_published_in_domain=True,
    )
    assert validation.status == PublicationGateStatus.STALE_DATA
    assert validation.freshness_warning is True
    assert len(validation.valid_rows) == 1


@pytest.mark.asyncio
async def test_evidence_consistency_and_cross_scope_no_summing() -> None:
    auth = _academic_auth(dataset_ids=frozenset({10, 11}))
    rows = [
        _sample_gold_row(dataset_id=10, scope="academic:ds-10", group_val="ACTIVE", value=120),
        _sample_gold_row(dataset_id=11, scope="academic:ds-11", group_val="ACTIVE", value=80),
    ]
    session = _FakeAsyncSession(rows)

    query_result, data = await get_student_distribution(
        session,  # type: ignore[arg-type]
        auth,
        StudentDistributionArgs(group_by="student_status"),
    )
    assert query_result.status == PublicationGateStatus.AVAILABLE
    # Must preserve per-scope rows (2 rows), NOT sum 120 + 80 into 200
    assert len(data) == 2
    assert [d["record_count"] for d in data] == [120, 80]
    assert len(query_result.evidence) == 2
    assert query_result.evidence[0].gold_snapshot_id == "gold-snap-001"
    assert query_result.evidence[0].dataset_key == "gold.academic_summary"
    assert query_result.evidence[0].counting_unit == "student_records_per_scope"
    assert any("chưa gộp trùng" in lim for lim in query_result.limitations)


@pytest.mark.asyncio
async def test_connection_fails_closed_when_password_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "ai_gold_db_password", "")
    reset_ai_gold_engine()
    with pytest.raises(AppException) as exc:
        async with ai_gold_readonly_session():
            pass
    assert exc.value.code == "AI_GOLD_CONFIG_MISSING"
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_api_request_rejects_raw_sql_and_overrides() -> None:
    with pytest.raises(ValidationError):
        AnalyticsQueryRequest(
            tool_name="get_student_distribution",
            arguments={"group_by": "student_status"},
            sql="SELECT * FROM app.student",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        AnalyticsQueryRequest(
            tool_name="get_student_distribution",
            arguments={"group_by": "student_status"},
            role="ADMIN",  # type: ignore[call-arg]
        )

    auth = _academic_auth()
    session = _FakeAsyncSession([_sample_gold_row()])
    resp = await execute_analytics_tool(
        session,  # type: ignore[arg-type]
        auth,
        AnalyticsQueryRequest(
            tool_name="get_student_distribution",
            arguments={"group_by": "student_status"},
        ),
        request_id="req-test-1",
    )
    assert resp.request_id == "req-test-1"
    assert resp.status == PublicationGateStatus.AVAILABLE
    assert len(resp.data) == 1
    assert len(resp.evidence) == 1
