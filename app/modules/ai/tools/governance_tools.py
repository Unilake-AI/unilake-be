"""AI Governance Tools (Data Quality, Quarantine, Publication Status, Lineage).

Chỉ đọc metadata đã chiếu lọc từ `gov_meta.*` qua `ai_governance_reader`.
Không cho phép AI sửa dữ liệu, phê duyệt mapping hay đổi trạng thái xuất bản.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.access import AIAuthContext
from app.modules.ai.governance_access.lineage_repository import query_dataset_lineage
from app.modules.ai.governance_access.metadata_repository import query_dataset_publication_status
from app.modules.ai.governance_access.quality_repository import (
    GovernanceQueryResult,
    query_data_quality_summary,
    query_quarantine_summary,
)

GovDomainFilter = Literal["academic", "admissions", "hr"]


class GovernanceScopedArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    domain: GovDomainFilter | None = None
    dataset_id: int | None = Field(default=None, gt=0)
    limit: int = Field(default=100, ge=1, le=200)


async def get_data_quality_summary(
    session: AsyncSession,
    auth: AIAuthContext,
    args: GovernanceScopedArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    res = await query_data_quality_summary(
        session, auth, domain=args.domain, dataset_id=args.dataset_id, limit=args.limit
    )
    return res, [dict(r) for r in res.rows]


async def get_quarantine_summary(
    session: AsyncSession,
    auth: AIAuthContext,
    args: GovernanceScopedArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    res = await query_quarantine_summary(
        session, auth, domain=args.domain, dataset_id=args.dataset_id, limit=args.limit
    )
    return res, [dict(r) for r in res.rows]


async def get_dataset_publication_status(
    session: AsyncSession,
    auth: AIAuthContext,
    args: GovernanceScopedArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    res = await query_dataset_publication_status(
        session, auth, domain=args.domain, dataset_id=args.dataset_id, limit=args.limit
    )
    return res, [dict(r) for r in res.rows]


async def get_dataset_lineage(
    session: AsyncSession,
    auth: AIAuthContext,
    args: GovernanceScopedArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    res = await query_dataset_lineage(
        session, auth, dataset_id=args.dataset_id, domain=args.domain, limit=args.limit
    )
    return res, [dict(r) for r in res.rows]


async def recommend_dataset_review(
    session: AsyncSession,
    auth: AIAuthContext,
    args: GovernanceScopedArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    """Use Case B: Đề xuất dataset cần rà soát chất lượng/xuất bản cho DATA_ADMIN (chỉ dùng Rule Engine)."""
    from app.modules.ai.decision_engine.evidence import extract_evidence_ids
    from app.modules.ai.decision_engine.recommendation import build_recommendation
    from app.modules.ai.decision_engine.registry import DECISION_USE_CASE_REGISTRY
    from app.modules.ai.decision_engine.rule_engine import evaluate_rules
    from app.modules.ai.gold_access.publication_gate import PublicationGateStatus

    spec = DECISION_USE_CASE_REGISTRY["governance_dataset_review"]
    dq_res = await query_data_quality_summary(
        session, auth, domain=args.domain, dataset_id=args.dataset_id, limit=args.limit
    )
    q_res = await query_quarantine_summary(
        session, auth, domain=args.domain, dataset_id=args.dataset_id, limit=args.limit
    )
    pub_res = await query_dataset_publication_status(
        session, auth, domain=args.domain, dataset_id=args.dataset_id, limit=args.limit
    )

    combined_evidence = dq_res.evidence + q_res.evidence + pub_res.evidence
    limitations = [
        "Chưa có mẫu số tổng dòng chuẩn hóa và metadata mức độ nghiêm trọng (severity); "
        "chỉ sử dụng Rule Engine (không dùng MCDA, không tự tính tỷ lệ lỗi).",
        "Không mặc định dataset có nhiều bản ghi lỗi hơn sẽ có mức độ ảnh hưởng lớn hơn.",
    ]

    # Tổng hợp tín hiệu thực tế theo dataset_id
    by_dataset: dict[int, dict[str, Any]] = {}
    for r in dq_res.rows:
        ds_id = int(r["dataset_id"])
        entry = by_dataset.setdefault(
            ds_id,
            {
                "dataset_id": ds_id,
                "domain": r.get("domain"),
                "open_issue_count": 0,
                "quarantined_record_count": 0,
                "has_blocked_or_failed_publication": False,
            },
        )
        if str(r.get("status") or "").upper() != "VERIFIED":
            entry["open_issue_count"] += int(r.get("issue_count") or 0)

    for r in q_res.rows:
        ds_id = int(r["dataset_id"])
        entry = by_dataset.setdefault(
            ds_id,
            {
                "dataset_id": ds_id,
                "domain": r.get("domain"),
                "open_issue_count": 0,
                "quarantined_record_count": 0,
                "has_blocked_or_failed_publication": False,
            },
        )
        entry["quarantined_record_count"] += int(r.get("quarantined_record_count") or 0)

    for r in pub_res.rows:
        ds_id = int(r["dataset_id"])
        entry = by_dataset.setdefault(
            ds_id,
            {
                "dataset_id": ds_id,
                "domain": r.get("domain"),
                "open_issue_count": 0,
                "quarantined_record_count": 0,
                "has_blocked_or_failed_publication": False,
            },
        )
        statuses = {
            str(r.get("publication_status") or "").upper(),
            str(r.get("gold_job_status") or "").upper(),
            str(r.get("gold_sync_status") or "").upper(),
        }
        if statuses & {"BLOCKED", "FAILED"}:
            entry["has_blocked_or_failed_publication"] = True

    ev_ids = extract_evidence_ids(combined_evidence)
    recommendations: list[dict[str, Any]] = []
    for ds_id, metrics in sorted(by_dataset.items()):
        triggered = evaluate_rules(metrics, spec.rule_set, evidence_references=ev_ids)
        if not triggered:
            continue
        rec = build_recommendation(
            use_case_id=spec.use_case_id,
            domain=spec.domain,
            target_object={"dataset_id": ds_id, "domain": metrics["domain"]},
            finding=f"Dataset {ds_id} kích hoạt {len(triggered)} cảnh báo quản trị dữ liệu cần rà soát.",
            policy_version=spec.policy_version,
            triggered_rules=triggered,
            evidence_references=ev_ids,
            limitations=limitations,
            scored=None,
        )
        recommendations.append(rec.model_dump())

    status = (
        PublicationGateStatus.AVAILABLE
        if recommendations or combined_evidence
        else PublicationGateStatus.NO_MATCHING_DATA
    )
    return (
        GovernanceQueryResult(
            status=status,
            rows=(),
            evidence=combined_evidence,
            limitations=tuple(limitations),
        ),
        recommendations,
    )


async def recommend_staff_data_review(
    session: AsyncSession,
    auth: AIAuthContext,
    args: GovernanceScopedArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    """Hỗ trợ tác nghiệp Staff: kiểm tra dataset lỗi/quarantine/blocked trong đúng phạm vi dataset của Staff."""
    res, recs = await recommend_dataset_review(session, auth, args)
    for rec in recs:
        rec["use_case_id"] = "staff_data_review"
        rec["policy_version"] = "exp-staff-data-review-v1"
    return res, recs
