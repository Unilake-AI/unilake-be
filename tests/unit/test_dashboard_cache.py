"""Cache dashboard theo phiên bản dữ liệu: dùng lại khi dữ liệu chưa đổi, tính lại khi đổi."""

from __future__ import annotations

import pytest

from app.modules.manager.analytics_schemas import ManagerDashboardFilters, ManagerDashboardResponse
from app.repositories import manager_analytics_repo as repo


@pytest.mark.asyncio
async def test_dashboard_reuses_result_until_data_version_changes(monkeypatch) -> None:
    version = {"value": "v1"}
    calls: list[str] = []

    async def fake_version(_db):
        return version["value"]

    async def fake_academic(_db, departments, filters):
        calls.append(filters.domain)
        return ManagerDashboardResponse(
            domain="academic",
            dataset_id=None,
            data_freshness=None,
            metrics=[],
            charts=[],
            filters=[],
        )

    monkeypatch.setattr(repo, "data_version", fake_version)
    monkeypatch.setattr(repo, "_academic_dashboard", fake_academic)
    monkeypatch.setattr(repo, "_dashboard_cache", {})
    filters = ManagerDashboardFilters(domain="academic")

    first = await repo.dashboard_for(object(), "academic", (2,), filters)
    first.metrics.append("đã sửa ở nơi gọi")  # type: ignore[arg-type]
    second = await repo.dashboard_for(object(), "academic", (2,), filters)
    assert calls == ["academic"]
    assert second.metrics == []  # bản trong cache không bị nơi gọi sửa theo

    await repo.dashboard_for(object(), "academic", (1, 2), filters)
    assert len(calls) == 2  # phạm vi phòng ban khác là khóa khác

    version["value"] = "v2"
    await repo.dashboard_for(object(), "academic", (2,), filters)
    assert len(calls) == 3
