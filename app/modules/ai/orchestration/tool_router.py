"""Điều hướng & thực thi tool an toàn trong vòng lặp Orchestration (Tool Router)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.ai.access import AIAuthContext
from app.modules.ai.providers.llm_provider import LLMToolCall
from app.modules.ai.schemas import AnalyticsQueryRequest, AnalyticsQueryResponse
from app.modules.ai.service import execute_analytics_tool

MAX_TOOL_CALLS_PER_ROUND = 4


async def execute_routed_tool_calls(
    *,
    session: AsyncSession | None,
    auth: AIAuthContext,
    tool_calls: tuple[LLMToolCall, ...],
    request_id: str,
) -> list[tuple[LLMToolCall, AnalyticsQueryResponse | AppException]]:
    """Thực thi tối đa MAX_TOOL_CALLS_PER_ROUND tool calls qua Authorization Gate + ToolRegistry.

    Lỗi của từng tool call (sai tham số, không có quyền, nguồn tạm lỗi) được trả về cùng tool call
    để LLM tự sửa tham số hoặc giải thích cho người dùng, thay vì làm hỏng cả câu trả lời.
    """
    if len(tool_calls) > MAX_TOOL_CALLS_PER_ROUND:
        raise AppException(
            f"Vượt quá giới hạn số công cụ được gọi trong một vòng ({MAX_TOOL_CALLS_PER_ROUND}).",
            code="TOO_MANY_TOOL_CALLS",
            status_code=400,
        )

    executed: list[tuple[LLMToolCall, AnalyticsQueryResponse | AppException]] = []
    for tc in tool_calls:
        # Mọi tool call đều đi qua execute_analytics_tool -> recheck authorization + Pydantic validation
        try:
            resp: AnalyticsQueryResponse | AppException = await execute_analytics_tool(
                session,
                auth,
                AnalyticsQueryRequest(tool_name=tc.tool_name, arguments=tc.arguments),
                request_id=request_id,
            )
        except AppException as exc:
            resp = exc
        executed.append((tc, resp))
    return executed
