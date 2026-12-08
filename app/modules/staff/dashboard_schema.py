"""Response contract for the existing Staff dashboard route."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

MetricState = Literal["AVAILABLE", "NO_SOURCE", "NO_DATA", "NOT_APPLICABLE"]


class DashboardDrilldown(BaseModel):
    entity: str
    params: dict[str, str | int]


class DashboardSource(BaseModel):
    value: int
    label: str


class DashboardFilterOption(BaseModel):
    value: str
    label: str | None


class DashboardFilter(BaseModel):
    key: str
    label: str
    options: list[DashboardFilterOption]


class DashboardMetric(BaseModel):
    key: str
    label: str
    unit: str
    unit_kind: Literal["applicant", "application"] | None = None
    value: int | None
    state: MetricState
    definition: str
    source: str
    business_key: list[str]
    supported_filters: list[str]
    updated_at: datetime | None
    drilldown: DashboardDrilldown


class DashboardPoint(BaseModel):
    label: str | None
    value: int
    drilldown: DashboardDrilldown


class DashboardChart(BaseModel):
    label: str
    unit: str
    points: list[DashboardPoint]


class DashboardCheck(BaseModel):
    label: str
    action: str
    value: int
    unit: str
    drilldown: DashboardDrilldown


class AdmissionMajorAggregate(BaseModel):
    major_code: str
    major_name: str
    application_count: int
    finalized_count: int
    admitted_count: int
    rejected_count: int
    pending_result_count: int
    confirmed_count: int


class AdmissionMethodAggregate(BaseModel):
    method_code: str | None
    method_name: str
    application_count: int
    share_pct: float | None


class AdmissionTrendPoint(BaseModel):
    period_start: date
    period_end: date
    application_count: int


class AdmissionRegistrationTrend(BaseModel):
    granularity: Literal["day", "week", "month"]
    missing_application_date_count: int
    points: list[AdmissionTrendPoint]


class AdmissionAnalytics(BaseModel):
    unit: Literal["application"]
    state: MetricState
    application_count: int
    confirmed_applicant_count: int
    confirmed_applicant_unit: Literal["applicant"]
    unknown_method_count: int
    by_major: list[AdmissionMajorAggregate]
    by_method: list[AdmissionMethodAggregate]
    registration_trend: AdmissionRegistrationTrend


class StaffDashboard(BaseModel):
    domain: Literal["hr", "academic", "admissions"]
    dataset_id: int | None
    sources: list[DashboardSource]
    filters: list[DashboardFilter]
    metrics: list[DashboardMetric]
    charts: list[DashboardChart]
    checks: list[DashboardCheck]
    admissions_analytics: AdmissionAnalytics | None = None
