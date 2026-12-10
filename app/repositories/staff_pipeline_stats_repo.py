"""Shared Staff operational pipeline & data-quality workload statistics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, literal, select, text

from app.modules.datasources.models import Dataset
from app.modules.ingestion.models import IngestionJob
from app.modules.pipeline.models import CLEANING_RUNS, DATA_QUALITY_ISSUES, QUARANTINE_RECORDS
from app.modules.staff.stats_schemas import QuarantineErrorCodeItem, StaffPipelineWorkloadResponse
from app.repositories import staff_file_repo as staff_files
from app.shared.stats_contracts import StatChart, StatChartPoint, StatKpiCard, pct

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


async def pipeline_workload_for_domain(
    db: AsyncSession,
    *,
    role_scope: str,
    domain: str,
    user_id: int,
    departments: tuple[int, ...] | None,
    dataset_id: int | None = None,
    days: int = 30,
) -> StaffPipelineWorkloadResponse:
    """Summarize upload jobs, quarantine error codes, and data quality issues in a Staff domain."""
    cutoff = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")) - timedelta(days=days)
    job = IngestionJob
    p = staff_files.PIPELINE.c

    base = (
        select(
            job.ingestion_job_id.label("job_id"),
            staff_files.PROCESSING_STATUS.label("processing_status"),
            p.valid_rows,
            p.rows_to_fix,
            job.created_at,
        )
        .select_from(job)
        .join(Dataset, Dataset.dataset_id == job.dataset_id)
        .outerjoin(staff_files.PIPELINE, literal(True))
        .where(
            Dataset.domain == domain,
            Dataset.status == "ACTIVE",
            job.upload_input["filename"].as_string().is_not(None),
            job.created_at >= cutoff.astimezone(UTC).replace(tzinfo=None),
        )
    )
    if departments is not None:
        base = base.where(Dataset.owner_department_id.in_(departments))
    if dataset_id is not None:
        base = base.where(Dataset.dataset_id == dataset_id)

    sub = base.subquery("staff_upload_jobs")
    status_rows = list(
        (
            await db.execute(
                select(
                    sub.c.processing_status,
                    func.count().label("cnt"),
                    func.coalesce(func.sum(sub.c.valid_rows), 0).label("valid_rows"),
                    func.coalesce(func.sum(sub.c.rows_to_fix), 0).label("rows_to_fix"),
                ).group_by(sub.c.processing_status)
            )
        ).mappings()
    )
    status_map = {str(r["processing_status"]): int(r["cnt"] or 0) for r in status_rows}
    total_uploads = sum(status_map.values())
    completed_uploads = status_map.get("COMPLETED", 0)
    needs_fix_uploads = status_map.get("NEEDS_FIX", 0)
    failed_uploads = status_map.get("FAILED", 0)

    # Data quality issues in department scope
    iss = DATA_QUALITY_ISSUES.c
    iss_q = (
        select(
            iss.status,
            iss.assignee_user_id,
            iss.created_at,
            iss.updated_at,
        )
        .select_from(DATA_QUALITY_ISSUES)
        .join(Dataset, and_(Dataset.dataset_id == iss.dataset_id, Dataset.domain == iss.domain))
        .where(iss.domain == domain, Dataset.status == "ACTIVE")
    )
    if departments is not None:
        iss_q = iss_q.where(iss.department_id.in_(departments), Dataset.owner_department_id.in_(departments))
    if dataset_id is not None:
        iss_q = iss_q.where(iss.dataset_id == dataset_id)
    iss_sub = iss_q.subquery("staff_domain_issues")

    iss_agg = (
        await db.execute(
            select(
                func.count().label("total_issues"),
                func.count().filter(iss_sub.c.status == "ASSIGNED").label("assigned"),
                func.count()
                .filter(iss_sub.c.status == "PENDING_VERIFICATION")
                .label("pending_verification"),
                func.count().filter(iss_sub.c.status == "VERIFIED").label("verified"),
                func.count()
                .filter(
                    iss_sub.c.assignee_user_id == user_id,
                    iss_sub.c.status == "ASSIGNED",
                )
                .label("my_open_issues"),
                func.avg(
                    func.extract("epoch", iss_sub.c.updated_at - iss_sub.c.created_at) / 3600.0
                )
                .filter(iss_sub.c.status == "VERIFIED")
                .label("avg_resolve_hours"),
            ).select_from(iss_sub)
        )
    ).mappings().one()

    # Top quarantine error codes from recent cleaning runs in this domain
    qr = QUARANTINE_RECORDS.c
    cr = CLEANING_RUNS.c
    err_elem = func.jsonb_array_elements_text(qr.error_codes).label("error_code")
    err_q = (
        select(err_elem, func.count().label("cnt"))
        .select_from(QUARANTINE_RECORDS)
        .join(CLEANING_RUNS, cr.run_id == qr.cleaning_run_id)
        .join(Dataset, Dataset.dataset_id == cr.dataset_id)
        .where(
            cr.domain == domain,
            cr.started_at >= cutoff,
            Dataset.status == "ACTIVE",
        )
    )
    if departments is not None:
        err_q = err_q.where(Dataset.owner_department_id.in_(departments))
    if dataset_id is not None:
        err_q = err_q.where(cr.dataset_id == dataset_id)

    err_rows = list(
        (
            await db.execute(
                err_q.group_by(text("1")).order_by(func.count().desc()).limit(10)
            )
        ).mappings()
    )
    top_errors = [
        QuarantineErrorCodeItem(
            error_code=str(r["error_code"]),
            affected_records=int(r["cnt"] or 0),
        )
        for r in err_rows
    ]

    kpis = [
        StatKpiCard(
            key="recent_upload_jobs",
            label=f"Tệp đã nạp ({days} ngày qua)",
            value=total_uploads,
            unit="file",
            unit_label="tệp",
            availability_status="AVAILABLE",
            note=f"Hoàn tất: {completed_uploads}; Cần sửa: {needs_fix_uploads}; Lỗi: {failed_uploads}.",
        ),
        StatKpiCard(
            key="upload_success_rate",
            label="Tỷ lệ nạp hoàn tất sạch",
            value=pct(completed_uploads, total_uploads),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total_uploads > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="my_assigned_issues",
            label="Phiếu lỗi giao cho tôi đang chờ sửa",
            value=int(iss_agg["my_open_issues"] or 0),
            unit="issue",
            unit_label="phiếu",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="department_open_issues",
            label="Phiếu lỗi đang xử lý trong phòng",
            value=int(iss_agg["assigned"] or 0) + int(iss_agg["pending_verification"] or 0),
            unit="issue",
            unit_label="phiếu",
            availability_status="AVAILABLE",
            note=f"Đang sửa: {int(iss_agg['assigned'] or 0)}; Chờ xác minh: {int(iss_agg['pending_verification'] or 0)}.",
        ),
        StatKpiCard(
            key="avg_issue_resolution_hours",
            label="Thời gian xử lý chưa đánh giá",
            value=None,
            unit="hour",
            unit_label="giờ",
            availability_status="NOT_EVALUATED",
            note="updated_at không chứng minh thời điểm xác minh; cần dùng lịch sử chuyển trạng thái.",
        ),
    ]

    charts = [
        StatChart(
            chart_id="uploads_by_status",
            title=f"Kết quả xử lý tệp nạp ({days} ngày qua)",
            chart_type="donut",
            counting_unit="file",
            unit_label="tệp",
            data_source="app.ingestion_job",
            availability_status="AVAILABLE" if total_uploads > 0 else "NO_DATA",
            items=[
                StatChartPoint(key=k, label=k, value=v)
                for k, v in sorted(status_map.items(), key=lambda item: -item[1])
            ],
        ),
        StatChart(
            chart_id="top_quarantine_error_codes",
            title="Top mã lỗi dữ liệu bị cách ly (Quarantine)",
            chart_type="bar",
            counting_unit="record",
            unit_label="dòng lỗi",
            data_source="app.quarantine_record",
            availability_status="AVAILABLE" if top_errors else "NO_DATA",
            items=[
                StatChartPoint(key=e.error_code, label=e.error_code, value=e.affected_records)
                for e in top_errors
            ],
        ),
    ]

    return StaffPipelineWorkloadResponse(
        role_scope=role_scope,
        domain=domain,
        availability_status="AVAILABLE",
        kpis=kpis,
        charts=charts,
        top_error_codes=top_errors,
    )
