"""Hợp đồng đọc báo cáo Gold của trưởng phòng."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.staff.contracts import schemas as staff_schemas
from app.shared.reporting import (
    AnalyticsFilters as SharedAnalyticsFilters,
)
from app.shared.reporting import (
    Domain,
    GoldMetric,
    MetricPage,
    ReportFilters,
)

__all__ = [
    "AnalyticsFilters",
    "Domain",
    "GoldMetric",
    "ManagerContext",
    "ManagerIssueFilters",
    "ManagerOverview",
    "MetricPage",
    "ReportFilters",
    "SourceStats",
]


class ManagerContext(BaseModel):
    user_id: int
    roles: list[str]
    domains: list[staff_schemas.DomainChoice]
    departments: list[staff_schemas.DepartmentChoice]
    default_domain: str | None
    needs_department_assignment: bool = False
    needs_department_configuration: bool = False
    data_layer: Literal["GOLD"] = "GOLD"
    note: str


class ManagerIssueFilters(staff_schemas.IssueFilters):
    model_config = ConfigDict(extra="forbid")
    domain: Domain | None = None
    dataset_id: int | None = Field(default=None, gt=0)
    assignee: str | None = Field(default=None, max_length=100)


class ManagerIssue(staff_schemas.IssueRead):
    assignee_name: str | None = None


class ManagerIssueDetail(staff_schemas.IssueDetail):
    assignee_name: str | None = None


class ManagerCatalogFilters(ReportFilters):
    search: str | None = Field(default=None, max_length=200)


class AnalyticsFilters(SharedAnalyticsFilters):
    published_from: date | None = None
    published_through: date | None = None

    @model_validator(mode="after")
    def ordered_period(self):
        if (
            self.published_from
            and self.published_through
            and self.published_from > self.published_through
        ):
            raise ValueError("Ngày bắt đầu phải trước hoặc bằng ngày kết thúc")
        return self


class BusinessStatisticsFilters(ReportFilters):
    search: str | None = Field(default=None, max_length=100)
    updated_from: date | None = None
    updated_through: date | None = None

    @model_validator(mode="after")
    def ordered_period(self):
        if self.updated_from and self.updated_through and self.updated_from > self.updated_through:
            raise ValueError("Ngày bắt đầu phải trước hoặc bằng ngày kết thúc")
        return self


class BusinessStatistic(BaseModel):
    name: str | None
    count: int


class BusinessStatisticsPage(BaseModel):
    items: list[BusinessStatistic]
    total: int


class SourceStats(BaseModel):
    total: int = 0
    current: int = 0
    not_started: int = 0
    queued: int = 0
    running: int = 0
    retry_wait: int = 0
    failed: int = 0
    superseded: int = 0


class HRHeadcounts(BaseModel):
    employees: int
    departments: int
    assignments: int
    lecturers: int


class ManagerOverview(BaseModel):
    data_layer: Literal["GOLD"] = "GOLD"
    status: Literal["READY", "PARTIAL", "PENDING", "NO_DATA"]
    datasets: int
    sources: SourceStats
    last_updated_at: datetime | None
    kpis: MetricPage
    issues: staff_schemas.IssueStats
    hr_headcounts: HRHeadcounts | None = None
    note: str = "Số bản ghi theo từng nguồn Gold; không cộng thành số người duy nhất."


class CenterFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    start: date | None = None
    end: date | None = None
    search: str | None = Field(default=None, max_length=150)
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2**31 - 1)
    format: Literal["preview", "pdf", "xlsx"] = "preview"

    @model_validator(mode="after")
    def valid_period(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("Ngày bắt đầu phải trước hoặc bằng ngày kết thúc")
        if self.end == date.max:
            raise ValueError("Ngày kết thúc vượt phạm vi hỗ trợ")
        return self
