"""Repository chỉ-đọc cho Dataset Publication Status (`gov_meta.dataset_publication_status`)."""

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
    resolve_gov_dataset_filter,
)
from app.modules.ai.governance_access.registry import (
    redact_sensitive_text,
    require_approved_gov_view,
)


async def query_dataset_publication_status(
    session: AsyncSession,
    auth: AIAuthContext,
    *,
    domain: str | None = None,
    dataset_id: int | None = None,
    limit: int = MAX_GOV_ROWS,
) -> GovernanceQueryResult:
    spec = require_approved_gov_view("gov_meta.dataset_publication_status")
    is_data_admin, allowed_ids = resolve_gov_dataset_filter(
        auth, domain=domain, dataset_id=dataset_id
    )
    bounded = max(1, min(limit, MAX_GOV_ROWS))
    limitations = (
        "Trạng thái xuất bản được tổng hợp từ pipeline metadata (cleaning_run, gold_job, gold_sync_job), không phải số liệu nghiệp vụ Gold.",
    )

    if not is_data_admin and not allowed_ids:
        return GovernanceQueryResult(
            status=PublicationGateStatus.NO_MATCHING_DATA,
            rows=(),
            evidence=[],
            limitations=limitations,
        )

    where_parts = ["1 = 1"]
    params: dict[str, object] = {"limit": bounded}
    if domain is not None:
        where_parts.append("domain = :domain")
        params["domain"] = domain
    if allowed_ids is not None:
        where_parts.append("dataset_id = ANY(:allowed_ids)")
        params["allowed_ids"] = allowed_ids
    sql = (
        "SELECT dataset_id, domain, entity, cleaning_run_id, cleaning_status, "
        "publication_status, records_read, records_passed, records_quarantined, "
        "records_published, silver_snapshot_id, cleaning_error_code, "
        "gold_job_id, gold_job_status, gold_sync_status, observed_at "
        "FROM gov_meta.dataset_publication_status "
        f"WHERE {' AND '.join(where_parts)} "
        "ORDER BY observed_at DESC LIMIT :limit"
    )
    try:
        res = await session.execute(text(sql), params)
        rows = [
            {
                **dict(r),
                "cleaning_error_code": redact_sensitive_text(r.get("cleaning_error_code")),
            }
            for r in res.mappings()
        ]
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn trạng thái xuất bản dataset.",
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

    filters_applied = {"domain": domain, "dataset_id": dataset_id, "limit": bounded}
    evidence = [
        GovernanceEvidenceItem(
            source_type="GOVERNANCE_METADATA",
            view_key=spec.view_key,
            dataset_id=int(r["dataset_id"]),
            domain=str(r["domain"]),
            job_id=str(r["gold_job_id"]) if r.get("gold_job_id") else None,
            cleaning_run_id=str(r["cleaning_run_id"]),
            snapshot_id=str(r["silver_snapshot_id"]) if r.get("silver_snapshot_id") else None,
            error_code=r.get("cleaning_error_code"),
            metric_value=int(r["records_published"])
            if r.get("records_published") is not None
            else None,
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
