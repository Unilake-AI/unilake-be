"""AI Analytics Tools cho lĩnh vực Tuyển sinh (Admissions) đọc từ `gold.admissions_summary`.

Toàn bộ entity, metric và dimension đối chiếu trực tiếp với `gold_engine.py:30-31`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.access import AIAuthContext
from app.modules.ai.gold_access.repository import GoldQueryResult, query_gold_metric

ApplicationGroupBy = Literal[
    "gender",
    "province",
    "program_id",
    "admission_year_id",
    "admission_method_id",
    "admission_status",
]

_GROUP_BY_ENTITY: dict[ApplicationGroupBy, str] = {
    "gender": "applicant",
    "province": "applicant",
    "program_id": "admission",
    "admission_year_id": "admission",
    "admission_method_id": "admission",
    "admission_status": "admission",
}


class ApplicationDistributionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    group_by: ApplicationGroupBy
    dataset_id: int | None = Field(default=None, gt=0)
    scope: str | None = Field(default=None, min_length=1, max_length=120)
    limit: int = Field(default=100, ge=1, le=500)


class AdmissionStatusSummaryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dataset_id: int | None = Field(default=None, gt=0)
    scope: str | None = Field(default=None, min_length=1, max_length=120)
    limit: int = Field(default=100, ge=1, le=500)


async def get_application_distribution(
    session: AsyncSession,
    auth: AIAuthContext,
    args: ApplicationDistributionArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Trả về phân bố hồ sơ/thí sinh theo từng scope từ `gold.admissions_summary`."""
    entity = _GROUP_BY_ENTITY[args.group_by]
    metric = f"record_count_by_{args.group_by}"
    query_result = await query_gold_metric(
        session,
        auth,
        dataset_key="gold.admissions_summary",
        entity=entity,
        metric=metric,
        dimension=args.group_by,
        dataset_id=args.dataset_id,
        scope=args.scope,
        counting_unit=f"{entity}_records_per_scope",
        limit=args.limit,
    )
    data = [
        {
            "dataset_id": int(row["dataset_id"]),
            "scope": str(row["scope"]),
            "entity": entity,
            "group_by": args.group_by,
            "group_value": (row.get("dimensions") or {}).get(args.group_by),
            "record_count": int(row["value"]),
            "gold_snapshot_id": str(row["gold_snapshot_id"]),
            "published_at": row["finished_at"],
        }
        for row in query_result.rows
    ]
    return query_result, data


async def get_admission_status_summary(
    session: AsyncSession,
    auth: AIAuthContext,
    args: AdmissionStatusSummaryArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Trả về tổng hợp trạng thái xét tuyển theo từng scope từ `gold.admissions_summary`."""
    return await get_application_distribution(
        session,
        auth,
        ApplicationDistributionArgs(
            group_by="admission_status",
            dataset_id=args.dataset_id,
            scope=args.scope,
            limit=args.limit,
        ),
    )


async def recommend_admissions_review(
    session: AsyncSession,
    auth: AIAuthContext,
    args: AdmissionStatusSummaryArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Hỗ trợ ra quyết định Tuyển sinh (Statistical Analysis + Rule Engine trên `gold.admissions_summary`).

    Không tính tỷ lệ hoàn thành chỉ tiêu (thiếu `admission_quota`) và không tạo confirmation rate.
    """
    from app.modules.ai.decision_engine.evidence import extract_evidence_ids
    from app.modules.ai.decision_engine.recommendation import build_recommendation
    from app.modules.ai.decision_engine.schemas import TriggeredRule
    from app.modules.ai.decision_engine.statistics import distribution_summary

    status_res, status_rows = await get_admission_status_summary(session, auth, args)
    limitations = list(status_res.limitations) + [
        "Gold chưa có dữ liệu chỉ tiêu tuyển sinh (admission_quota) và trạng thái xác nhận nhập học (enrollment_status); "
        "không tính tỷ lệ hoàn thành chỉ tiêu, không tạo confirmation rate và không dự báo.",
        "Ngưỡng cảnh báo mang tính thử nghiệm (exp-admissions-review-v1), không phải quy định chính thức.",
    ]
    if not status_rows:
        return status_res, []

    ev_ids = extract_evidence_ids(status_res.evidence)
    # Phân tích theo từng scope riêng lẻ (không cộng gộp cross-scope)
    by_scope: dict[str, dict[str, int]] = {}
    for row in status_rows:
        sc = str(row["scope"])
        val = str(row.get("group_value") or "UNKNOWN")
        by_scope.setdefault(sc, {})[val] = int(row["record_count"])

    recommendations: list[dict[str, Any]] = []
    for scope_name, counts in sorted(by_scope.items()):
        dist = distribution_summary(counts)
        triggered: list[TriggeredRule] = []
        pending_share = dist["shares_pct"].get("PENDING") or dist["shares_pct"].get("SUBMITTED")
        if pending_share is not None and pending_share >= 30.0:
            triggered.append(
                TriggeredRule(
                    rule_id="ADM_HIGH_PENDING_SHARE",
                    domain="admissions",
                    severity="MEDIUM",
                    explanation=f"Scope {scope_name} có tỷ trọng hồ sơ chờ xử lý {pending_share}% (>= ngưỡng thử nghiệm 30%).",
                    recommended_action="Rà soát tiến độ xét duyệt hồ sơ đang chờ xử lý trong đợt tuyển sinh.",
                    policy_version="exp-admissions-review-v1",
                    evidence_references=ev_ids,
                )
            )
        rec = build_recommendation(
            use_case_id="admissions_review",
            domain="admissions",
            target_object={"scope": scope_name, "distribution": dist},
            finding=f"Phân bố trạng thái hồ sơ tuyển sinh tại scope {scope_name} (tổng {dist['total']} bản ghi).",
            policy_version="exp-admissions-review-v1",
            triggered_rules=triggered,
            evidence_references=ev_ids,
            limitations=list(dict.fromkeys(limitations)),
            scored=None,
        )
        recommendations.append(rec.model_dump())

    return (
        GoldQueryResult(
            status=status_res.status,
            rows=status_res.rows,
            evidence=status_res.evidence,
            limitations=tuple(dict.fromkeys(limitations)),
            freshness_warning=status_res.freshness_warning,
        ),
        recommendations,
    )
