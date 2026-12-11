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
