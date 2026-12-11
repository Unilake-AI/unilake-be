"""PostgreSQL integration tests for the dedicated `ai_gold_reader` role.

Requires a live PostgreSQL instance provisioned with
`infra/postgres/provision_ai_gold_reader.sh` and `AI_GOLD_DB_PASSWORD` set.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.exceptions import AppException
from app.modules.ai.gold_access.connection import ai_gold_readonly_session, reset_ai_gold_engine

pytestmark = pytest.mark.skipif(
    not os.getenv("AI_GOLD_DB_PASSWORD"),
    reason="AI_GOLD_DB_PASSWORD not set; live PostgreSQL ai_gold_reader integration tests skipped.",
)


@pytest.fixture(autouse=True)
def _reset_engine_per_test() -> None:
    """Avoid reusing asyncpg pooled connections across pytest-asyncio function event loops."""
    reset_ai_gold_engine()
    yield
    reset_ai_gold_engine()


@pytest.mark.asyncio
async def test_ai_gold_reader_can_select_approved_gold_views() -> None:
    async with ai_gold_readonly_session() as session:
        for view in (
            "gold.academic_summary",
            "gold.admissions_summary",
            "gold.hr_summary",
            "gold.current_metrics",
            "gold.course_performance",
        ):
            res = await session.execute(text(f"SELECT 1 FROM {view} LIMIT 1"))
            res.fetchall()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "forbidden_table",
    [
        "gold.aggregate",
        "gold.course_performance_history",
        "app.student",
        "app.employee",
        "app.gold_job",
        "app.gold_mart_snapshot",
    ],
)
async def test_ai_gold_reader_denied_forbidden_tables(forbidden_table: str) -> None:
    with pytest.raises((AppException, DBAPIError)):
        async with ai_gold_readonly_session() as session:
            await session.execute(text(f"SELECT 1 FROM {forbidden_table} LIMIT 1"))


@pytest.mark.asyncio
async def test_ai_gold_reader_denied_writes() -> None:
    with pytest.raises((AppException, DBAPIError)):
        async with ai_gold_readonly_session() as session:
            await session.execute(text("CREATE TEMP TABLE ai_probe(id int)"))


@pytest.mark.asyncio
async def test_ai_gold_reader_effective_privileges() -> None:
    async with ai_gold_readonly_session() as session:
        res = await session.execute(
            text(
                """
                SELECT
                    has_table_privilege(current_user, 'gold.academic_summary', 'SELECT') AS can_read_academic,
                    has_table_privilege(current_user, 'gold.aggregate', 'SELECT') AS can_read_aggregate,
                    has_schema_privilege(current_user, 'app', 'USAGE') AS can_use_app
                """
            )
        )
        row = res.mappings().one()
        assert row["can_read_academic"] is True
        assert row["can_read_aggregate"] is False
        assert row["can_use_app"] is False


@pytest.mark.asyncio
async def test_ai_gold_reader_statement_timeout_enforced() -> None:
    with pytest.raises((AppException, DBAPIError)):
        async with ai_gold_readonly_session(timeout_ms=200) as session:
            await session.execute(text("SELECT pg_sleep(1)"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dataset_id", "scope"),
    [
        (None, None),
        (1, None),
        (None, "academic:test-scope"),
        (1, "academic:test-scope"),
    ],
)
async def test_query_gold_metric_optional_filters_on_real_postgres(
    dataset_id: int | None,
    scope: str | None,
) -> None:
    """Verify dynamic parameterized WHERE clauses never trigger asyncpg IndeterminateDatatypeError."""
    from app.core.roles import RoleCode
    from app.modules.ai.access.authorization import AIAuthContext
    from app.modules.ai.gold_access.repository import query_gold_metric

    auth = AIAuthContext(
        user_id=1,
        roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
        allowed_domains=frozenset({"academic"}),
        department_ids=frozenset({1}),
        allowed_dataset_ids=frozenset({1}),
    )
    async with ai_gold_readonly_session() as session:
        res = await query_gold_metric(
            session,
            auth,
            dataset_key="gold.academic_summary",
            entity="import_academic_faculty_v2",
            metric="record_count",
            dataset_id=dataset_id,
            scope=scope,
        )
        assert res.status.value in ("AVAILABLE", "NO_PUBLISHED_DATA", "NO_MATCHING_DATA", "STALE_DATA")
