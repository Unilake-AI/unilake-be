"""Hợp đồng dữ liệu của dashboard phòng Nhân sự (HR_MANAGER và HR_STAFF).

Mỗi chỉ số và biểu đồ kèm `description` nói rõ cách tính, để người xem hiểu con số
mà không cần đọc mã nguồn. Chỉ số chưa đủ dữ liệu để kết luận trả `value=None` kèm
`NOT_EVALUATED`, không trả 0.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

HrAvailability = Literal["AVAILABLE", "NO_DATA", "NOT_EVALUATED"]


class HrKpi(BaseModel):
    key: str
    label: str
    value: int | float | None
    unit_label: str
    availability_status: HrAvailability = "AVAILABLE"
    # Tỷ lệ % luôn kèm tử số/mẫu số để hiển thị "x/y".
    numerator: int | None = None
    denominator: int | None = None
    description: str
    note: str | None = None


class HrChartItem(BaseModel):
    key: str
    label: str
    value: int
    share_pct: float | None = None
    extra: dict[str, int | float | str | None] = Field(default_factory=dict)


class HrChart(BaseModel):
    chart_id: str
    title: str
    chart_type: Literal["bar", "donut", "line"]
    unit_label: str
    description: str
    availability_status: HrAvailability = "AVAILABLE"
    items: list[HrChartItem] = Field(default_factory=list)
    note: str | None = None


class HrDashboardMeta(BaseModel):
    audience: Literal["manager", "staff"]
    report: str
    as_of: date
    data_freshness: datetime | None = None
    source_datasets: int
    scope_note: str
    applied_filters: dict[str, int | str] = Field(default_factory=dict)


class HrDashboard(BaseModel):
    meta: HrDashboardMeta
    kpis: list[HrKpi] = Field(default_factory=list)
    charts: list[HrChart] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class HrProfileGap(BaseModel):
    employee_id: int
    employee_code: str
    full_name: str
    status_label: str
    is_lecturer: bool
    missing_fields: list[str]
    missing_labels: list[str]


class HrProfileQuality(HrDashboard):
    items: list[HrProfileGap] = Field(default_factory=list)
    total: int = 0
    limit: int
    offset: int


class HrAssignmentAlert(BaseModel):
    reason_code: Literal["DEPARTED_ACTIVE", "OVERDUE_ACTIVE", "EXPIRING_SOON", "UNASSIGNED"]
    reason_label: str
    employee_id: int
    employee_code: str
    full_name: str
    status_label: str
    assignment_id: int | None = None
    department_name: str | None = None
    position_name: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    # Âm: đã quá hạn bao nhiêu ngày.
    days_remaining: int | None = None


class HrAssignmentAlerts(HrDashboard):
    horizon_days: int
    items: list[HrAssignmentAlert] = Field(default_factory=list)
    total: int = 0
    limit: int
    offset: int
