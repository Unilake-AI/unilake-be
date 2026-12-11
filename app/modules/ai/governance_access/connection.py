"""Kết nối PostgreSQL chỉ-đọc riêng cho AI Governance & System Metadata (`ai_governance_reader`).

- Không dùng tài khoản DB chính (`db_user`) và không mở rộng `ai_gold_reader`.
- Fail closed khi thiếu `AI_GOV_DB_PASSWORD`.
- Ép `SET TRANSACTION READ ONLY`, `SET LOCAL statement_timeout`, luôn `rollback()`.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.core.exceptions import AppException

_ai_gov_engine: AsyncEngine | None = None
_ai_gov_session_factory: async_sessionmaker[AsyncSession] | None = None
_ai_gov_engine_url: str | None = None


def _build_gov_engine() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    global _ai_gov_engine, _ai_gov_session_factory, _ai_gov_engine_url

    url = settings.ai_gov_database_url
    if not url:
        raise AppException(
            "AI Governance read-only database credentials are not configured.",
            code="AI_GOV_CONFIG_MISSING",
            status_code=503,
        )

    if _ai_gov_engine is None or _ai_gov_engine_url != url:
        _ai_gov_engine = create_async_engine(
            url,
            echo=False,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            connect_args={
                "server_settings": {
                    "default_transaction_read_only": "on",
                    "statement_timeout": f"{settings.ai_gov_db_statement_timeout_ms}ms",
                    "search_path": "gov_meta",
                }
            },
        )
        _ai_gov_session_factory = async_sessionmaker(
            _ai_gov_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        _ai_gov_engine_url = url

    assert _ai_gov_session_factory is not None
    return _ai_gov_engine, _ai_gov_session_factory


def reset_ai_gov_engine() -> None:
    """Reset cached engine (dùng trong tests khi cấu hình thay đổi)."""
    global _ai_gov_engine, _ai_gov_session_factory, _ai_gov_engine_url
    _ai_gov_engine = None
    _ai_gov_session_factory = None
    _ai_gov_engine_url = None


@asynccontextmanager
async def ai_gov_readonly_session(
    timeout_ms: int | None = None,
) -> AsyncGenerator[AsyncSession, None]:
    """Mở giao dịch chỉ-đọc riêng trên schema `gov_meta`."""
    _, factory = _build_gov_engine()
    effective_timeout = timeout_ms or settings.ai_gov_db_statement_timeout_ms
    if effective_timeout <= 0 or effective_timeout > 30000:
        raise AppException(
            "Invalid AI Governance query timeout.",
            code="AI_GOV_INVALID_TIMEOUT",
            status_code=400,
        )

    async with factory() as session:
        try:
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(
                text(f"SET LOCAL statement_timeout = '{int(effective_timeout)}ms'")
            )
            yield session
        except AppException:
            raise
        except SQLAlchemyError as exc:
            raise AppException(
                "AI Governance read-only database is unavailable or query timed out.",
                code="SOURCE_UNAVAILABLE",
                status_code=503,
            ) from exc
        finally:
            await session.rollback()
