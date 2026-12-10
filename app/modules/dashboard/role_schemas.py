"""Versioned contracts for the 35 role dashboards (operational and published)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from app.shared.stats_contracts import StatChart, StatKpiCard  # noqa: TC001


class RoleDashboardFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: int | None = Field(None, gt=0, le=2**63 - 1)
    academic_year: str | None = Field(None, min_length=1, max_length=50)
    semester_code: str | None = Field(None, min_length=1, max_length=50)
    faculty_code: str | None = Field(None, min_length=1, max_length=50)
    major_code: str | None = Field(None, min_length=1, max_length=50)
    year_label: str | None = Field(None, min_length=1, max_length=50)
    method_code: str | None = Field(None, min_length=1, max_length=50)
    department_code: str | None = Field(None, min_length=1, max_length=50)
    position_code: str | None = Field(None, min_length=1, max_length=50)
    application_from: date | None = None
    application_through: date | None = None
    granularity: Literal["day", "week", "month"] = "month"
    horizon_days: int = Field(60, ge=7, le=180)
    limit: int = Field(25, ge=1, le=100)
    offset: int = Field(0, ge=0, le=100000)

    @model_validator(mode="after")
    def dates_ordered(self):
        if self.application_from and self.application_through:
            if self.application_from > self.application_through:
                raise ValueError("application_from must not exceed application_through")
            if (self.application_through - self.application_from).days > 3660:
                raise ValueError("Date range must not exceed 10 years")
        return self


class DashboardMeta(BaseModel):
    schema_version: str = "1.0"
    metric_definition_version: str = "2026-12-10"
    role: str
    domain: Literal["academic", "admissions", "hr", "university"]
    report: str
    data_layer: Literal["OPERATIONAL", "PUBLISHED"]
    data_state: Literal["READY", "NO_DATA", "NO_SOURCE", "PARTIAL", "UNPUBLISHED"]
    generated_at: datetime
    timezone: str = "Asia/Ho_Chi_Minh"
    applied_filters: dict[str, JsonValue] = Field(default_factory=dict)
    source_dataset_ids: list[int] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    snapshot_id: str | None = None


class RoleDashboardResponse(BaseModel):
    meta: DashboardMeta
    kpis: list[StatKpiCard] = Field(default_factory=list)
    charts: list[StatChart] = Field(default_factory=list)
    items: list[dict[str, JsonValue]] = Field(default_factory=list)
    total: int | None = None
    limit: int | None = None
    offset: int | None = None
    unsupported: list[str] = Field(default_factory=list)
