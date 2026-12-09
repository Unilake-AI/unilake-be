"""Các token dependency được bộ điều hợp giao tiếp NLQ cung cấp."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Protocol

from fastapi import Depends

from app.core.exceptions import AppException
from app.modules.nlq.service import NLQService


def get_nlq_service() -> NLQService:
    """Yêu cầu điểm lắp ghép ứng dụng cung cấp dịch vụ ứng dụng NLQ."""
    raise RuntimeError("NLQ service provider is not configured")


NLQServiceDependency = Annotated[NLQService, Depends(get_nlq_service)]


def get_local_chat() -> Callable[..., str] | None:
    """The application supplies the local inference transport."""
    return None


LocalChat = Annotated[Callable[..., str] | None, Depends(get_local_chat)]


class BusinessExecutor(Protocol):
    async def __call__(
        self,
        sql: str,
        domains: tuple[str, ...],
        dataset_ids: list[int],
        views: tuple[str, ...],
        /,
        *,
        parameters: tuple[Any, ...] = (),
    ) -> list[dict[str, Any]]: ...


def get_business_executor() -> BusinessExecutor:
    raise AppException(
        "Kết nối PostgreSQL dành cho AI chưa được cấu hình",
        code="NLQ_UNAVAILABLE",
        status_code=503,
    )


PostgresReader = Annotated[BusinessExecutor, Depends(get_business_executor)]
