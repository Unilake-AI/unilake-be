"""Dedicated read-only PostgreSQL connection for AI Gold-only access.

- Never imports main business session/engine.
- Never falls back to main database URL.
- Fails closed when AI_GOLD_DB_PASSWORD is missing.
- Never logs credentials.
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

_ai_gold_engine: AsyncEngine | None = None
_ai_gold_session_factory: async_sessionmaker[AsyncSession] | None = None
_ai_gold_engine_url: str | None = None


def _build_engine() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """Tạo hoặc trả về async engine chỉ-đọc riêng cho AI (fail closed nếu thiếu cấu hình)."""
    global _ai_gold_engine, _ai_gold_session_factory, _ai_gold_engine_url

    # Lấy URL kết nối của role ai_gold_reader; nếu thiếu mật khẩu sẽ trả về None -> chặn luôn (fail closed)
    url = settings.ai_gold_database_url
    if not url:
        raise AppException(
            "AI Gold read-only database credentials are not configured.",
            code="AI_GOLD_CONFIG_MISSING",
            status_code=503,
        )

    # Khởi tạo pool riêng biệt, không dùng chung với engine chính của hệ thống
    if _ai_gold_engine is None or _ai_gold_engine_url != url:
        _ai_gold_engine = create_async_engine(
            url,
            echo=False,  # Tuyệt đối không in SQL hay thông tin kết nối ra log
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            connect_args={
                # Thiết lập phòng thủ nhiều lớp ngay ở mức kết nối PostgreSQL
                "server_settings": {
                    "default_transaction_read_only": "on",
                    "statement_timeout": f"{settings.ai_gold_db_statement_timeout_ms}ms",
                    "search_path": "gold",
                }
            },
        )
        _ai_gold_session_factory = async_sessionmaker(
            _ai_gold_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        _ai_gold_engine_url = url

    assert _ai_gold_session_factory is not None
    return _ai_gold_engine, _ai_gold_session_factory


def reset_ai_gold_engine() -> None:
    """Reset cached engine (used in tests when configuration changes)."""
    global _ai_gold_engine, _ai_gold_session_factory, _ai_gold_engine_url
    _ai_gold_engine = None
    _ai_gold_session_factory = None
    _ai_gold_engine_url = None


@asynccontextmanager
async def ai_gold_readonly_session(
    timeout_ms: int | None = None,
) -> AsyncGenerator[AsyncSession, None]:
    """Open an explicit read-only transaction against the Gold schema."""
    _, factory = _build_engine()
    effective_timeout = timeout_ms or settings.ai_gold_db_statement_timeout_ms
    if effective_timeout <= 0 or effective_timeout > 30000:
        raise AppException(
            "Invalid AI Gold query timeout.",
            code="AI_GOLD_INVALID_TIMEOUT",
            status_code=400,
        )

    async with factory() as session:
        try:
            # Ép giao dịch hiện tại ở chế độ chỉ-đọc và giới hạn thời gian chạy query
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await session.execute(
                text(f"SET LOCAL statement_timeout = '{int(effective_timeout)}ms'")
            )
            yield session
        except AppException:
            raise
        except SQLAlchemyError as exc:
            raise AppException(
                "AI Gold read-only database is unavailable or query timed out.",
                code="SOURCE_UNAVAILABLE",
                status_code=503,
            ) from exc
        finally:
            # Luôn rollback khi đóng session, không bao giờ commit
            await session.rollback()


async def get_ai_gold_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding a dedicated AI Gold read-only session."""
    async with ai_gold_readonly_session() as session:
        yield session
