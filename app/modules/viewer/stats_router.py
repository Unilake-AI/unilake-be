"""University-wide Gold-backed executive statistics endpoints for VIEWER (Ban Giám hiệu)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.modules.viewer.dependencies import DB, Viewer  # noqa: TC001
from app.modules.viewer.stats_schemas import (
    ViewerExecutiveOverviewResponse,
    ViewerGovernanceHealthResponse,
    ViewerStatsFilters,
)
from app.repositories import viewer_stats_repo
from app.shared.stats_contracts import StatsEnvelope

router = APIRouter(prefix="/stats")


@router.get("/executive-overview", response_model=ViewerExecutiveOverviewResponse)
async def executive_overview(
    _viewer: Viewer, db: DB, filters: Annotated[ViewerStatsFilters, Query()]
) -> ViewerExecutiveOverviewResponse:
    return await viewer_stats_repo.viewer_executive_overview(db, filters)


@router.get("/academic-summary", response_model=StatsEnvelope)
async def academic_summary(
    _viewer: Viewer, db: DB, filters: Annotated[ViewerStatsFilters, Query()]
) -> StatsEnvelope:
    return await viewer_stats_repo.viewer_academic_summary(db, filters)


@router.get("/admissions-summary", response_model=StatsEnvelope)
async def admissions_summary(
    _viewer: Viewer, db: DB, filters: Annotated[ViewerStatsFilters, Query()]
) -> StatsEnvelope:
    return await viewer_stats_repo.viewer_admissions_summary(db, filters)


@router.get("/hr-summary", response_model=StatsEnvelope)
async def hr_summary(
    _viewer: Viewer, db: DB, filters: Annotated[ViewerStatsFilters, Query()]
) -> StatsEnvelope:
    return await viewer_stats_repo.viewer_hr_summary(db, filters)


@router.get("/data-governance-health", response_model=ViewerGovernanceHealthResponse)
async def data_governance_health(_viewer: Viewer, db: DB) -> ViewerGovernanceHealthResponse:
    return await viewer_stats_repo.viewer_data_governance_health(db)
