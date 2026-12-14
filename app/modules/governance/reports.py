"""Read-only operational reports for the Data Admin workspace."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import Depends, Query, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import AppException
from app.dependencies import get_db
from app.repositories import governance_reporting_repo as store

EXPORT_LIMIT = 2000
Domain = Literal["hr", "academic", "admissions"]
DOMAINS = {"hr": "Nhân sự", "academic": "Đào tạo", "admissions": "Tuyển sinh"}
STATUS = {
    "QUEUED": "Đang chờ",
    "RUNNING": "Đang xử lý",
    "SUCCESS": "Đã tiếp nhận",
    "FAILED": "Thất bại",
    "REJECTED": "Bị từ chối",
    "RETRY_WAIT": "Chờ thử lại",
    "ASSIGNED": "Cần xử lý",
    "PENDING_VERIFICATION": "Chờ xác minh",
    "VERIFIED": "Đã xác minh",
    "PUBLISHED": "Đã công bố",
    "PUBLISHED_WITH_QUARANTINE": "Đã công bố phần hợp lệ",
    "NOT_STARTED": "Chưa công bố",
    "SKIPPED": "Đã bỏ qua",
    "SUCCEEDED": "Đã tổng hợp",
    "SUPERSEDED": "Đã có phiên bản thay thế",
    "SYNCED": "Đã cập nhật",
    "BLOCKED": "Bị chặn",
    "UNKNOWN": "Chưa xác định",
}
ERRORS = {
    "MISSING_REQUIRED_FIELD": "Thiếu trường bắt buộc",
    "MISSING_REQUIRED_VALUE": "Thiếu giá trị bắt buộc",
    "INVALID_TYPE": "Sai kiểu dữ liệu",
    "INVALID_VALUE": "Giá trị không hợp lệ",
    "REFERENCE_NOT_FOUND": "Không tìm thấy dữ liệu tham chiếu",
    "DUPLICATE_KEY": "Trùng khóa nghiệp vụ",
    "UNKNOWN_REFERENCE_CODE": "Không tìm thấy mã tham chiếu",
    "UPSTREAM_ROW_REJECTED": "Dữ liệu phụ thuộc chưa hợp lệ",
}
DB = Annotated[AsyncSession, Depends(get_db)]


class ReportFilters(BaseModel):
    domain: Domain | None = None
    dataset_id: int | None = Field(None, gt=0)
    start: date | None = Field(None, lt=date.max)
    end: date | None = Field(None, lt=date.max)
    format: Literal["preview", "xlsx", "pdf"] = "preview"
    limit: int = Field(20, ge=1, le=100)
    offset: int = Field(0, ge=0)

    @model_validator(mode="after")
    def check_dates(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("Ngày kết thúc phải từ ngày bắt đầu trở đi")
        return self


@dataclass(frozen=True)
class Report:
    title: str
    date_label: str
    labels: tuple[str, ...]
    chart: bool = False


REGISTRY = {
    "overview": Report(
        "Tình hình tiếp nhận theo ngày",
        "Ngày tiếp nhận",
        ("Ngày", "Lượt nạp", "Đã tiếp nhận", "Thất bại hoặc từ chối"),
        True,
    ),
    "department-quality": Report(
        "Chất lượng theo phòng ban",
        "Ngày bắt đầu kiểm tra",
        ("Phòng ban", "Dòng đã kiểm tra", "Dòng hợp lệ", "Dòng cách ly", "Dòng trùng được gộp"),
        True,
    ),
    "dataset-quality": Report(
        "Chất lượng theo bộ dữ liệu",
        "Ngày bắt đầu kiểm tra",
        ("Bộ dữ liệu", "Dòng đã kiểm tra", "Dòng hợp lệ", "Dòng cách ly", "Dòng trùng được gộp"),
        True,
    ),
    "errors": Report(
        "Thống kê nhóm lỗi", "Ngày bắt đầu kiểm tra", ("Nhóm lỗi", "Hồ sơ cách ly"), True
    ),
    "quarantine": Report(
        "Danh sách dữ liệu cách ly",
        "Ngày bắt đầu kiểm tra",
        ("Bộ dữ liệu", "Tệp nguồn", "Vị trí nguồn", "Ngày bắt đầu kiểm tra"),
    ),
    "corrections": Report(
        "Tiến độ yêu cầu sửa lỗi",
        "Ngày tạo yêu cầu",
        ("Yêu cầu", "Bộ dữ liệu", "Phòng ban", "Trạng thái", "Ngày tạo"),
    ),
    "performance": Report(
        "Hiệu suất xử lý tệp",
        "Ngày tiếp nhận",
        ("Ngày", "Lượt có thời điểm bắt đầu và kết thúc", "Thời gian xử lý trung bình (giây)"),
        True,
    ),
    "publications": Report(
        "Lịch sử công bố",
        "Ngày kết thúc tổng hợp",
        ("Bộ dữ liệu", "Kết quả tổng hợp", "Thời điểm tổng hợp"),
    ),
    "synchronization": Report(
        "Tình hình đồng bộ dữ liệu",
        "Ngày tạo lượt tổng hợp",
        ("Bộ dữ liệu", "Kết quả tổng hợp", "Kết quả cập nhật nghiệp vụ", "Ngày tạo lượt tổng hợp"),
    ),
    "synchronization-status": Report(
        "Phân bố kết quả cập nhật nghiệp vụ",
        "Ngày tạo lượt tổng hợp",
        ("Kết quả cập nhật", "Lượt tổng hợp"),
        True,
    ),
    "approvals": Report(
        "Lịch sử phê duyệt",
        "Ngày quyết định",
        ("Bộ dữ liệu", "Phiên bản quy tắc", "Quyết định", "Thời điểm"),
    ),
}


def describe(code, report):
    return {"code": code, "title": report.title, "chart": report.chart}


def catalog():
    return [describe(code, report) for code, report in REGISTRY.items()]


def present_row(code, row):
    result = list(row)
    for index, value in enumerate(result):
        if isinstance(value, datetime):
            result[index] = (value if value.tzinfo else value.replace(tzinfo=store.UTC)).astimezone(
                store.LOCAL
            )
    if code == "errors":
        result[0] = ERRORS.get(result[0], f"Mã kiểm tra {result[0]}")
    for index in {
        "corrections": [3],
        "publications": [1],
        "synchronization": [1, 2],
        "synchronization-status": [0],
    }.get(code, []):
        result[index] = (
            STATUS.get(result[index], STATUS["UNKNOWN"])
            if result[index]
            else "Chưa có lượt cập nhật"
        )
    return result


async def read_report(code: str, db: DB, filters: Annotated[ReportFilters, Query()]):
    report = REGISTRY.get(code)
    if report is None:
        raise AppException("Không tìm thấy báo cáo", code="REPORT_NOT_FOUND", status_code=404)
    dataset_name = "Tất cả bộ dữ liệu"
    if filters.dataset_id is not None:
        matched_name = await store.dataset_name(db, filters)
        if matched_name is None:
            raise AppException(
                "Không tìm thấy bộ dữ liệu", code="REPORT_DATASET_NOT_FOUND", status_code=404
            )
        dataset_name = matched_name

    export = filters.format != "preview"
    offset = 0 if export else filters.offset
    page_limit = EXPORT_LIMIT if export else filters.limit
    chart_rows = []
    aggregates = []
    if code == "approvals":
        all_rows = await db.run_sync(
            lambda session: store.approval_rows(session.connection(), filters)
        )
        total = len(all_rows)
        rows = all_rows[offset : offset + page_limit]
    else:
        query = store.projections(code, filters, db.get_bind().dialect.name)
        subquery = query.order_by(None).subquery()
        total = int(await db.scalar(select(func.count()).select_from(subquery)) or 0)
        if code in {"department-quality", "dataset-quality"} and total:
            fields = list(subquery.c)[1:]
            totals = (await db.execute(select(*(func.sum(field) for field in fields)))).one()
            aggregates = list(zip(report.labels[1:], totals, strict=True))
        values = (await db.execute(query.limit(page_limit).offset(offset))).all()
        rows = [present_row(code, row) for row in values]
        if report.chart and total:
            points = (await db.execute(query.limit(10))).all()
            chart_rows = [present_row(code, row) for row in points]
            if code in {"overview", "performance"}:
                chart_rows.reverse()
    if export and total > EXPORT_LIMIT:
        raise AppException(
            "Hãy thu hẹp phạm vi để tải tối đa 2.000 dòng.",
            code="REPORT_EXPORT_LIMIT",
            status_code=422,
        )
    document: dict[str, Any] = {
        "report": describe(code, report),
        "department": DOMAINS.get(filters.domain, "Toàn trường"),
        "created_at": datetime.now(store.LOCAL),
        "filters": {
            "Bộ dữ liệu": dataset_name,
            "Từ ngày": filters.start or "Không giới hạn",
            "Đến ngày": filters.end or "Không giới hạn",
            "Mốc thời gian": report.date_label,
        },
        "summary": [("Tổng số dòng báo cáo", total), *aggregates],
        "status": "READY" if total else "NO_DATA",
        "note": (
            "Chưa có dữ liệu phù hợp với bộ lọc."
            if not total
            else "Theo kết quả kiểm tra hoàn tất gần nhất của từng lần nạp trong khoảng đã chọn."
            if code in {"department-quality", "dataset-quality", "errors", "quarantine"}
            else None
        ),
        "columns": report.labels,
        "rows": rows,
        "chart_rows": chart_rows,
        "chart_column": 2 if code == "performance" else 1,
        "total": total,
        "offset": offset,
    }
    headers = {"Cache-Control": "no-store"}
    if not export:
        return JSONResponse(jsonable_encoder(document), headers=headers)
    from app.modules.manager.contracts import excel, pdf

    renderer = pdf if filters.format == "pdf" else excel
    headers["Content-Disposition"] = f'attachment; filename="unilake-{code}.{filters.format}"'
    media_type = (
        "application/pdf"
        if filters.format == "pdf"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return Response(
        await run_in_threadpool(renderer, document), media_type=media_type, headers=headers
    )
