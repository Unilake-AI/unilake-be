"""AI Analytics Tools cho lĩnh vực Nhân sự (HR) đọc từ `gold.hr_summary`.

Toàn bộ entity, metric và dimension đối chiếu trực tiếp với `gold_engine.py:18-20`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.access import AIAuthContext
from app.modules.ai.gold_access.repository import GoldQueryResult, query_gold_metric

EmployeeGroupBy = Literal["gender", "employee_status", "birth_year"]
LecturerGroupBy = Literal["academic_degree", "academic_title"]
AssignmentGroupBy = Literal["department_id", "position_id", "assignment_status"]


class EmployeeDistributionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    group_by: EmployeeGroupBy
    dataset_id: int | None = Field(default=None, gt=0)
    scope: str | None = Field(default=None, min_length=1, max_length=120)
    limit: int = Field(default=100, ge=1, le=500)


class LecturerDistributionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    group_by: LecturerGroupBy
    dataset_id: int | None = Field(default=None, gt=0)
    scope: str | None = Field(default=None, min_length=1, max_length=120)
    limit: int = Field(default=100, ge=1, le=500)


class AssignmentDistributionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    group_by: AssignmentGroupBy
    dataset_id: int | None = Field(default=None, gt=0)
    scope: str | None = Field(default=None, min_length=1, max_length=120)
    limit: int = Field(default=100, ge=1, le=500)


async def _run_hr_distribution(
    session: AsyncSession,
    auth: AIAuthContext,
    *,
    entity: str,
    group_by: str,
    dataset_id: int | None,
    scope: str | None,
    limit: int,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    metric = f"record_count_by_{group_by}"
    query_result = await query_gold_metric(
        session,
        auth,
        dataset_key="gold.hr_summary",
        entity=entity,
        metric=metric,
        dimension=group_by,
        dataset_id=dataset_id,
        scope=scope,
        counting_unit=f"{entity}_records_per_scope",
        limit=limit,
    )
    data = [
        {
            "dataset_id": int(row["dataset_id"]),
            "scope": str(row["scope"]),
            "entity": entity,
            "group_by": group_by,
            "group_value": (row.get("dimensions") or {}).get(group_by),
            "record_count": int(row["value"]),
            "gold_snapshot_id": str(row["gold_snapshot_id"]),
            "published_at": row["finished_at"],
        }
        for row in query_result.rows
    ]
    return query_result, data


async def get_employee_distribution(
    session: AsyncSession,
    auth: AIAuthContext,
    args: EmployeeDistributionArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Trả về phân bố nhân sự theo từng scope từ `gold.hr_summary`."""
    return await _run_hr_distribution(
        session,
        auth,
        entity="employee",
        group_by=args.group_by,
        dataset_id=args.dataset_id,
        scope=args.scope,
        limit=args.limit,
    )


async def get_lecturer_distribution(
    session: AsyncSession,
    auth: AIAuthContext,
    args: LecturerDistributionArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Trả về phân bố giảng viên theo học vị/học hàm từ `gold.hr_summary`."""
    return await _run_hr_distribution(
        session,
        auth,
        entity="lecturer",
        group_by=args.group_by,
        dataset_id=args.dataset_id,
        scope=args.scope,
        limit=args.limit,
    )


async def get_assignment_distribution(
    session: AsyncSession,
    auth: AIAuthContext,
    args: AssignmentDistributionArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Trả về phân bố phân công công tác theo từng scope từ `gold.hr_summary`."""
    return await _run_hr_distribution(
        session,
        auth,
        entity="assignment",
        group_by=args.group_by,
        dataset_id=args.dataset_id,
        scope=args.scope,
        limit=args.limit,
    )


class HRReviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dataset_id: int | None = Field(default=None, gt=0)
    scope: str | None = Field(default=None, min_length=1, max_length=120)
    limit: int = Field(default=100, ge=1, le=500)


async def recommend_hr_review(
    session: AsyncSession,
    auth: AIAuthContext,
    args: HRReviewArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Hỗ trợ ra quyết định Nhân sự từ `gold.hr_summary` (tổng hợp cơ cấu, không xếp hạng cá nhân)."""
    from app.modules.ai.decision_engine.evidence import extract_evidence_ids
    from app.modules.ai.decision_engine.recommendation import build_recommendation
    from app.modules.ai.decision_engine.statistics import distribution_summary

    emp_res, emp_rows = await get_employee_distribution(
        session,
        auth,
        EmployeeDistributionArgs(
            group_by="employee_status",
            dataset_id=args.dataset_id,
            scope=args.scope,
            limit=args.limit,
        ),
    )
    lec_res, lec_rows = await get_lecturer_distribution(
        session,
        auth,
        LecturerDistributionArgs(
            group_by="academic_degree",
            dataset_id=args.dataset_id,
            scope=args.scope,
            limit=args.limit,
        ),
    )
    combined_ev = emp_res.evidence + lec_res.evidence
    limitations = list(emp_res.limitations) + [
        "Gold chưa có định mức biên chế/nhu cầu nhân lực; không kết luận thiếu hụt nhân sự.",
        "Hệ thống không đánh giá, xếp hạng hay đề xuất loại bỏ cá nhân cụ thể (chỉ phân tích cơ cấu tổng hợp).",
    ]
    if not emp_rows and not lec_rows:
        return emp_res, []

    ev_ids = extract_evidence_ids(combined_ev)
    emp_counts: dict[str, int] = {}
    for r in emp_rows:
        k = str(r.get("group_value") or "UNKNOWN")
        emp_counts[k] = emp_counts.get(k, 0) + int(r["record_count"])
    lec_counts: dict[str, int] = {}
    for r in lec_rows:
        k = str(r.get("group_value") or "UNKNOWN")
        lec_counts[k] = lec_counts.get(k, 0) + int(r["record_count"])

    rec = build_recommendation(
        use_case_id="hr_review",
        domain="hr",
        target_object={
            "employee_status_distribution": distribution_summary(emp_counts),
            "lecturer_degree_distribution": distribution_summary(lec_counts),
        },
        finding="Tổng hợp cơ cấu trạng thái nhân sự và học vị giảng viên từ Gold (mức tổng hợp theo scope).",
        policy_version="exp-hr-review-v1",
        triggered_rules=[],
        evidence_references=ev_ids,
        limitations=list(dict.fromkeys(limitations)),
        scored=None,
    )
    return (
        GoldQueryResult(
            status=emp_res.status if emp_rows else lec_res.status,
            rows=emp_res.rows,
            evidence=combined_ev,
            limitations=tuple(dict.fromkeys(limitations)),
            freshness_warning=emp_res.freshness_warning or lec_res.freshness_warning,
        ),
        [rec.model_dump()],
    )
