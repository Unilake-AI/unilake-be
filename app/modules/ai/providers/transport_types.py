"""Kiểu dữ liệu dùng chung giữa gateway và các transport gọi nhà cung cấp LLM.

Tách khỏi llm_provider để transport (vd Anthropic) không phải import ngược gateway;
llm_provider vẫn import lại các tên này nên chỗ dùng cũ không đổi.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class ProviderTier(StrEnum):
    PREMIUM = "premium"  # Claude (trả phí, chỉ khi LLM_FREE_ONLY_ENFORCED=false)
    PRIMARY = "primary"  # Groq Free Tier
    SECONDARY = "secondary"  # Gemini Free Tier
    FALLBACK = "fallback"  # OpenRouter Free
    MOCK = "mock"  # Testing only


@dataclass(frozen=True)
class ModelSpec:
    provider_id: str  # groq | gemini | openrouter | mock
    model_id: str
    tier: ProviderTier
    base_url: str
    api_key: str = field(repr=False)
    is_free_tier: bool = True
    supports_function_calling: bool = True


@dataclass(frozen=True)
class LLMToolCall:
    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    # Dữ liệu riêng của nhà cung cấp phải gửi lại nguyên vẹn ở lượt sau
    # (vd Gemini `extra_content.google.thought_signature`).
    provider_extra: dict[str, Any] | None = None


@dataclass(frozen=True)
class LLMResponse:
    status: str  # OK | DETERMINISTIC_FALLBACK | PROVIDER_UNAVAILABLE
    content: str
    tool_calls: tuple[LLMToolCall, ...] = ()
    provider_id: str = "mock"
    model_id: str = "mock-free"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    fallback_used: bool = False
    # Nội dung gốc của lượt assistant (vd khối thinking của Claude) cần gửi lại nguyên vẹn
    # khi tiếp tục vòng gọi công cụ với cùng nhà cung cấp.
    provider_content: tuple[dict[str, Any], ...] | None = None


class LLMTransportError(Exception):
    """Lỗi gọi Cloud API phân biệt rõ lỗi được fallback vs lỗi không fallback (400/401/403)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        is_timeout: bool = False,
        non_fallback: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.is_timeout = is_timeout
        self.non_fallback = non_fallback


class LLMTransport(Protocol):
    async def complete(
        self,
        spec: ModelSpec,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        timeout_seconds: int,
    ) -> LLMResponse: ...
