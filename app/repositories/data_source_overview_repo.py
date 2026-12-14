"""Nguồn dữ liệu nhìn theo việc của Data Admin: nạp vào bộ nào, của phòng nào, gần đây có hỏng không.

Chia hai nhóm:
- `connection`: kết nối tự động tới cơ sở dữ liệu/API, Data Admin cấu hình và chịu trách nhiệm.
- `upload`: nguồn hệ thống tự tạo khi phòng ban nạp tệp lần đầu vào một bộ dữ liệu.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel
from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

RECENT_RUNS = 5

_SQL = f"""
SELECT ds.data_source_id, ds.source_name, ds.source_type, ds.connection_type, ds.location,
       ds.is_active, ds.ingestion_count, ds.created_at,
       ss.source_system_id, ss.source_name AS system_name, ss.source_type AS system_type,
       d.dataset_id, d.dataset_name, d.dataset_code, d.domain,
       dep.department_name,
       runs.statuses AS recent_statuses,
       runs.last_run_at, runs.last_error
FROM app.data_source ds
JOIN app.source_system ss ON ss.source_system_id = ds.source_system_id
LEFT JOIN LATERAL (
    SELECT j.dataset_id FROM app.ingestion_job j
    WHERE j.data_source_id = ds.data_source_id
    ORDER BY j.created_at DESC LIMIT 1
) lj ON TRUE
LEFT JOIN app.dataset d ON d.dataset_id = COALESCE(
    CASE WHEN ds.configuration ->> 'upload_dataset_id' ~ '^[0-9]+$'
         THEN (ds.configuration ->> 'upload_dataset_id')::bigint END,
    lj.dataset_id
)
LEFT JOIN app.department dep ON dep.department_id = d.owner_department_id
LEFT JOIN LATERAL (
    SELECT array_agg(r.status ORDER BY r.created_at DESC, r.ingestion_job_id DESC) AS statuses,
           max(COALESCE(r.finished_at, r.started_at, r.created_at)) AS last_run_at,
           (array_agg(r.error_message ORDER BY r.created_at DESC, r.ingestion_job_id DESC))[1]
               AS last_error
    FROM (
        SELECT j.ingestion_job_id, j.status, j.created_at, j.finished_at, j.started_at,
               j.error_message
        FROM app.ingestion_job j
        WHERE j.data_source_id = ds.data_source_id
        ORDER BY j.created_at DESC, j.ingestion_job_id DESC
        LIMIT {RECENT_RUNS}
    ) r
) runs ON TRUE
"""

Kind = Literal["connection", "upload"]


class DataSourceOverviewItem(BaseModel):
    data_source_id: int
    source_name: str
    source_type: str
    connection_type: str | None
    location: str | None
    is_active: bool
    ingestion_count: int
    created_at: datetime
    source_system_id: int
    system_name: str
    kind: Kind
    dataset_id: int | None
    dataset_name: str | None
    dataset_code: str | None
    domain: str | None
    department_name: str | None
    # Mới nhất trước; SUCCESS | FAILED | RUNNING | QUEUED ...
    recent_statuses: list[str]
    last_run_at: datetime | None
    last_error: str | None
    failing: bool


class DataSourceOverview(BaseModel):
    items: list[DataSourceOverviewItem]
    counts: dict[str, int]


def to_item(row: dict[str, Any]) -> DataSourceOverviewItem:
    statuses = [str(s) for s in (row.get("recent_statuses") or [])]
    kind: Kind = "upload" if str(row.get("system_type")).upper() == "UPLOAD" else "connection"
    return DataSourceOverviewItem(
        **{k: v for k, v in row.items() if k not in {"recent_statuses", "system_type"}},
        kind=kind,
        recent_statuses=statuses,
        failing=bool(statuses) and statuses[0] == "FAILED",
    )


def summarize(items: list[DataSourceOverviewItem]) -> DataSourceOverview:
    """Nguồn hỏng đứng trước, sau đó theo phòng và tên bộ dữ liệu."""
    ordered = sorted(
        items,
        key=lambda i: (
            not i.failing,
            not i.is_active,
            i.department_name or "~",
            i.dataset_name or i.source_name,
        ),
    )
    return DataSourceOverview(
        items=ordered,
        counts={
            "systems": len({i.source_system_id for i in items}),
            "total": len(items),
            "active": sum(i.is_active for i in items),
            "inactive": sum(not i.is_active for i in items),
            "failing": sum(i.failing for i in items),
            "connection": sum(i.kind == "connection" for i in items),
            "upload": sum(i.kind == "upload" for i in items),
        },
    )


async def data_source_overview(db: AsyncSession) -> DataSourceOverview:
    rows = (await db.execute(text(_SQL))).mappings().all()
    return summarize([to_item(dict(row)) for row in rows])
