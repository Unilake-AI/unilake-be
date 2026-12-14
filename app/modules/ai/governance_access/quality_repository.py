"""Repository chỉ-đọc cho Data Quality & Quarantine Summary (`gov_meta.*`).

- `DATA_ADMIN`: được xem toàn bộ 3 domain.
- `*_STAFF`: chỉ xem được các `dataset_id` nằm trong `auth.allowed_dataset_ids`.
- Không bao giờ đọc raw quarantine payloads hay user-entered descriptions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access import AIAuthContext
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus
from app.modules.ai.governance_access.evidence import (
    GovernanceEvidenceItem,
    normalize_observed_at,
)
from app.modules.ai.governance_access.registry import (
    redact_sensitive_text,
    require_approved_gov_view,
)

MAX_GOV_ROWS = 200


@dataclass(frozen=True)
class GovernanceQueryResult:
    status: PublicationGateStatus
    rows: tuple[dict[str, Any], ...]
    evidence: list[GovernanceEvidenceItem]
    limitations: tuple[str, ...]


def resolve_gov_dataset_filter(
    auth: AIAuthContext,
    *,
    domain: str | None,
    dataset_id: int | None,
) -> tuple[bool, list[int] | None]:
    """Xác định phạm vi lọc dataset: DATA_ADMIN không bị giới hạn phòng ban, Staff bị khóa theo scope."""
    if RoleCode.DATA_ADMIN in auth.roles:
        return True, [dataset_id] if dataset_id is not None else None

    # Staff chỉ được đọc trong đúng domain & dataset_id thuộc phòng ban của mình
    if domain is not None:
        auth.require_domain(domain)
    if dataset_id is not None:
        auth.require_dataset(dataset_id)
        return False, [dataset_id]

    scoped_ids = (
        sorted(auth.dataset_ids_for_domain(domain)) if domain else sorted(auth.allowed_dataset_ids)
    )
    return False, scoped_ids


async def query_data_quality_summary(
    session: AsyncSession,
    auth: AIAuthContext,
    *,
    domain: str | None = None,
    dataset_id: int | None = None,
    limit: int = MAX_GOV_ROWS,
) -> GovernanceQueryResult:
    spec = require_approved_gov_view("gov_meta.data_quality_summary")
    is_data_admin, allowed_ids = resolve_gov_dataset_filter(
        auth, domain=domain, dataset_id=dataset_id
    )
    bounded = max(1, min(limit, MAX_GOV_ROWS))
    limitations = (
        "Chỉ trả về số lượng tổng hợp theo trạng thái issue; đã loại trừ tiêu đề và mô tả tự do để bảo vệ PII.",
    )

    if not is_data_admin and not allowed_ids:
        return GovernanceQueryResult(
            status=PublicationGateStatus.NO_MATCHING_DATA,
            rows=(),
            evidence=[],
            limitations=limitations,
        )

    where_parts = ["1 = 1"]
    params: dict[str, Any] = {"limit": bounded}
    if domain is not None:
        where_parts.append("domain = :domain")
        params["domain"] = domain
    if allowed_ids is not None:
        where_parts.append("dataset_id = ANY(:allowed_ids)")
        params["allowed_ids"] = allowed_ids
    sql = (
        "SELECT dataset_id, department_id, domain, status, issue_count, latest_updated_at "
        "FROM gov_meta.data_quality_summary "
        f"WHERE {' AND '.join(where_parts)} "
        "ORDER BY issue_count DESC, dataset_id ASC LIMIT :limit"
    )
    try:
        res = await session.execute(text(sql), params)
        rows = [dict(r) for r in res.mappings()]
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn metadata chất lượng dữ liệu.",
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
            metric_value=int(r["issue_count"]),
            observed_at=normalize_observed_at(r.get("latest_updated_at")),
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


async def query_quarantine_summary(
    session: AsyncSession,
    auth: AIAuthContext,
    *,
    domain: str | None = None,
    dataset_id: int | None = None,
    limit: int = MAX_GOV_ROWS,
) -> GovernanceQueryResult:
    spec = require_approved_gov_view("gov_meta.quarantine_summary")
    is_data_admin, allowed_ids = resolve_gov_dataset_filter(
        auth, domain=domain, dataset_id=dataset_id
    )
    bounded = max(1, min(limit, MAX_GOV_ROWS))
    limitations = (
        "Chỉ trả về số lượng bản ghi bị cách ly theo error_code; không lộ raw quarantine payload hay dữ liệu cá nhân.",
    )

    if not is_data_admin and not allowed_ids:
        return GovernanceQueryResult(
            status=PublicationGateStatus.NO_MATCHING_DATA,
            rows=(),
            evidence=[],
            limitations=limitations,
        )

    where_parts = ["1 = 1"]
    params: dict[str, Any] = {"limit": bounded}
    if domain is not None:
        where_parts.append("domain = :domain")
        params["domain"] = domain
    if allowed_ids is not None:
        where_parts.append("dataset_id = ANY(:allowed_ids)")
        params["allowed_ids"] = allowed_ids
    sql = (
        "SELECT dataset_id, domain, cleaning_run_id, publication_status, "
        "error_code, quarantined_record_count, observed_at "
        "FROM gov_meta.quarantine_summary "
        f"WHERE {' AND '.join(where_parts)} "
        "ORDER BY quarantined_record_count DESC, dataset_id ASC LIMIT :limit"
    )
    try:
        res = await session.execute(text(sql), params)
        rows = [
            {**dict(r), "error_code": redact_sensitive_text(str(r.get("error_code") or ""))}
            for r in res.mappings()
        ]
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn metadata quarantine.",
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
            cleaning_run_id=str(r["cleaning_run_id"]),
            error_code=r["error_code"],
            metric_value=int(r["quarantined_record_count"]),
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
