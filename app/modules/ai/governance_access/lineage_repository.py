"""Repository chỉ-đọc cho Pipeline Lineage (`gov_meta.pipeline_lineage`) — dành cho DATA_ADMIN."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.ai.access import AIAuthContext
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


async def query_dataset_lineage(
    session: AsyncSession,
    auth: AIAuthContext,
    *,
    dataset_id: int | None = None,
    domain: str | None = None,
    limit: int = MAX_GOV_ROWS,
) -> GovernanceQueryResult:
    spec = require_approved_gov_view("gov_meta.pipeline_lineage")
    bounded = max(1, min(limit, MAX_GOV_ROWS))
    limitations = (
        "Chỉ trả về các cạnh lineage tầng Bronze -> Silver -> Gold; chưa có cạnh GOLD -> BUSINESS_DB.",
    )
    where_parts = ["1 = 1"]
    params: dict[str, object] = {"limit": bounded}
    if dataset_id is not None:
        where_parts.append("dataset_id = :dataset_id")
        params["dataset_id"] = dataset_id
    if domain is not None:
        where_parts.append("domain = :domain")
        params["domain"] = domain
    sql = (
        "SELECT lineage_id, source_layer, source_name, target_layer, target_name, "
        "dataset_id, domain, observed_at "
        "FROM gov_meta.pipeline_lineage "
        f"WHERE {' AND '.join(where_parts)} "
        "ORDER BY observed_at DESC, lineage_id DESC LIMIT :limit"
    )
    try:
        res = await session.execute(text(sql), params)
        rows = [
            {
                **dict(r),
                "source_name": redact_sensitive_text(str(r.get("source_name") or "")),
                "target_name": redact_sensitive_text(str(r.get("target_name") or "")),
            }
            for r in res.mappings()
        ]
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn metadata lineage.",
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

    filters_applied = {"dataset_id": dataset_id, "domain": domain, "limit": bounded}
    evidence = [
        GovernanceEvidenceItem(
            source_type="GOVERNANCE_METADATA",
            view_key=spec.view_key,
            dataset_id=int(r["dataset_id"]) if r.get("dataset_id") is not None else None,
            domain=str(r["domain"]) if r.get("domain") is not None else None,
            observed_at=normalize_observed_at(r.get("observed_at")),
            filters_applied=filters_applied,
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
