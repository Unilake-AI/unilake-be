"""Hợp đồng dashboard điều hành của VIEWER (Ban Giám hiệu): số liệu gộp 3 phòng.

Dùng lại kiểu KPI, biểu đồ, bảng của dashboard nhân sự để giao diện dùng chung component;
mỗi KPI và cảnh báo gắn phòng nguồn để người xem biết số liệu đến từ đâu.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.shared.hr_dashboard import HrChart, HrKpi, HrTable

ExecutiveDomain = Literal["academic", "admissions", "hr", "university", "data"]


class ExecutiveKpi(HrKpi):
    domain: ExecutiveDomain
    # Tab giao diện có phân tích chi tiết của chỉ số.
    href: str | None = None


class ExecutiveMeta(BaseModel):
    report: str
    as_of: date
    # Thời điểm dữ liệu nghiệp vụ được đồng bộ gần nhất của từng phòng.
    data_freshness: dict[str, datetime | None] = Field(default_factory=dict)
    scope_note: str
    applied_filters: dict[str, int | str] = Field(default_factory=dict)


class ExecutiveDashboard(BaseModel):
    meta: ExecutiveMeta
    kpis: list[ExecutiveKpi] = Field(default_factory=list)
    charts: list[HrChart] = Field(default_factory=list)
    tables: list[HrTable] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ExecutiveAlert(BaseModel):
    key: str
    severity: Literal["high", "medium", "low"]
    domain: ExecutiveDomain
    title: str
    detail: str
    value: int | float | None = None
    unit_label: str = ""
    # Luật sinh cảnh báo, viết bằng lời để người xem kiểm chứng được.
    rule: str
    href: str | None = None


class ExecutiveAlerts(BaseModel):
    meta: ExecutiveMeta
    items: list[ExecutiveAlert] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
