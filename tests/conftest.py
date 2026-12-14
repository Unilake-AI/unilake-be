"""Cấu hình chung cho test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.core.config import settings


@pytest.fixture(autouse=True)
def _offline_llm_provider() -> Iterator[None]:
    """Test không bao giờ gọi LLM thật, kể cả khi `.env` bật LLM_PROVIDER=cloud."""
    original = settings.llm_provider
    settings.llm_provider = "mock"
    yield
    settings.llm_provider = original


async def _no_data_version(_db: object) -> None:
    return None


@pytest.fixture(autouse=True)
def _no_dashboard_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dashboard không dùng cache trong test: DB giả trả kết quả theo thứ tự truy vấn, và kết
    quả của test trước không được rò sang test sau. Test riêng của cache tự bật lại."""
    monkeypatch.setattr("app.repositories.manager_analytics_repo.data_version", _no_data_version)
