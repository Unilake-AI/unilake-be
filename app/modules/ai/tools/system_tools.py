"""AI System Monitoring Tools dành cho System Admin (`ADMIN`).

Chỉ cung cấp thông số kỹ thuật từ `gov_meta.worker_health` & `gov_meta.pipeline_jobs_summary`.
Không cho phép khai thác dữ liệu nghiệp vụ hay PII.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.access import AIAuthContext
from app.modules.ai.governance_access.pipeline_repository import (
    query_failed_jobs_summary,
    query_pipeline_health,
    query_worker_health,
)
from app.modules.ai.governance_access.quality_repository import GovernanceQueryResult

SysDomainFilter = Literal["academic", "admissions", "hr"]


class SystemPipelineArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    domain: SysDomainFilter | None = None
    limit: int = Field(default=100, ge=1, le=200)


class SystemWorkerArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    limit: int = Field(default=50, ge=1, le=200)


async def get_pipeline_health(
    session: AsyncSession,
    auth: AIAuthContext,
    args: SystemPipelineArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    res = await query_pipeline_health(session, domain=args.domain, limit=args.limit)
    return res, [dict(r) for r in res.rows]


async def get_worker_health(
    session: AsyncSession,
    auth: AIAuthContext,
    args: SystemWorkerArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    res = await query_worker_health(session, limit=args.limit)
    return res, [dict(r) for r in res.rows]


async def get_failed_jobs_summary(
    session: AsyncSession,
    auth: AIAuthContext,
    args: SystemPipelineArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    res = await query_failed_jobs_summary(session, domain=args.domain, limit=args.limit)
    return res, [dict(r) for r in res.rows]


async def recommend_system_review(
    session: AsyncSession,
    auth: AIAuthContext,
    args: SystemPipelineArgs,
) -> tuple[GovernanceQueryResult, list[dict[str, Any]]]:
    """Hỗ trợ giám sát kỹ thuật cho ADMIN (Rule Engine trên worker_health & failed_jobs, không lộ logs/credentials)."""
    from app.modules.ai.decision_engine.evidence import extract_evidence_ids
    from app.modules.ai.decision_engine.recommendation import build_recommendation
    from app.modules.ai.decision_engine.schemas import TriggeredRule
    from app.modules.ai.gold_access.publication_gate import PublicationGateStatus

    worker_res = await query_worker_health(session, limit=args.limit)
    failed_res = await query_failed_jobs_summary(session, domain=args.domain, limit=args.limit)
    combined_ev = worker_res.evidence + failed_res.evidence
    limitations = [
        "Chỉ dựa trên thông số kỹ thuật (heartbeat & mã lỗi đã redact); không tự tính tỷ lệ thất bại khi thiếu mẫu số tổng job.",
        "Ngưỡng cảnh báo kỹ thuật (heartbeat > 60s) mang tính thử nghiệm (exp-system-review-v1).",
    ]

    ev_ids = extract_evidence_ids(combined_ev)
    triggered: list[TriggeredRule] = []
    stale_workers = [
        str(w["worker_id"]) for w in worker_res.rows if (w.get("seconds_since_heartbeat") or 0) > 60
    ]
    if stale_workers:
        triggered.append(
            TriggeredRule(
                rule_id="SYS_STALE_WORKER_HEARTBEAT",
                domain="system",
                severity="HIGH",
                explanation=f"Phát hiện {len(stale_workers)} worker chậm heartbeat (>60s): {', '.join(stale_workers[:5])}.",
                recommended_action="Kiểm tra trạng thái container/process của Gold worker và kết nối cơ sở dữ liệu.",
                policy_version="exp-system-review-v1",
                evidence_references=ev_ids,
            )
        )
    if failed_res.rows:
        triggered.append(
            TriggeredRule(
                rule_id="SYS_FAILED_PIPELINE_JOBS",
                domain="system",
                severity="MEDIUM",
                explanation=f"Có {len(failed_res.rows)} Gold job đang ở trạng thái FAILED hoặc RETRY_WAIT.",
                recommended_action="Kiểm tra mã lỗi kỹ thuật và hàng đợi retry của pipeline.",
                policy_version="exp-system-review-v1",
                evidence_references=ev_ids,
            )
        )

    rec = build_recommendation(
        use_case_id="system_review",
        domain="system",
        target_object={
            "stale_worker_count": len(stale_workers),
            "failed_or_retry_jobs_count": len(failed_res.rows),
        },
        finding=(
            f"Hệ thống ghi nhận {len(triggered)} cảnh báo kỹ thuật cần kiểm tra."
            if triggered
            else "Chưa ghi nhận cảnh báo kỹ thuật bất thường từ worker và Gold job."
        ),
        policy_version="exp-system-review-v1",
        triggered_rules=triggered,
        evidence_references=ev_ids,
        limitations=limitations,
        scored=None,
    )
    status = (
        PublicationGateStatus.AVAILABLE if combined_ev else PublicationGateStatus.NO_MATCHING_DATA
    )
    return (
        GovernanceQueryResult(
            status=status,
            rows=(),
            evidence=combined_ev,
            limitations=tuple(limitations),
        ),
        [rec.model_dump()],
    )
