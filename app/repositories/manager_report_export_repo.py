"""Lịch sử xuất báo cáo của trưởng phòng (bảng `app.manager_report_export`).

Chỉ lưu tham số để tạo lại tệp, không lưu nội dung tệp. Mọi trưởng phòng cùng phạm vi đều xem
được lịch sử của phạm vi đó (ai xuất gì, lúc nào), để không phải lập lại cùng một báo cáo.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel
from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess

ExportKind = Literal["report", "list"]

_INSERT = """
INSERT INTO app.manager_report_export
    (app_user_id, domain, export_kind, code, title, file_format, params, scope_label, row_count)
VALUES (:user, :domain, :kind, :code, :title, :format, CAST(:params AS jsonb), :scope, :rows)
"""

_RECENT = """
SELECT x.export_id, x.export_kind, x.code, x.title, x.file_format, x.params, x.scope_label,
       x.row_count, x.created_at, x.app_user_id,
       COALESCE(e.full_name, u.username) AS exported_by
FROM app.manager_report_export x
JOIN app.app_user u ON u.app_user_id = x.app_user_id
LEFT JOIN app.employee e ON e.employee_id = u.employee_id
WHERE x.domain = :domain
ORDER BY x.created_at DESC, x.export_id DESC
LIMIT :limit
"""


class ReportExportItem(BaseModel):
    export_id: int
    export_kind: ExportKind
    code: str
    title: str
    file_format: Literal["pdf", "xlsx"]
    params: dict[str, str]
    scope_label: str | None
    row_count: int | None
    created_at: datetime
    exported_by: str
    mine: bool


class ReportExportHistory(BaseModel):
    items: list[ReportExportItem]


async def record(
    db: AsyncSession,
    access: ManagerAccess,
    *,
    domain: str,
    kind: ExportKind,
    code: str,
    title: str,
    file_format: str,
    params: dict[str, Any],
    scope_label: str | None,
    row_count: int | None,
) -> None:
    """Ghi một lần xuất đã tạo tệp thành công (chỉ các tham số khác rỗng)."""
    access.require_scope(domain)
    clean = {key: str(value) for key, value in params.items() if value not in (None, "")}
    await db.execute(
        text(_INSERT),
        {
            "user": access.context.user_id,
            "domain": domain,
            "kind": kind,
            "code": code,
            "title": title[:200],
            "format": file_format,
            "params": json.dumps(clean, ensure_ascii=False),
            "scope": scope_label[:300] if scope_label else None,
            "rows": row_count,
        },
    )


async def recent(
    db: AsyncSession, access: ManagerAccess, domain: str, limit: int = 10
) -> ReportExportHistory:
    access.require_scope(domain)
    rows = (await db.execute(text(_RECENT), {"domain": domain, "limit": limit})).mappings()
    return ReportExportHistory(
        items=[
            ReportExportItem(
                **{k: v for k, v in row.items() if k != "app_user_id"},
                mine=row["app_user_id"] == access.context.user_id,
            )
            for row in rows
        ]
    )
