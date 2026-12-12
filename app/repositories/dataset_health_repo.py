"""Tình trạng của mọi bộ dữ liệu, cho trang Quản lý bộ dữ liệu của Data Admin.

Một dòng mỗi bộ dữ liệu: phòng sở hữu, lần nạp gần nhất (thành công và bất kỳ), số dòng và tỷ lệ
hợp lệ của lần kiểm tra gần nhất, phiếu lỗi đang mở. `health` xếp bộ cần chú ý lên trước.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel
from sqlalchemy import text

from app.core.data_freshness import days_since, stale_after_days

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

Health = Literal["issues", "stale", "never", "ok", "inactive"]
# Thứ tự hiển thị: việc cần xử lý trước.
HEALTH_ORDER: dict[str, int] = {"issues": 0, "stale": 1, "never": 2, "ok": 3, "inactive": 4}

_SQL = """
SELECT d.dataset_id, d.dataset_code, d.dataset_name, d.domain, d.status, d.description,
       d.created_at, dep.department_name,
       ok.finished_at AS last_success_at,
       lj.status AS last_job_status,
       COALESCE(lj.finished_at, lj.started_at, lj.created_at) AS last_job_at,
       lj.error_message AS last_job_error,
       cr.records_read AS records,
       cr.records_passed AS valid_records,
       COALESCE(iss.open_issues, 0) AS open_issues
FROM app.dataset d
LEFT JOIN app.department dep ON dep.department_id = d.owner_department_id
LEFT JOIN LATERAL (
    SELECT j.finished_at FROM app.ingestion_job j
    WHERE j.dataset_id = d.dataset_id AND j.status = 'SUCCESS'
    ORDER BY j.finished_at DESC NULLS LAST, j.ingestion_job_id DESC LIMIT 1
) ok ON TRUE
LEFT JOIN LATERAL (
    SELECT j.status, j.finished_at, j.started_at, j.created_at, j.error_message
    FROM app.ingestion_job j
    WHERE j.dataset_id = d.dataset_id
    ORDER BY j.created_at DESC, j.ingestion_job_id DESC LIMIT 1
) lj ON TRUE
LEFT JOIN LATERAL (
    SELECT c.records_read, c.records_passed FROM app.cleaning_run c
    WHERE c.dataset_id = d.dataset_id AND c.domain = d.domain
    ORDER BY c.started_at DESC, c.run_id DESC LIMIT 1
) cr ON TRUE
LEFT JOIN LATERAL (
    SELECT COUNT(*) AS open_issues FROM app.data_quality_issue i
    WHERE i.dataset_id = d.dataset_id AND i.domain = d.domain
      AND i.status IN ('ASSIGNED', 'PENDING_VERIFICATION')
) iss ON TRUE
"""


class DatasetHealthItem(BaseModel):
    dataset_id: int
    dataset_code: str
    dataset_name: str
    domain: str
    status: str
    description: str | None
    created_at: datetime
    department_name: str | None
    last_success_at: datetime | None
    last_job_status: str | None
    last_job_at: datetime | None
    last_job_error: str | None
    records: int | None
    valid_rate: float | None
    open_issues: int
    stale_after_days: int
    days_since_success: int | None
    health: Health


class DatasetHealthResponse(BaseModel):
    items: list[DatasetHealthItem]
    counts: dict[str, int]


def classify(row: dict[str, Any], now: datetime | None = None) -> DatasetHealthItem:
    """Phân loại một bộ dữ liệu (hàm thuần): ngừng dùng, có lỗi, lâu chưa cập nhật, chưa có, tốt."""
    limit = stale_after_days(str(row["dataset_code"]))
    age = days_since(row.get("last_success_at"), now)
    read, passed = row.get("records"), row.get("valid_records")
    if row.get("status") != "ACTIVE":
        health: Health = "inactive"
    elif row.get("open_issues") or row.get("last_job_status") == "FAILED":
        health = "issues"
    elif row.get("last_success_at") is None:
        health = "never"
    elif age is not None and age > limit:
        health = "stale"
    else:
        health = "ok"
    return DatasetHealthItem(
        **{k: v for k, v in row.items() if k != "valid_records"},
        valid_rate=round(passed * 100 / read, 1) if read and passed is not None else None,
        stale_after_days=limit,
        days_since_success=age,
        health=health,
    )


def summarize(items: list[DatasetHealthItem]) -> DatasetHealthResponse:
    ordered = sorted(
        items, key=lambda i: (HEALTH_ORDER[i.health], -i.open_issues, i.domain, i.dataset_name)
    )
    counts = {key: sum(1 for i in items if i.health == key) for key in HEALTH_ORDER}
    return DatasetHealthResponse(items=ordered, counts={"total": len(items), **counts})


async def dataset_health(db: AsyncSession) -> DatasetHealthResponse:
    rows = (await db.execute(text(_SQL))).mappings().all()
    return summarize([classify(dict(row)) for row in rows])
