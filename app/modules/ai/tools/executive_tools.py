"""AI Executive Tools dành cho VIEWER (Hiệu trưởng).

Tổng hợp song song (side-by-side) số liệu Gold của 3 lĩnh vực Academic, Admissions, HR.
- KHÔNG thực hiện join giả giữa các domain khi chưa có shared keys & grain kiểm định.
- Trả snapshot metadata và trạng thái availability riêng cho từng domain.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.access import AIAuthContext
from app.modules.ai.gold_access.evidence import EvidenceItem
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus
from app.modules.ai.gold_access.repository import GoldQueryResult, query_gold_metric

_OVERVIEW_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("academic", "gold.academic_summary", "student"),
    ("admissions", "gold.admissions_summary", "admission"),
    ("hr", "gold.hr_summary", "employee"),
)


class CrossDomainOverviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    limit_per_domain: int = Field(default=50, ge=1, le=200)


async def get_cross_domain_overview(
    session: AsyncSession,
    auth: AIAuthContext,
    args: CrossDomainOverviewArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Đặt song song số liệu Gold tổng hợp của 3 domain, giữ riêng snapshot từng domain."""
    domain_sections: list[dict[str, Any]] = []
    all_evidence: list[EvidenceItem] = []
    all_limitations: list[str] = [
        "Báo cáo tổng hợp đặt song song số liệu 3 lĩnh vực (Academic, Admissions, HR); "
        "KHÔNG thực hiện join liên domain do chưa có khóa nghiệp vụ cross-domain được kiểm định."
    ]
    any_available = False
    any_stale = False

    for domain, dataset_key, entity in _OVERVIEW_TARGETS:
        res = await query_gold_metric(
            session,
            auth,
            dataset_key=dataset_key,
            entity=entity,
            metric="record_count",
            dimension=None,
            counting_unit=f"{entity}_records_per_scope",
            limit=args.limit_per_domain,
        )
        if res.status in (PublicationGateStatus.AVAILABLE, PublicationGateStatus.STALE_DATA):
            any_available = True
        if res.freshness_warning:
            any_stale = True

        all_evidence.extend(res.evidence)
        for lim in res.limitations:
            if lim not in all_limitations:
                all_limitations.append(lim)

        snapshots = sorted({str(r["gold_snapshot_id"]) for r in res.rows})
        domain_sections.append(
            {
                "domain": domain,
                "dataset_key": dataset_key,
                "entity": entity,
                "availability_status": res.status.value,
                "gold_snapshot_ids": snapshots,
                "records": [
                    {
                        "dataset_id": int(r["dataset_id"]),
                        "scope": str(r["scope"]),
                        "record_count": int(r["value"]),
                        "gold_snapshot_id": str(r["gold_snapshot_id"]),
                        "published_at": r["finished_at"],
                    }
                    for r in res.rows
                ],
            }
        )

    if not any_available:
        overall_status = PublicationGateStatus.NO_PUBLISHED_DATA
    elif any_stale:
        overall_status = PublicationGateStatus.STALE_DATA
    else:
        overall_status = PublicationGateStatus.AVAILABLE

    combined = GoldQueryResult(
        status=overall_status,
        rows=(),
        evidence=all_evidence,
        limitations=tuple(all_limitations),
        freshness_warning=any_stale,
    )
    return combined, domain_sections


class ExecutiveReviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    academic_year: str | None = Field(default=None, min_length=1, max_length=30)
    semester_code: str | None = Field(default=None, min_length=1, max_length=50)
    limit: int = Field(default=50, ge=1, le=200)


async def recommend_executive_review(
    session: AsyncSession,
    auth: AIAuthContext,
    args: ExecutiveReviewArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Tổng hợp khuyến nghị cấp Hiệu trưởng (VIEWER) theo từng domain độc lập.

    - Không join cross-domain chưa kiểm định.
    - Không so sánh trực tiếp điểm WSM giữa các domain có tiêu chí khác nhau.
    - Hỗ trợ partial availability và giữ snapshot/evidence riêng từng domain.
    """
    from app.modules.ai.tools.academic_tools import CoursePerformanceArgs, recommend_course_review
    from app.modules.ai.tools.admissions_tools import (
        AdmissionStatusSummaryArgs,
        recommend_admissions_review,
    )
    from app.modules.ai.tools.hr_tools import HRReviewArgs, recommend_hr_review

    sections: list[dict[str, Any]] = []
    all_evidence: list[EvidenceItem] = []
    all_limitations: list[str] = [
        "Tổng hợp khuyến nghị riêng theo từng domain (Academic, Admissions, HR); "
        "KHÔNG so sánh trực tiếp điểm WSM giữa các domain và KHÔNG tạo thứ hạng toàn trường giả tạo."
    ]
    any_available = False

    # 1. Academic (chỉ chạy nếu có academic_year & semester_code)
    if args.academic_year and args.semester_code:
        acad_res, acad_recs = await recommend_course_review(
            session,
            auth,
            CoursePerformanceArgs(
                academic_year=args.academic_year,
                semester_code=args.semester_code,
                limit=args.limit,
            ),
        )
        all_evidence.extend(acad_res.evidence)
        if acad_res.status == PublicationGateStatus.AVAILABLE:
            any_available = True
        sections.append(
            {
                "domain": "academic",
                "availability_status": acad_res.status.value,
                "recommendations": acad_recs,
                "limitations": list(acad_res.limitations),
            }
        )
    else:
        sections.append(
            {
                "domain": "academic",
                "availability_status": "PARTIAL_FILTER_REQUIRED",
                "recommendations": [],
                "limitations": [
                    "Cần cung cấp academic_year và semester_code để đánh giá học phần."
                ],
            }
        )

    # 2. Admissions
    adm_res, adm_recs = await recommend_admissions_review(
        session, auth, AdmissionStatusSummaryArgs(limit=args.limit)
    )
    all_evidence.extend(adm_res.evidence)
    if adm_res.status == PublicationGateStatus.AVAILABLE:
        any_available = True
    sections.append(
        {
            "domain": "admissions",
            "availability_status": adm_res.status.value,
            "recommendations": adm_recs,
            "limitations": list(adm_res.limitations),
        }
    )

    # 3. HR
    hr_res, hr_recs = await recommend_hr_review(session, auth, HRReviewArgs(limit=args.limit))
    all_evidence.extend(hr_res.evidence)
    if hr_res.status == PublicationGateStatus.AVAILABLE:
        any_available = True
    sections.append(
        {
            "domain": "hr",
            "availability_status": hr_res.status.value,
            "recommendations": hr_recs,
            "limitations": list(hr_res.limitations),
        }
    )

    overall = (
        PublicationGateStatus.AVAILABLE
        if any_available
        else PublicationGateStatus.NO_PUBLISHED_DATA
    )
    return (
        GoldQueryResult(
            status=overall,
            rows=(),
            evidence=all_evidence,
            limitations=tuple(all_limitations),
            freshness_warning=False,
        ),
        sections,
    )
