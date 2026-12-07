"""Authorize a report and build the document shared by preview and exports."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from app.core.exceptions import AppException
from app.modules.manager import report_registry as registry
from app.modules.manager.exploration import catalog as catalog_page
from app.modules.manager.schemas import ReportFilters
from app.repositories import manager_reporting_repo as store

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess
    from app.modules.manager.schemas import CenterFilters


EXPORT_LIMIT = 2_000
_TRANSLATED = {
    "status",
    "employee_status",
    "assignment_status",
    "student_status",
    "class_status",
    "admission_status",
    "enrollment_status",
    "review_status",
    "summary_status",
    "update_status",
    "processing_status",
    "teaching_role",
    "degree_level",
}


async def available(db: AsyncSession, access: ManagerAccess, domain: str, *, analysis=False):
    access.require_scope(domain)
    items = {
        **registry.REGISTRY[domain],
        **registry.COMMON,
        **await store.published_topics(db, access, domain),
    }
    if not await db.run_sync(
        lambda session: store.approval_state(session.connection(), access, domain)
    ):
        items.pop("approvals")
    if analysis:
        from app.modules.manager.schemas import CenterFilters

        for code, report in tuple(items.items()):
            if report.source == "approvals":
                continue
            counts = report.source == "counts"
            rows, total = await store.rows(
                db, access, domain, report, CenterFilters(), 0, 20 if counts else 1
            )
            if not total or (counts and not any(row["count"] for row in rows)):
                items.pop(code)
    return {
        "reports": [report.descriptor(code, domain) for code, report in items.items()],
        "history_available": False,
    }


def display_value(key, value):
    if value is None:
        return None
    if key in _TRANSLATED:
        return registry.STATUS.get(str(value).upper())
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(store.LOCAL)
    return value


async def build(
    db: AsyncSession, access: ManagerAccess, domain: str, code: str, filters: CenterFilters
):
    access.require_scope(domain)
    report = registry.REGISTRY[domain].get(code) or registry.COMMON.get(code)
    if report is None:
        report = (await store.published_topics(db, access, domain)).get(code)
    if report is None:
        raise AppException("Không tìm thấy báo cáo.", status_code=404, code="REPORT_NOT_FOUND")
    if report.source == "counts" and filters.search:
        raise AppException(
            "Báo cáo tổng quan không có bộ lọc tìm kiếm.",
            status_code=422,
            code="REPORT_FILTER_NOT_SUPPORTED",
        )
    dataset_name = "Tất cả bộ dữ liệu được cấp quyền"
    if filters.dataset_id is not None:
        datasets = await catalog_page(
            db, access, ReportFilters(domain=domain, dataset_id=filters.dataset_id, limit=1)
        )
        if not datasets.items:
            raise AppException(
                "Không tìm thấy bộ dữ liệu trong phạm vi được xem.",
                status_code=404,
                code="REPORT_DATASET_NOT_FOUND",
            )
        dataset_name = datasets.items[0].dataset_name

    export = filters.format != "preview"
    rows, total = await store.rows(
        db,
        access,
        domain,
        report,
        filters,
        offset=0 if export else filters.offset,
        limit=EXPORT_LIMIT + 1 if export else filters.limit,
    )
    if export and (total > EXPORT_LIMIT or len(rows) > EXPORT_LIMIT):
        raise AppException(
            f"Báo cáo có hơn {EXPORT_LIMIT:,} dòng. Hãy thu hẹp khoảng thời gian hoặc chọn một bộ dữ liệu.",
            status_code=422,
            code="REPORT_EXPORT_LIMIT",
        )

    departments = {dept for area, dept in access.scopes if area == domain}
    department = ", ".join(
        item.department_name
        for item in access.context.departments
        if item.department_id in departments
    )
    state = "READY" if total else "NO_DATA"
    if (
        report is registry.COMMON["quality"]
        and rows
        and all(row["valid_rows"] is None and row["rows_to_fix"] is None for row in rows)
    ):
        state = "NOT_UPDATED"
    note = {
        "NO_DATA": "Chưa có dữ liệu phù hợp với bộ lọc.",
        "NOT_UPDATED": "Các lần nạp được hiển thị chưa có kết quả kiểm tra dữ liệu.",
    }.get(state)
    if code == "years" and domain == "admissions" and total == 1:
        note = "Chỉ có số liệu của một năm trong phạm vi đã chọn."
    summary = [("Tổng số dòng báo cáo", total)]
    if report is registry.COMMON["quality"]:
        for field, label in (
            ("valid_rows", "Dòng hợp lệ"),
            ("rows_to_fix", "Dòng cần sửa"),
        ):
            values = [row[field] for row in rows if row[field] is not None]
            if values:
                summary.append((label if export else f"{label} trong trang", sum(values)))
    if report.source == "group" and report.view in {"assignments", "results", "enrollment"}:
        rows = [{**row, "name": registry.STATUS.get(str(row["name"]).upper())} for row in rows]
    if report.source == "published" and state == "READY":
        note = registry.PUBLISHED[domain][code][1].description + " Mỗi nguồn được trình bày riêng."
    return {
        "report": report.descriptor(code, domain),
        "department": department,
        "created_at": datetime.now(store.LOCAL),
        "filters": {
            "Bộ dữ liệu": dataset_name,
            "Từ ngày": filters.start or "Không giới hạn",
            "Đến ngày": filters.end or "Không giới hạn",
            "Tìm kiếm": filters.search.strip() if filters.search else None,
            "Mốc thời gian": report.date_label,
        },
        "status": state,
        "note": note,
        "columns": report.labels,
        "rows": [[display_value(key, row.get(key)) for key in report.columns] for row in rows],
        "total": total,
        "offset": 0 if export else filters.offset,
        "summary": summary,
    }


def display_date(value):
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y %H:%M")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    return "Chưa có" if value is None else str(value)
