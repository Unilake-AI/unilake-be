"""Unit & security tests for Phase 4 Governance Access & System Monitoring Tools."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.core.config import settings
from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access.authorization import AIAuthContext
from app.modules.ai.access.domain_scope import AuthorizedScope
from app.modules.ai.access.role_policy import ROLE_CAPABILITIES, ROLE_DATA_SOURCES
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus
from app.modules.ai.governance_access.connection import ai_gov_readonly_session, reset_ai_gov_engine
from app.modules.ai.governance_access.registry import redact_sensitive_text
from app.modules.ai.schemas import AnalyticsQueryRequest
from app.modules.ai.service import execute_analytics_tool


class _FakeMappingsResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeGovSession:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.last_params: dict[str, Any] | None = None

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        self.last_params = params
        return _FakeMappingsResult(self._rows)


def _role_auth(role: RoleCode, domain: str | None = None, ds_ids: frozenset[int] = frozenset()) -> AIAuthContext:
    scopes = (
        (
            AuthorizedScope(
                role=role,
                domain=domain,
                department_id=100,
                dataset_ids=ds_ids,
                capabilities=ROLE_CAPABILITIES[role],
            ),
        )
        if domain
        else ()
    )
    return AIAuthContext(
        user_id=1,
        roles=frozenset({role}),
        allowed_domains=frozenset({domain}) if domain else frozenset(),
        department_ids=frozenset({100}) if domain else frozenset(),
        allowed_dataset_ids=ds_ids,
        authorized_scopes=scopes,
        allowed_capabilities=ROLE_CAPABILITIES[role],
        allowed_data_sources=ROLE_DATA_SOURCES[role],
    )


def test_redact_sensitive_text_strips_secrets_and_pii() -> None:
    raw = (
        "Failed connecting postgresql+asyncpg://user:secret@localhost:5432/unilake "
        "password=my_pass email=sv@uni.edu.vn phone=0912345678"
    )
    redacted = redact_sensitive_text(raw)
    assert redacted is not None
    assert "secret" not in redacted
    assert "my_pass" not in redacted
    assert "sv@uni.edu.vn" not in redacted
    assert "0912345678" not in redacted
    assert "[REDACTED_DB_URL]" in redacted
    assert "[REDACTED_EMAIL]" in redacted
    assert "[REDACTED_PHONE]" in redacted


@pytest.mark.asyncio
async def test_gov_connection_fails_closed_when_password_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "ai_gov_db_password", "")
    reset_ai_gov_engine()
    with pytest.raises(AppException) as exc:
        async with ai_gov_readonly_session():
            pass
    assert exc.value.code == "AI_GOV_CONFIG_MISSING"
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_data_admin_can_read_governance_metadata_with_governance_evidence() -> None:
    data_admin = _role_auth(RoleCode.DATA_ADMIN)
    session = _FakeGovSession(
        [
            {
                "dataset_id": 10,
                "department_id": 100,
                "domain": "academic",
                "status": "ASSIGNED",
                "issue_count": 5,
                "latest_updated_at": datetime.now(UTC),
            }
        ]
    )
    resp = await execute_analytics_tool(
        session,  # type: ignore[arg-type]
        data_admin,
        AnalyticsQueryRequest(tool_name="get_data_quality_summary", arguments={}),
        request_id="req-gov-1",
    )
    assert resp.status == PublicationGateStatus.AVAILABLE
    assert resp.evidence[0].source_type == "GOVERNANCE_METADATA"  # type: ignore[union-attr]
    assert session.last_params is not None
    assert "allowed_ids" not in session.last_params


@pytest.mark.asyncio
async def test_staff_scoped_to_own_datasets_and_denied_lineage() -> None:
    staff = _role_auth(RoleCode.ACADEMIC_STAFF, domain="academic", ds_ids=frozenset({10}))
    session = _FakeGovSession([])

    # Staff được gọi get_quarantine_summary nhưng bị khóa chặt vào dataset_id={10}
    resp = await execute_analytics_tool(
        session,  # type: ignore[arg-type]
        staff,
        AnalyticsQueryRequest(tool_name="get_quarantine_summary", arguments={"domain": "academic"}),
        request_id="req-staff-q",
    )
    assert resp.status == PublicationGateStatus.NO_MATCHING_DATA
    assert session.last_params is not None
    assert session.last_params["allowed_ids"] == [10]

    # Staff bị chặn khi hỏi domain khác
    with pytest.raises(AppException) as exc_cross:
        await execute_analytics_tool(
            session,  # type: ignore[arg-type]
            staff,
            AnalyticsQueryRequest(tool_name="get_quarantine_summary", arguments={"domain": "hr"}),
            request_id="req-staff-cross",
        )
    assert exc_cross.value.code == "FORBIDDEN"

    # Staff bị chặn gọi get_dataset_lineage (chỉ DATA_ADMIN)
    with pytest.raises(AppException) as exc_lin:
        await execute_analytics_tool(
            session,  # type: ignore[arg-type]
            staff,
            AnalyticsQueryRequest(tool_name="get_dataset_lineage", arguments={}),
            request_id="req-staff-lin",
        )
    assert exc_lin.value.code == "FORBIDDEN"


@pytest.mark.asyncio
async def test_system_admin_reads_system_metrics_and_denied_business_gold() -> None:
    admin = _role_auth(RoleCode.ADMIN)
    session = _FakeGovSession(
        [{"worker_id": "gold-worker-1", "heartbeat_at": datetime.now(UTC), "seconds_since_heartbeat": 3}]
    )
    resp = await execute_analytics_tool(
        session,  # type: ignore[arg-type]
        admin,
        AnalyticsQueryRequest(tool_name="get_worker_health", arguments={}),
        request_id="req-sys-1",
    )
    assert resp.status == PublicationGateStatus.AVAILABLE
    assert resp.evidence[0].source_type == "SYSTEM_METRICS"  # type: ignore[union-attr]

    # System Admin bị chặn đọc Business Gold & Governance Lineage
    for forbidden_tool in ("get_student_distribution", "get_dataset_lineage"):
        with pytest.raises(AppException) as exc:
            await execute_analytics_tool(
                session,  # type: ignore[arg-type]
                admin,
                AnalyticsQueryRequest(tool_name=forbidden_tool, arguments={}),
                request_id="req-sys-deny",
            )
        assert exc.value.code == "FORBIDDEN"


@pytest.mark.asyncio
async def test_viewer_denied_governance_and_system_tools() -> None:
    viewer = _role_auth(RoleCode.VIEWER, domain="academic", ds_ids=frozenset({10}))
    session = _FakeGovSession([])
    for forbidden_tool in ("get_data_quality_summary", "get_dataset_lineage", "get_pipeline_health"):
        with pytest.raises(AppException) as exc:
            await execute_analytics_tool(
                session,  # type: ignore[arg-type]
                viewer,
                AnalyticsQueryRequest(tool_name=forbidden_tool, arguments={}),
                request_id="req-v-deny",
            )
        assert exc.value.code == "FORBIDDEN"
