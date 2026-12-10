"""Shared Pydantic contracts for role-based dashboard statistics and charts."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

AvailabilityStatus = Literal[
    "AVAILABLE",
    "NO_DATA",
    "NOT_EVALUATED",
    "UNSUPPORTED_API",
    "UNPUBLISHED",
]

ChartType = Literal[
    "bar",
    "line",
    "donut",
    "stacked_bar",
    "funnel",
    "histogram",
    "table",
]


ASSIGNMENTS_NOT_IMPORTED = (
    "Chưa có dữ liệu phân công của nhân sự trong phạm vi; không suy ra là chưa phân công."
)
QUALIFICATIONS_NOT_IMPORTED = (
    "Chưa có dữ liệu văn bằng nhân sự trong phạm vi; không suy ra là không có văn bằng."
)


def missing_by_field_note(email: int | None, phone: int | None, birth_date: int | None) -> str:
    """Split a combined "missing contact or birth date" count into its fields."""
    return f"Thiếu email: {email or 0}; điện thoại: {phone or 0}; ngày sinh: {birth_date or 0}."


def pct(numerator: int | float, denominator: int | float) -> float | None:
    """Compute percentage rounded to 2 decimals; return None if denominator <= 0."""
    if denominator <= 0:
        return None
    return float(round(Decimal(str(numerator)) * Decimal(100) / Decimal(str(denominator)), 2))


class StatKpiCard(BaseModel):
    key: str
    label: str
    value: int | float | None = None
    unit: str
    unit_label: str
    availability_status: AvailabilityStatus = "AVAILABLE"
    delta_value: int | float | None = None
    delta_pct: float | None = None
    note: str | None = None
    numerator: int | float | None = None
    denominator: int | float | None = None


class StatChartPoint(BaseModel):
    key: str | None = None
    label: str
    value: int | float
    extra: dict[str, int | float | str | bool | None] = Field(default_factory=dict)


class StatChartSeries(BaseModel):
    series_key: str
    label: str
    unit: str
    points: list[StatChartPoint] = Field(default_factory=list)


class StatChart(BaseModel):
    chart_id: str
    title: str
    chart_type: ChartType
    counting_unit: str
    unit_label: str
    data_source: str
    availability_status: AvailabilityStatus = "AVAILABLE"
    items: list[StatChartPoint] = Field(default_factory=list)
    series: list[StatChartSeries] = Field(default_factory=list)
    note: str | None = None


class UnsupportedNotice(BaseModel):
    feature_key: str
    label: str
    availability_status: Literal["UNSUPPORTED_API"] = "UNSUPPORTED_API"
    reason: str


class StatsEnvelope(BaseModel):
    role_scope: str
    domain: str
    data_freshness: datetime | None = None
    availability_status: AvailabilityStatus = "AVAILABLE"
    kpis: list[StatKpiCard] = Field(default_factory=list)
    charts: list[StatChart] = Field(default_factory=list)
    unsupported: list[UnsupportedNotice] = Field(default_factory=list)
    note: str | None = None
