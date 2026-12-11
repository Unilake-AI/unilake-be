"""API chỉ đọc dành cho manager ba phòng, báo cáo nghiệp vụ lấy từ Gold."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Path, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.exceptions import AppException
from app.core.responses import COMMON_ERROR_RESPONSES
from app.modules.manager import (
    admissions_reports,
    dataset_summary,
    exploration,
    history,
    periodic_reports,
    report_center,
    report_exports,
)
from app.modules.manager.admissions_reports import (  # noqa: TC001 - FastAPI đọc lúc chạy
    AdmissionListKind,
    AdmissionReportKind,
)
from app.modules.manager.analytics_schemas import (
    AdmissionInsights,
    AdmissionInsightsFilters,
    AdmissionListFilters,
    AdmissionReportFilters,
    CourseResultsFilters,
    CourseResultsResponse,
    CurriculumResponse,
    DataChecksResponse,
    DatasetQualitySupervisionResponse,
    IngestionSummaryResponse,
    ManagerDashboardFilters,
    ManagerDashboardResponse,
    ManagerIngestionFilters,
    ManagerIngestionPage,
    MetricDefinitionRead,
    SemesterReportFilters,
    TeachingBaseFilters,
    TeachingCoursesResponse,
    TeachingLecturersResponse,
    TeachingSectionsFilters,
    TeachingSectionsResponse,
)
from app.modules.manager.dependencies import DB as DB  # noqa: TC001
from app.modules.manager.dependencies import Manager as Manager  # noqa: TC001
from app.modules.manager.dependencies import current_manager as current_manager
from app.modules.manager.hr_dashboard_router import router as hr_dashboard_router
from app.modules.manager.metric_registry import registry_for_domain
from app.modules.manager.periodic_reports import ReportKind  # noqa: TC001 - FastAPI đọc lúc chạy
from app.modules.manager.report_document import PeriodicReport
from app.modules.manager.report_document import render_pdf as render_report_pdf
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
from app.repositories import (
    manager_analytics_repo,
    manager_business_repo,
    manager_course_results_repo,
    manager_curriculum_repo,
    manager_data_checks_repo,
    manager_report_export_repo,
    manager_teaching_repo,
)
from app.repositories import manager_report_repo as repository
from app.repositories.manager_report_export_repo import ReportExportHistory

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
    db: DB, manager: Manager, filters: Annotated[ReportFilters, Query()]
) -> history.QueryHistoryPage:
    return await history.list_history(db, manager, filters)


@router.get("/query-history/{query_id}", response_model=history.QueryHistoryDetail)
async def query_history_detail(
    query_id: UUID, db: DB, manager: Manager
) -> history.QueryHistoryDetail:
    return await history.detail(db, manager, query_id)


@router.get("/metrics/registry", response_model=list[MetricDefinitionRead])
async def metric_registry(
    manager: Manager, domain: Domain | None = None
) -> list[MetricDefinitionRead]:
    manager.require_scope(domain)
    allowed_domains = {area for area, _ in manager.scopes}
    defs = registry_for_domain(domain)
    return [
        MetricDefinitionRead(
            metric_key=d.metric_key,
            domain=d.domain,
            business_label=d.business_label,
            business_definition=d.business_definition,
            counting_unit=d.counting_unit,
            unit_label=d.unit_label,
            data_source=d.data_source,
            aggregation_formula=d.aggregation_formula,
            supported_filters=list(d.supported_filters),
            required_permissions=list(d.required_permissions),
            availability_status=d.default_availability,
            note=d.note,
        )
        for d in defs
        if d.domain in allowed_domains
    ]


@router.get("/dashboard", response_model=ManagerDashboardResponse)
async def manager_dashboard(
    db: DB, manager: Manager, filters: Annotated[ManagerDashboardFilters, Query()]
) -> ManagerDashboardResponse:
    return await manager_analytics_repo.read_domain_dashboard(db, manager, filters)


@router.get("/admissions/insights", response_model=AdmissionInsights)
async def admissions_insights(
    db: DB,
    manager: Manager,
    filters: Annotated[AdmissionInsightsFilters, Query()],
) -> AdmissionInsights:
    """Phân tích tuyển sinh, kết quả xét tuyển và nhập học của năm đang xem so với một năm khác.

    `compare_year` bỏ trống thì so với năm liền trước năm đang xem.
    """
    return await manager_analytics_repo.read_admissions_insights(
        db, manager, filters, filters.compare_year
    )


@router.get("/quality/datasets", response_model=DatasetQualitySupervisionResponse)
async def quality_datasets(
    db: DB,
    manager: Manager,
    domain: Domain | None = None,
    dataset_id: Annotated[int | None, Query(gt=0)] = None,
) -> DatasetQualitySupervisionResponse:
    return await manager_analytics_repo.dataset_quality_supervision(
        db, manager, domain=domain, dataset_id=dataset_id
    )


@router.get("/quality/checks", response_model=DataChecksResponse)
async def quality_checks(db: DB, manager: Manager, domain: Domain) -> DataChecksResponse:
    """Dữ liệu có đủ và các bộ dữ liệu có khớp nhau không (chỉ đọc)."""
    return await manager_data_checks_repo.run_data_checks(db, manager, domain)


@router.get("/ingestion", response_model=ManagerIngestionPage)
async def ingestion_monitoring(
    db: DB, manager: Manager, filters: Annotated[ManagerIngestionFilters, Query()]
) -> ManagerIngestionPage:
    return await manager_analytics_repo.list_ingestion_jobs(db, manager, filters)


@router.get("/ingestion/summary", response_model=IngestionSummaryResponse)
async def ingestion_summary(
    db: DB, manager: Manager, domain: Domain | None = None
) -> IngestionSummaryResponse:
    """Nhập liệu nhìn theo việc cần làm: lỗi còn treo, lần cập nhật gần nhất của từng bộ dữ liệu."""
    return await manager_analytics_repo.read_ingestion_summary(db, manager, domain)


def _admission_params(filters: AdmissionInsightsFilters) -> dict[str, str | None]:
    return {
        "year_label": filters.year_label,
        "compare_year": filters.compare_year,
        "major_code": filters.major_code,
        "method_code": filters.method_code,
    }


@router.get("/admissions/exports", response_model=ReportExportHistory)
async def admissions_exports(
    db: DB, manager: Manager, limit: Annotated[int, Query(ge=1, le=50)] = 10
) -> ReportExportHistory:
    """Báo cáo và danh sách tuyển sinh đã xuất gần đây (của mọi trưởng phòng cùng phạm vi)."""
    return await manager_report_export_repo.recent(db, manager, "admissions", limit)


@router.get("/admissions/reports/{kind}", response_model=PeriodicReport)
async def admissions_periodic_report(
    db: DB,
    manager: Manager,
    kind: Annotated[AdmissionReportKind, Path(description="season | results | enrollment")],
    filters: Annotated[AdmissionReportFilters, Query()],
) -> PeriodicReport | Response:
    """Báo cáo tổng hợp của Phòng Tuyển sinh: `format=json` để xem trước, `format=pdf` để tải về.

    Số liệu giống các trang Phân tích tuyển sinh, Kết quả xét tuyển và Phân tích nhập học.
    """
    report, year = await manager_analytics_repo.build_admissions_report(db, manager, kind, filters)
    if filters.format == "json":
        return report
    content = await run_in_threadpool(render_report_pdf, report)
    await manager_report_export_repo.record(
        db,
        manager,
        domain="admissions",
        kind="report",
        code=kind,
        title=report.title,
        file_format="pdf",
        # Lưu năm đã dùng (kể cả khi người dùng để mặc định) để tạo lại đúng báo cáo này.
        params={**_admission_params(filters), "year_label": year if report.sections else None},
        scope_label=" · ".join(filter(None, [report.period_label, report.faculty_label])),
        row_count=None,
    )
    filename = f"{admissions_reports.REPORT_FILES[kind]}-{year}.pdf"
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/admissions/lists/{kind}")
async def admissions_list(
    db: DB,
    manager: Manager,
    kind: Annotated[
        AdmissionListKind,
        Path(description="applications | results | enrollment | pending | awaiting"),
    ],
    filters: Annotated[AdmissionListFilters, Query()],
):
    """Danh sách hồ sơ tuyển sinh theo năm, ngành, phương thức: xem trước hoặc tải Excel."""
    document = await manager_analytics_repo.build_admissions_list(db, manager, kind, filters)
    if filters.format == "preview":
        return JSONResponse(jsonable_encoder(document), headers={"Cache-Control": "no-store"})
    content = await run_in_threadpool(report_exports.excel, document)
    year = document["filters"]["Năm tuyển sinh"]
    await manager_report_export_repo.record(
        db,
        manager,
        domain="admissions",
        kind="list",
        code=kind,
        title=document["report"]["title"],
        file_format="xlsx",
        params={**_admission_params(filters), "year_label": year, "compare_year": None},
        scope_label=f"Năm {year} · {document['filters']['Phạm vi']}",
        row_count=document["total"],
    )
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="tuyen-sinh-{kind}-{year}.xlsx"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/academic/course-results", response_model=CourseResultsResponse)
async def academic_course_results(
    db: DB, manager: Manager, filters: Annotated[CourseResultsFilters, Query()]
) -> CourseResultsResponse:
    return await manager_course_results_repo.read_course_results(db, manager, filters)


@router.get("/academic/curriculum", response_model=CurriculumResponse)
async def academic_curriculum(db: DB, manager: Manager) -> CurriculumResponse:
    return await manager_curriculum_repo.read_curriculum(db, manager)


async def _send_report(
    db: DB, manager: Manager, kind: ReportKind, filters: SemesterReportFilters
) -> PeriodicReport | Response:
    report, period = await periodic_reports.build_report(db, manager, kind, filters)
    if filters.format == "json":
        return report
    content = await run_in_threadpool(render_report_pdf, report)
    filename = f"{periodic_reports.FILE_NAMES[kind]}-{period.lower()}.pdf"
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/academic/reports/{kind}", response_model=PeriodicReport)
async def academic_periodic_report(
    db: DB,
    manager: Manager,
    kind: Annotated[ReportKind, Path(description="results | teaching | scale | quality")],
    filters: Annotated[SemesterReportFilters, Query()],
) -> PeriodicReport | Response:
    """Báo cáo định kỳ của Phòng Đào tạo: `format=json` để xem trước, `format=pdf` để tải về.

    - results: Kết quả học tập học kỳ (theo học kỳ, lọc được theo khoa)
    - teaching: Tổ chức giảng dạy (theo học kỳ, lọc được theo khoa)
    - scale: Quy mô đào tạo (lọc được theo khoa; học kỳ chỉ ảnh hưởng số đăng ký trong kỳ)
    - quality: Chất lượng dữ liệu (tình trạng hiện tại, bỏ qua học kỳ và khoa)
    """
    return await _send_report(db, manager, kind, filters)


@router.get("/academic/semester-report", response_model=PeriodicReport)
async def academic_semester_report(
    db: DB, manager: Manager, filters: Annotated[SemesterReportFilters, Query()]
) -> PeriodicReport | Response:
    """Đường cũ của báo cáo kết quả học tập; giữ lại để link đã lưu vẫn chạy."""
    return await _send_report(db, manager, "results", filters)


@router.get("/academic/teaching/courses", response_model=TeachingCoursesResponse)
async def academic_teaching_courses(
    db: DB, manager: Manager, filters: Annotated[TeachingBaseFilters, Query()]
) -> TeachingCoursesResponse:
    return await manager_teaching_repo.list_teaching_courses(db, manager, filters)


@router.get("/academic/teaching/lecturers", response_model=TeachingLecturersResponse)
async def academic_teaching_lecturers(
    db: DB, manager: Manager, filters: Annotated[TeachingBaseFilters, Query()]
) -> TeachingLecturersResponse:
    return await manager_teaching_repo.list_teaching_lecturers(db, manager, filters)


@router.get("/academic/teaching/sections", response_model=TeachingSectionsResponse)
async def academic_teaching_sections(
    db: DB, manager: Manager, filters: Annotated[TeachingSectionsFilters, Query()]
) -> TeachingSectionsResponse:
    return await manager_teaching_repo.list_teaching_sections(db, manager, filters)


@router.get("/ai-capabilities")
async def ai_capabilities(manager: Manager) -> dict[str, Any]:
    return {
        "configured": settings.llm_provider.lower() == "openai"
        and bool(settings.llm_api_key and settings.llm_model),
        "max_rows": 200,
        "data_layer": "GOLD",
        "note": "Truy vấn thống kê Gold trong phạm vi phòng ban. Chưa hỗ trợ điểm trung bình, tỷ lệ đạt và kết luận nguyên nhân.",
    }


# Dashboard phòng Nhân sự: /manager/hr/dashboard/*
router.include_router(hr_dashboard_router)
