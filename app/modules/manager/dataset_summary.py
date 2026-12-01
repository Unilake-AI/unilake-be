"""Thông tin chỉ đọc cho popup chi tiết bộ dữ liệu của Manager."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import text

from app.modules.manager import exploration
from app.modules.manager.schemas import ManagerIssueFilters, ReportFilters
from app.repositories import manager_report_repo as repository
from app.repositories.ingestion_repo import UPLOAD_JOB_TYPE

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess


class PipelineProgress(BaseModel):
    bronze: str
    silver: str
    gold: str


class LatestUpload(BaseModel):
    file_name: str | None
    uploaded_by: str | None
    uploaded_at: datetime | None
    pipeline_progress: PipelineProgress
    stuck_reason: str | None


class QualitySummary(BaseModel):
    records_total: int | None = Field(description="Số dòng đọc của lần tải gần nhất")
    records_valid: int | None = Field(description="Số dòng qua kiểm tra Silver")
    records_quarantined: int | None = Field(description="Số dòng bị cách ly tại Silver")
    open_issues_count: int = Field(description="Số phiếu đang giao hoặc chờ duyệt của bộ dữ liệu")


class LinkedReport(BaseModel):
    entity: str
    metric: str
    label: str


class DatasetSummary(BaseModel):
    dataset_id: int
    dataset_code: str
    dataset_name: str
    status: Literal["ACTIVE"] = "ACTIVE"
    description: str | None
    latest_upload: LatestUpload | None
    quality_summary: QualitySummary
    linked_reports: list[LinkedReport]
    business_fields: list[str]


async def _latest_upload(
    db: AsyncSession, manager: ManagerAccess, filters: ReportFilters
) -> dict[str, Any]:
    scope, params = repository.dataset_scope(manager, filters)
    # Ngày tải lấy từ job gốc. Trạng thái và số dòng lấy từ lần thử mới nhất của file đó.
    query = text(f"""
        WITH upload AS (
            SELECT i.ingestion_job_id, i.dataset_id, d.domain, i.source_table,
                   i.requested_by, i.created_at
            FROM app.ingestion_job i
            JOIN app.dataset d ON d.dataset_id = i.dataset_id
            WHERE i.job_type = :upload_type
              AND (i.root_job_id IS NULL OR i.root_job_id = i.ingestion_job_id)
              AND {scope}
            ORDER BY i.created_at DESC NULLS LAST, i.ingestion_job_id DESC
            LIMIT 1
        )
        SELECT u.source_table AS file_name, u.created_at AT TIME ZONE 'UTC' AS uploaded_at,
               CASE WHEN e.full_name IS NOT NULL
                    THEN e.full_name || ' (' || usr.username || ')'
                    ELSE coalesce(usr.username, u.requested_by)
               END AS uploaded_by,
               CASE WHEN i.status = 'SUCCESS' THEN 'SUCCEEDED' ELSE i.status END AS bronze,
               j.status AS auto_status, c.cleaning_status, c.publication_status,
               j.result->>'status' AS auto_result_status,
               g.status AS gold,
               coalesce(c.records_read, i.rows_read) AS records_total,
               c.records_passed AS records_valid, c.records_quarantined
        FROM upload u
        JOIN LATERAL (
            SELECT ingestion_job_id, status, rows_read
            FROM app.ingestion_job
            WHERE dataset_id = u.dataset_id AND job_type = :upload_type
              AND (root_job_id = u.ingestion_job_id OR ingestion_job_id = u.ingestion_job_id)
            ORDER BY attempt_number DESC, ingestion_job_id DESC LIMIT 1
        ) i ON TRUE
        LEFT JOIN app.app_user usr ON usr.app_user_id::text = u.requested_by
        LEFT JOIN app.employee e ON e.employee_id = usr.employee_id
        LEFT JOIN app.auto_pipeline_job j
          ON j.ingestion_job_id = i.ingestion_job_id AND j.dataset_id = u.dataset_id
        LEFT JOIN app.auto_pipeline_attempt a
          ON a.job_id = j.job_id AND a.attempt_number = j.attempt_number
        LEFT JOIN LATERAL (
            SELECT cleaning_status, publication_status, silver_snapshot_id,
                   records_read, records_passed, records_quarantined
            FROM app.cleaning_run
            WHERE ingestion_job_id = i.ingestion_job_id
              AND dataset_id = u.dataset_id AND domain = u.domain
              AND (
                  (auto_job_id IS NULL AND
                   (j.job_id IS NULL OR started_at >= coalesce(a.started_at, j.created_at)))
                  OR (auto_job_id = j.job_id AND started_at >= a.started_at)
              )
            ORDER BY started_at DESC, run_id DESC LIMIT 1
        ) c ON i.status = 'SUCCESS'
        LEFT JOIN LATERAL (
            SELECT status FROM app.gold_job
            WHERE dataset_id = u.dataset_id AND domain = u.domain
              AND silver_snapshot_id = coalesce(
                  c.silver_snapshot_id,
                  CASE WHEN c.publication_status IS NULL AND j.status = 'SUCCESS'
                       THEN j.result->'publication'->>'snapshot_id' END
              )
            ORDER BY created_at DESC, generation DESC, job_id DESC LIMIT 1
        ) g ON TRUE
    """)
    result = await db.execute(query, {**params, "upload_type": UPLOAD_JOB_TYPE})
    row = result.mappings().one_or_none()
    return dict(row) if row is not None else {}


def _silver_status(row: dict[str, Any]) -> str:
    publication = row["publication_status"]
    automatic = row["auto_status"]
    if publication in {"PUBLISHED", "PUBLISHED_WITH_QUARANTINE"}:
        return publication
    if automatic in {"RETRY_WAIT", "FAILED", "CANCELLED", "QUEUED"}:
        return automatic
    if row["cleaning_status"] == "FAILED":
        return "FAILED"
    if publication and publication != "NOT_STARTED":
        return publication
    if automatic == "SUCCESS" and row["auto_result_status"] in {
        "PUBLISHED",
        "PUBLISHED_WITH_QUARANTINE",
    }:
        return str(row["auto_result_status"])
    return str(automatic or ("RUNNING" if row["cleaning_status"] == "RUNNING" else "NOT_STARTED"))


def _stuck_reason(progress: PipelineProgress) -> str | None:
    reasons = {
        "FAILED": "Bước xử lý thất bại.",
        "REJECTED": "Dữ liệu đầu vào bị từ chối.",
        "RETRY_WAIT": "Đang chờ thử lại.",
        "CANCELLED": "Lượt xử lý đã bị hủy.",
        "BLOCKED": "Dữ liệu chưa đạt điều kiện công bố.",
        "QUARANTINED": "Dữ liệu chưa đạt điều kiện công bố.",
        "SKIPPED": "Lượt xử lý chỉ làm sạch dữ liệu.",
        "SUPERSEDED": "Lượt tổng hợp đã được thay thế.",
        "NOT_STARTED": "Chưa ghi nhận lượt xử lý.",
    }
    for layer, status in (
        ("Bronze", progress.bronze),
        ("Silver", progress.silver),
        ("Gold", progress.gold),
    ):
        if status in {"SUCCEEDED", "PUBLISHED", "PUBLISHED_WITH_QUARANTINE"}:
            continue
        if status in reasons:
            return f"{layer} — {reasons[status]}"
        return None
    return None


def _report_label(metric: str, fields: dict[str, str]) -> str:
    prefix = "record_count_by_"
    if metric.startswith(prefix):
        field = metric.removeprefix(prefix)
        return f"Số bản ghi theo {fields.get(field, field)}"
    return {
        "record_count": "Tổng số bản ghi",
        "distinct_employee_count": "Số nhân viên",
        "distinct_applicant_count": "Số thí sinh",
        "registration_count": "Số lượt đăng ký",
        "curriculum_count": "Số chương trình đào tạo",
        "curriculum_course_count": "Số học phần theo chương trình đào tạo",
    }.get(metric, metric)


async def read(db: AsyncSession, manager: ManagerAccess, dataset_id: int) -> DatasetSummary:
    dataset = await exploration.dataset(db, manager, dataset_id)
    filters = ReportFilters(dataset_id=dataset_id, domain=dataset.domain)
    row = await _latest_upload(db, manager, filters)
    upload = None
    if row:
        progress = PipelineProgress(
            bronze=row["bronze"],
            silver=_silver_status(row) if row["bronze"] == "SUCCEEDED" else "NOT_STARTED",
            gold=row["gold"] or "NOT_STARTED",
        )
        upload = LatestUpload(
            file_name=row["file_name"],
            uploaded_by=row["uploaded_by"],
            uploaded_at=row["uploaded_at"],
            pipeline_progress=progress,
            stuck_reason=_stuck_reason(progress),
        )
    issue_stats = await repository.issue_stats(
        db, manager, ManagerIssueFilters(dataset_id=dataset_id, domain=filters.domain)
    )
    fields = {
        column.name: column.description.strip() or column.name
        for table in dataset.tables
        for column in table.columns
    }
    return DatasetSummary(
        dataset_id=dataset.dataset_id,
        dataset_code=dataset.dataset_code,
        dataset_name=dataset.dataset_name,
        description=dataset.description,
        latest_upload=upload,
        quality_summary=QualitySummary(
            records_total=row.get("records_total"),
            records_valid=row.get("records_valid"),
            records_quarantined=row.get("records_quarantined"),
            open_issues_count=issue_stats.assigned + issue_stats.pending_verification,
        ),
        linked_reports=[
            LinkedReport(
                entity=option["entity"],
                metric=option["metric"],
                label=_report_label(option["metric"], fields),
            )
            for option in await repository.analysis_options(db, manager, filters)
        ],
        business_fields=list(dict.fromkeys(fields.values())),
    )
