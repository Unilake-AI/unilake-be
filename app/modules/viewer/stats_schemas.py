"""Schemas for VIEWER (Ban Giám hiệu) university-wide executive statistics APIs."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.shared.reporting import Domain  # noqa: TC001
from app.shared.stats_contracts import AvailabilityStatus, StatsEnvelope


class ViewerStatsFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(default=None, gt=0, le=2**63 - 1)


class DomainExecutivePillar(BaseModel):
    domain: Domain
    domain_name: str
    readiness_status: str
    active_datasets: int
    gold_current_sources: int
    gold_total_sources: int
    last_published_at: datetime | None = None
    headline_label: str
    headline_value: int | None = None
    headline_unit: str
    availability_status: AvailabilityStatus


class ViewerExecutiveOverviewResponse(StatsEnvelope):
    pillars: list[DomainExecutivePillar] = Field(default_factory=list)


class DomainGovernanceHealthItem(BaseModel):
    domain: Domain
    domain_name: str
    readiness_status: str
    active_datasets: int
    datasets_without_scope: int
    gold_current: int
    gold_total: int
    gold_failed: int
    sync_failed: int
    latest_cleaning_passed: int
    latest_cleaning_quarantined: int
    issues_assigned: int
    issues_pending_verification: int
    issues_verified: int
    last_published_at: datetime | None = None


class ViewerGovernanceHealthResponse(StatsEnvelope):
    domains: list[DomainGovernanceHealthItem] = Field(default_factory=list)
