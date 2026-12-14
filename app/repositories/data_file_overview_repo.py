"""Các tệp phòng ban đã nạp, nhìn theo việc của Data Admin.

Mỗi dòng là một lần nạp kèm các lần thất bại ngay trước nó vào cùng bộ dữ liệu: "4 lần
trước thất bại, đã thành công ở lần này". Bộ dữ liệu có lần nạp mới nhất vẫn thất bại được
đánh dấu "chưa nạp lại": đó là việc cần nhắc phòng ban.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel
from sqlalchemy import String, cast, func, select

from app.modules.datasources.models import Dataset
from app.modules.users.models import Department, User
from app.repositories.staff_file_repo import JOB, with_pipeline

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.ext.asyncio import AsyncSession

MAX_FILES = 2000
FAILED = "FAILED"


class FileAttempt(BaseModel):
    job_id: int
    filename: str
    uploader: str | None
    uploaded_at: datetime
    processing_status: str
    error_code: str | None
    error_message: str | None


class FileRow(FileAttempt):
    dataset_id: int
    dataset_name: str
    domain: str
    department_name: str | None
    rows: int | None
    valid_rows: int | None
    rows_to_fix: int | None
    # Các lần thất bại ngay trước lần này vào cùng bộ, mới nhất trước.
    earlier: list[FileAttempt]
    # Lần nạp mới nhất của bộ này vẫn thất bại.
    unresolved: bool


class FileOverview(BaseModel):
    items: list[FileRow]
    counts: dict[str, int]
    days: int


def _attempt(row: dict[str, Any]) -> FileAttempt:
    return FileAttempt(
        job_id=row["job_id"],
        filename=row["filename"],
        uploader=row["uploader"],
        uploaded_at=row["uploaded_at"],
        processing_status=row["processing_status"],
        error_code=row["processing_error"],
        error_message=row["error_message"],
    )


def group(rows: Iterable[dict[str, Any]]) -> list[FileRow]:
    """Gom các lần thất bại liền trước vào lần nạp kế tiếp của cùng bộ dữ liệu."""
    by_dataset: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_dataset.setdefault(row["dataset_id"], []).append(row)

    result: list[FileRow] = []
    for attempts in by_dataset.values():
        attempts.sort(key=lambda r: (r["uploaded_at"], r["job_id"]))
        pending: list[dict[str, Any]] = []
        groups: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        for row in attempts:
            if row["processing_status"] == FAILED:
                pending.append(row)
                continue
            groups.append((row, pending))
            pending = []
        if pending:
            groups.append((pending[-1], pending[:-1]))
        for index, (head, before) in enumerate(groups):
            last = index == len(groups) - 1
            result.append(
                FileRow(
                    **_attempt(head).model_dump(),
                    dataset_id=head["dataset_id"],
                    dataset_name=head["dataset_name"],
                    domain=head["domain"],
                    department_name=head["department_name"],
                    rows=head["rows"],
                    valid_rows=head["valid_rows"],
                    rows_to_fix=head["rows_to_fix"],
                    earlier=[_attempt(r) for r in reversed(before)],
                    unresolved=last and head["processing_status"] == FAILED,
                )
            )
    result.sort(key=lambda r: (r.uploaded_at, r.job_id), reverse=True)
    return result


def summarize(rows: list[dict[str, Any]], days: int) -> FileOverview:
    items = group(rows)
    return FileOverview(
        items=items,
        days=days,
        counts={
            "files": len(rows),
            "failed": sum(r["processing_status"] == FAILED for r in rows),
            "needs_fix": sum(i.processing_status == "NEEDS_FIX" for i in items),
            "unresolved": sum(i.unresolved for i in items),
        },
    )


async def file_overview(db: AsyncSession, days: int, now: datetime | None = None) -> FileOverview:
    """Tệp nạp trong `days` ngày gần nhất (0 = tất cả), mọi lĩnh vực."""
    query = (
        select(
            JOB.ingestion_job_id.label("job_id"),
            JOB.upload_input["filename"].as_string().label("filename"),
            JOB.created_at.label("uploaded_at"),
            JOB.rows_read.label("rows"),
            JOB.error_message,
            JOB.dataset_id,
            Dataset.dataset_name,
            Dataset.domain,
            Department.department_name,
            User.username.label("uploader"),
        )
        .join(Dataset, Dataset.dataset_id == JOB.dataset_id)
        .outerjoin(Department, Department.department_id == Dataset.owner_department_id)
        .outerjoin(User, cast(User.app_user_id, String) == JOB.requested_by)
        .where(
            JOB.upload_input["filename"].as_string().is_not(None),
            # Lần thử lại tự động của cùng một lần nạp không tính là tệp mới.
            JOB.ingestion_job_id == func.coalesce(JOB.root_job_id, JOB.ingestion_job_id),
        )
        .order_by(JOB.created_at.desc())
        .limit(MAX_FILES)
    )
    if days > 0:
        moment = (now or datetime.now(UTC)).replace(tzinfo=None) - timedelta(days=days)
        query = query.where(JOB.created_at >= moment)
    rows = (await db.execute(with_pipeline(query))).mappings().all()
    return summarize([dict(row) for row in rows], days)
