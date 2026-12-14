"""PostgreSQL integration tests for `ai_governance_reader` (Phase 4).

Requires PostgreSQL provisioned with `infra/postgres/provision_ai_governance_reader.sh`
and `AI_GOV_DB_PASSWORD` set.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.exceptions import AppException
from app.modules.ai.governance_access.connection import ai_gov_readonly_session, reset_ai_gov_engine

pytestmark = pytest.mark.skipif(
    not os.getenv("AI_GOV_DB_PASSWORD"),
    reason="AI_GOV_DB_PASSWORD not set; live PostgreSQL ai_governance_reader integration tests skipped.",
)


@pytest.fixture(autouse=True)
def _reset_gov_engine_per_test() -> None:
    reset_ai_gov_engine()
    yield
    reset_ai_gov_engine()


@pytest.mark.asyncio
async def test_ai_gov_reader_can_select_approved_gov_meta_views() -> None:
    async with ai_gov_readonly_session() as session:
        for view in (
            "gov_meta.data_quality_summary",
            "gov_meta.quarantine_summary",
            "gov_meta.dataset_publication_status",
            "gov_meta.pipeline_lineage",
            "gov_meta.worker_health",
            "gov_meta.pipeline_jobs_summary",
        ):
            res = await session.execute(text(f"SELECT 1 FROM {view} LIMIT 1"))
            res.fetchall()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "forbidden_table",
    [
        "app.student",
        "app.employee",
        "app.quarantine_record",
        "app.data_quality_issue",
        "gold.academic_summary",
        "gold.aggregate",
    ],
)
async def test_ai_gov_reader_denied_raw_and_gold_tables(forbidden_table: str) -> None:
    with pytest.raises((AppException, DBAPIError)):
        async with ai_gov_readonly_session() as session:
            await session.execute(text(f"SELECT 1 FROM {forbidden_table} LIMIT 1"))


@pytest.mark.asyncio
async def test_ai_gov_reader_denied_writes_and_enforces_timeout() -> None:
    with pytest.raises((AppException, DBAPIError)):
        async with ai_gov_readonly_session() as session:
            await session.execute(text("CREATE TEMP TABLE gov_probe(id int)"))

    with pytest.raises((AppException, DBAPIError)):
        async with ai_gov_readonly_session(timeout_ms=200) as session:
            await session.execute(text("SELECT pg_sleep(1)"))
