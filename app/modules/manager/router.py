"""API chỉ đọc dành cho manager ba phòng, báo cáo nghiệp vụ lấy từ Gold."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Path, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import AppException
from app.core.responses import COMMON_ERROR_RESPONSES
from app.modules.manager import (
    ai,
    business_sql,
    dataset_summary,
    exploration,
    history,
    report_center,
    report_exports,
)
from app.modules.manager.dependencies import DB as DB  # noqa: TC001
from app.modules.manager.dependencies import Manager as Manager  # noqa: TC001
from app.modules.manager.dependencies import QueryReader as QueryReader  # noqa: TC001
from app.modules.manager.dependencies import current_manager as current_manager
from app.modules.manager.schemas import (
    AnalyticsFilters,
    BusinessStatisticsFilters,
    BusinessStatisticsPage,
    CenterFilters,
    Domain,
    ManagerCatalogFilters,
    ManagerContext,
    ManagerIssue,
    ManagerIssueDetail,
    ManagerIssueFilters,
    ManagerOverview,
    MetricPage,
    ReportFilters,
)
from app.modules.staff.contracts import schemas as staff_schemas
from app.repositories import manager_business_repo
from app.repositories import manager_report_repo as repository

router = APIRouter(prefix="/manager", tags=["manager"], responses=COMMON_ERROR_RESPONSES)


@router.get("/context", response_model=ManagerContext)
async def context(manager: Manager) -> ManagerContext:
    return manager.context


@router.get("/overview", response_model=ManagerOverview)
async def overview(
    db: DB, manager: Manager, filters: Annotated[ReportFilters, Query()]
) -> ManagerOverview:
    # KPI trang này chỉ dùng tổng bản ghi; các phép nhóm được đọc qua /analytics.
    kpis = await repository.metrics(db, manager, AnalyticsFilters(**filters.model_dump()))
    sources = await repository.source_stats(db, manager, filters)
    dataset_count = await repository.dataset_count(db, manager, filters)
    stats = await repository.issue_stats(
        db, manager, ManagerIssueFilters(domain=filters.domain, dataset_id=filters.dataset_id)
    )
    status = "NO_DATA"
    if sources.total:
        status = (
            "READY"
            if sources.current == sources.total
            else "PARTIAL"
            if sources.current
            else "PENDING"
        )
    return ManagerOverview(
        status=status,
        datasets=dataset_count,
        sources=sources,
        last_updated_at=await repository.last_updated(db, manager, filters),
        kpis=kpis,
        issues=stats,
        hr_headcounts=(
            await manager_business_repo.hr_headcounts(db, manager, filters.dataset_id)
            if (filters.domain or manager.context.default_domain) == "hr"
            else None
        ),
    )


@router.get("/analytics", response_model=MetricPage)
async def analytics(
    db: DB, manager: Manager, filters: Annotated[AnalyticsFilters, Query()]
) -> MetricPage:
    return await repository.metrics(db, manager, filters)


@router.get("/business-statistics/{domain}/{report}", response_model=BusinessStatisticsPage)
async def business_report(
    domain: Domain,
    report: str,
    db: DB,
    manager: Manager,
    filters: Annotated[BusinessStatisticsFilters, Query()],
):
    return await manager_business_repo.read(db, manager, domain, report, filters)


@router.get("/reports/{domain}")
async def report_catalog(domain: Domain, db: DB, manager: Manager, analysis: bool = False):
    return await report_center.available(db, manager, domain, analysis=analysis)


@router.get("/reports/{domain}/{code}")
async def reporting_center(
    domain: Domain,
    code: Annotated[str, Path(pattern=r"^[a-z][a-z0-9-]{0,60}$")],
    db: DB,
    manager: Manager,
    filters: Annotated[CenterFilters, Query()],
):
    report = await report_center.build(db, manager, domain, code, filters)
    if filters.format == "preview":
        return JSONResponse(jsonable_encoder(report), headers={"Cache-Control": "no-store"})
    if filters.format == "pdf":
        render = report_exports.pdf
        media_type = "application/pdf"
    else:
        render = report_exports.excel
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    content = await run_in_threadpool(render, report)
    return Response(
        content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="unilake-{domain}-{code}.{filters.format}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/issues", response_model=list[ManagerIssue])
async def issues(
    db: DB, manager: Manager, filters: Annotated[ManagerIssueFilters, Query()]
) -> list[ManagerIssue]:
    return await repository.issues(db, manager, filters)


@router.get("/issues/stats", response_model=staff_schemas.IssueStats)
async def issue_stats(
    db: DB, manager: Manager, filters: Annotated[ManagerIssueFilters, Query()]
) -> staff_schemas.IssueStats:
    return await repository.issue_stats(db, manager, filters)


@router.get("/issues/{issue_id}", response_model=ManagerIssueDetail)
async def issue_detail(issue_id: UUID, db: DB, manager: Manager) -> ManagerIssueDetail:
    result = await repository.issue_detail(db, manager, issue_id)
    if result is None:
        raise AppException(
            "Không tìm thấy yêu cầu xử lý", code="QUALITY_ISSUE_NOT_FOUND", status_code=404
        )
    return result


@router.get("/catalog", response_model=exploration.ExplorerPage)
async def catalog(
    db: DB, manager: Manager, filters: Annotated[ManagerCatalogFilters, Query()]
) -> exploration.ExplorerPage:
    return await exploration.catalog(db, manager, filters, search=filters.search)


@router.get("/catalog/{dataset_id}", response_model=exploration.ExplorerDataset)
async def catalog_detail(
    dataset_id: Annotated[int, Path(gt=0)], db: DB, manager: Manager
) -> exploration.ExplorerDataset:
    return await exploration.dataset(db, manager, dataset_id)


@router.get("/catalog/{dataset_id}/lineage", response_model=exploration.DatasetLineage)
async def catalog_lineage(
    dataset_id: Annotated[int, Path(gt=0)], db: DB, manager: Manager
) -> exploration.DatasetLineage:
    return await exploration.lineage(db, manager, dataset_id)


@router.get("/catalog/{dataset_id}/summary", response_model=dataset_summary.DatasetSummary)
async def catalog_summary(
    dataset_id: Annotated[int, Path(gt=0)], db: DB, manager: Manager
) -> dataset_summary.DatasetSummary:
    return await dataset_summary.read(db, manager, dataset_id)


@router.get("/analysis-options")
async def analysis_options(
    db: DB, manager: Manager, filters: Annotated[ReportFilters, Query()]
) -> list[dict[str, Any]]:
    return await repository.analysis_options(db, manager, filters)


@router.get("/publication-trend")
async def publication_trend(
    db: DB, manager: Manager, filters: Annotated[ReportFilters, Query()]
) -> list[dict[str, Any]]:
    return await repository.publication_trend(db, manager, filters)


@router.get("/query-history", response_model=history.QueryHistoryPage)
async def query_history(
    db: DB, manager: QueryReader, filters: Annotated[ReportFilters, Query()]
) -> history.QueryHistoryPage:
    return await history.list_history(db, manager, filters)


@router.get("/query-history/{query_id}", response_model=history.QueryHistoryDetail)
async def query_history_detail(
    query_id: UUID, db: DB, manager: QueryReader
) -> history.QueryHistoryDetail:
    return await history.detail(db, manager, query_id)


@router.get("/ai-capabilities")
async def ai_capabilities(manager: QueryReader) -> dict[str, Any]:
    return {
        "configured": ai.provider_configured(),
        "max_rows": business_sql.MAX_RESULT_ROWS,
        "data_layer": "GOLD",
        "domains": manager.domains,
        "note": "Truy vấn PostgreSQL trên các bảng nghiệp vụ được cấp quyền.",
    }
