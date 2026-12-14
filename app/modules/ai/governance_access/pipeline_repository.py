"""Repository chỉ-đọc cho System Monitoring (`gov_meta.worker_health`, `gov_meta.pipeline_jobs_summary`).

Chỉ dành cho System Admin (`ADMIN`), không cung cấp dữ liệu nghiệp vụ hay PII.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus
from app.modules.ai.governance_access.evidence import (
    GovernanceEvidenceItem,
    normalize_observed_at,
)
from app.modules.ai.governance_access.quality_repository import (
    MAX_GOV_ROWS,
    GovernanceQueryResult,
)
from app.modules.ai.governance_access.registry import (
    redact_sensitive_text,
    require_approved_gov_view,
)


async def query_worker_health(
    session: AsyncSession,
    *,
    limit: int = MAX_GOV_ROWS,
) -> GovernanceQueryResult:
    spec = require_approved_gov_view("gov_meta.worker_health")
    bounded = max(1, min(limit, MAX_GOV_ROWS))
    limitations = (
        "Chỉ trả về thông số kỹ thuật heartbeat của worker, không chứa dữ liệu nghiệp vụ.",
    )
    sql = """
        SELECT worker_id, heartbeat_at, seconds_since_heartbeat
        FROM gov_meta.worker_health
        ORDER BY heartbeat_at DESC
        LIMIT :limit
    """
    try:
        res = await session.execute(text(sql), {"limit": bounded})
        rows = [dict(r) for r in res.mappings()]
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn trạng thái worker.",
            code="SOURCE_UNAVAILABLE",
            status_code=503,
        ) from exc

    if not rows:
        return GovernanceQueryResult(
            status=PublicationGateStatus.NO_MATCHING_DATA,
            rows=(),
            evidence=[],
            limitations=limitations,
        )

    evidence = [
        GovernanceEvidenceItem(
            source_type="SYSTEM_METRICS",
            view_key=spec.view_key,
            metric_value=int(r["seconds_since_heartbeat"])
            if r.get("seconds_since_heartbeat") is not None
            else None,
            observed_at=normalize_observed_at(r.get("heartbeat_at")),
            filters_applied={"limit": bounded},
            limitations=list(limitations),
        )
        for r in rows
    ]
    return GovernanceQueryResult(
        status=PublicationGateStatus.AVAILABLE,
        rows=tuple(rows),
        evidence=evidence,
        limitations=limitations,
    )


async def query_pipeline_health(
    session: AsyncSession,
    *,
    domain: str | None = None,
    limit: int = MAX_GOV_ROWS,
) -> GovernanceQueryResult:
    spec = require_approved_gov_view("gov_meta.pipeline_jobs_summary")
    bounded = max(1, min(limit, MAX_GOV_ROWS))
    limitations = (
        "Tổng hợp số lượng job theo trạng thái kỹ thuật; không chứa error_report chưa lọc.",
    )
    where_parts = ["1 = 1"]
    params: dict[str, object] = {"limit": bounded}
    if domain is not None:
        where_parts.append("domain = :domain")
        params["domain"] = domain
    sql = (
        "SELECT status, COUNT(*)::BIGINT AS job_count, MAX(created_at) AS latest_created_at "
        "FROM gov_meta.pipeline_jobs_summary "
        f"WHERE {' AND '.join(where_parts)} "
        "GROUP BY status ORDER BY job_count DESC LIMIT :limit"
    )
    try:
        res = await session.execute(text(sql), params)
        rows = [dict(r) for r in res.mappings()]
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn sức khỏe pipeline.",
            code="SOURCE_UNAVAILABLE",
            status_code=503,
        ) from exc

    if not rows:
        return GovernanceQueryResult(
            status=PublicationGateStatus.NO_MATCHING_DATA,
            rows=(),
            evidence=[],
            limitations=limitations,
        )

    evidence = [
        GovernanceEvidenceItem(
            source_type="SYSTEM_METRICS",
            view_key=spec.view_key,
            domain=domain,
            metric_value=int(r["job_count"]),
            observed_at=normalize_observed_at(r.get("latest_created_at")),
            filters_applied={"domain": domain, "limit": bounded},
            limitations=list(limitations),
        )
        for r in rows
    ]
    return GovernanceQueryResult(
        status=PublicationGateStatus.AVAILABLE,
        rows=tuple(rows),
        evidence=evidence,
        limitations=limitations,
    )


async def query_failed_jobs_summary(
    session: AsyncSession,
    *,
    domain: str | None = None,
    limit: int = MAX_GOV_ROWS,
) -> GovernanceQueryResult:
    spec = require_approved_gov_view("gov_meta.pipeline_jobs_summary")
    bounded = max(1, min(limit, MAX_GOV_ROWS))
    limitations = (
        "Chỉ trả về mã lỗi kỹ thuật đã redact, không trả về raw payload hay stacktrace.",
    )
    where_parts = ["status IN ('FAILED', 'RETRY_WAIT')"]
    params: dict[str, object] = {"limit": bounded}
    if domain is not None:
        where_parts.append("domain = :domain")
        params["domain"] = domain
    sql = (
        "SELECT job_id, dataset_id, domain, status, attempt_number, error_code, created_at, finished_at "
        "FROM gov_meta.pipeline_jobs_summary "
        f"WHERE {' AND '.join(where_parts)} "
        "ORDER BY created_at DESC LIMIT :limit"
    )
    try:
        res = await session.execute(text(sql), params)
        rows = [
            {**dict(r), "error_code": redact_sensitive_text(r.get("error_code"))}
            for r in res.mappings()
        ]
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn danh sách job lỗi.",
            code="SOURCE_UNAVAILABLE",
            status_code=503,
        ) from exc

    if not rows:
        return GovernanceQueryResult(
            status=PublicationGateStatus.NO_MATCHING_DATA,
            rows=(),
            evidence=[],
            limitations=limitations,
        )

    evidence = [
        GovernanceEvidenceItem(
            source_type="SYSTEM_METRICS",
            view_key=spec.view_key,
            dataset_id=int(r["dataset_id"]) if r.get("dataset_id") is not None else None,
            domain=str(r["domain"]) if r.get("domain") else None,
            job_id=str(r["job_id"]),
            error_code=r.get("error_code"),
            metric_value=int(r["attempt_number"]),
            observed_at=normalize_observed_at(r.get("finished_at") or r.get("created_at")),
            filters_applied={"domain": domain, "limit": bounded},
            limitations=list(limitations),
        )
        for r in rows
    ]
    return GovernanceQueryResult(
        status=PublicationGateStatus.AVAILABLE,
        rows=tuple(rows),
        evidence=evidence,
        limitations=limitations,
    )
