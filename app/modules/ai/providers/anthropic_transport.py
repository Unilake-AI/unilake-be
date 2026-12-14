"""Transport gọi Claude qua SDK `anthropic` chính thức (Messages API).

Gateway và orchestrator làm việc với messages dạng OpenAI (system / user / assistant + tool_calls /
tool). Module này chuyển đổi sang định dạng Messages API của Claude và ngược lại.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import anthropic

from app.core.config import settings
from app.modules.ai.providers.transport_types import (
    LLMResponse,
    LLMToolCall,
    LLMTransportError,
    ModelSpec,
)

logger = logging.getLogger(__name__)

# Khoá nội bộ trên message assistant chứa content blocks gốc của Claude (thinking, tool_use...).
PROVIDER_CONTENT_KEY = "_provider_content"

# Khi Claude từ chối vì phân loại an toàn, API tự chạy lại trên model dự phòng Anthropic đề xuất.
_SERVER_FALLBACK_BETA = "server-side-fallback-2026-07-01"

_clients: dict[str, anthropic.AsyncAnthropic] = {}


def _client(api_key: str) -> anthropic.AsyncAnthropic:
    # Dùng lại client (và connection pool) giữa các request; gateway tự chuyển model khi lỗi
    # nên SDK chỉ cần thử lại 1 lần.
    client = _clients.get(api_key)
    if client is None:
        client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=1)
        _clients[api_key] = client
    return client


def _tool_result_block(message: dict[str, Any]) -> dict[str, Any]:
    content = str(message.get("content") or "")
    block: dict[str, Any] = {
        "type": "tool_result",
        "tool_use_id": message["tool_call_id"],
        "content": content,
    }
    try:
        if json.loads(content).get("status") == "ERROR":
            block["is_error"] = True
    except (ValueError, AttributeError):
        pass
    return block


def _assistant_blocks(message: dict[str, Any]) -> list[dict[str, Any]] | str:
    original = message.get(PROVIDER_CONTENT_KEY)
    if original:
        # Gửi lại nguyên vẹn (kể cả thinking block) để Claude tiếp tục đúng mạch suy luận.
        return list(original)
    blocks: list[dict[str, Any]] = []
    text = str(message.get("content") or "")
    if text.strip():
        blocks.append({"type": "text", "text": text})
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        except json.JSONDecodeError:
            args = {}
        blocks.append({"type": "tool_use", "id": call["id"], "name": fn.get("name"), "input": args})
    return blocks or text


def to_anthropic_request(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """messages/tools dạng OpenAI -> (system, messages, tools) dạng Claude Messages API."""
    system_parts: list[str] = []
    converted: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            if not converted:
                system_parts.append(str(message.get("content") or ""))
            else:
                # System message giữa hội thoại: kênh chỉ dẫn của hệ thống (vd nhắc gọi công cụ).
                converted.append({"role": "system", "content": str(message.get("content") or "")})
        elif role == "tool":
            block = _tool_result_block(message)
            last = converted[-1] if converted else None
            if (
                last
                and last["role"] == "user"
                and isinstance(last["content"], list)
                and all(b.get("type") == "tool_result" for b in last["content"])
            ):
                # Gộp kết quả của nhiều tool call song song vào cùng một lượt user.
                last["content"].append(block)
            else:
                converted.append({"role": "user", "content": [block]})
        elif role == "assistant":
            converted.append({"role": "assistant", "content": _assistant_blocks(message)})
        else:
            converted.append({"role": "user", "content": str(message.get("content") or "")})

    claude_tools = [
        {
            "name": t["function"]["name"],
            "description": t["function"].get("description", ""),
            "input_schema": t["function"].get("parameters") or {"type": "object"},
        }
        for t in tools or []
        if t.get("type") == "function"
    ]
    return "\n\n".join(p for p in system_parts if p), converted, claude_tools


class AnthropicTransport:
    """Gọi Claude (Messages API, adaptive thinking mặc định) và trả về LLMResponse chung."""

    async def complete(
        self,
        spec: ModelSpec,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        timeout_seconds: int,
    ) -> LLMResponse:
        system, claude_messages, claude_tools = to_anthropic_request(messages, tools)
        params: dict[str, Any] = {
            "model": spec.model_id,
            "max_tokens": settings.anthropic_max_tokens,
            "messages": claude_messages,
            "output_config": {"effort": settings.anthropic_effort},
            # Cache phần đầu cố định (tools + system) giữa các vòng gọi công cụ.
            "cache_control": {"type": "ephemeral"},
            "betas": [_SERVER_FALLBACK_BETA],
            "fallbacks": "default",
        }
        if system:
            params["system"] = system
        if claude_tools:
            params["tools"] = claude_tools

        client = _client(spec.api_key).with_options(timeout=float(timeout_seconds))
        try:
            response = await client.beta.messages.create(**params)
        except anthropic.RateLimitError as exc:
            retry_hdr = exc.response.headers.get("retry-after")
            retry_after = float(retry_hdr) if retry_hdr and retry_hdr.isdigit() else 30.0
            raise LLMTransportError(
                "Claude rate limited", status_code=429, retry_after_seconds=retry_after
            ) from exc
        except anthropic.APITimeoutError as exc:
            raise LLMTransportError("Claude request timed out", is_timeout=True) from exc
        except anthropic.APIConnectionError as exc:
            raise LLMTransportError(f"Claude network error: {type(exc).__name__}") from exc
        except anthropic.APIStatusError as exc:
            # Claude là một trong nhiều nhà cung cấp: lỗi key/tham số được ghi log rõ ràng,
            # còn cuộc trò chuyện chuyển sang model dự phòng thay vì hỏng hẳn.
            logger.error(
                "Claude từ chối request (%s, request_id=%s): %s",
                exc.status_code,
                exc.request_id,
                type(exc).__name__,
            )
            raise LLMTransportError(
                f"Claude HTTP error {exc.status_code}", status_code=exc.status_code
            ) from exc

        if response.stop_reason == "refusal":
            category = response.stop_details.category if response.stop_details else None
            logger.warning("Claude từ chối trả lời (category=%s)", category)
            raise LLMTransportError("Claude refused the request", status_code=200)

        texts: list[str] = []
        calls: list[LLMToolCall] = []
        for block in response.content:
            if block.type == "text":
                texts.append(block.text)
            elif block.type == "tool_use":
                args = block.input if isinstance(block.input, dict) else {}
                calls.append(
                    LLMToolCall(call_id=block.id, tool_name=block.name, arguments=dict(args))
                )

        if response.stop_reason == "max_tokens" and not texts and not calls:
            raise LLMTransportError("Claude hit max_tokens without output")

        usage = response.usage
        prompt_tokens = (
            (usage.input_tokens or 0)
            + (usage.cache_read_input_tokens or 0)
            + (usage.cache_creation_input_tokens or 0)
        )
        return LLMResponse(
            status="OK",
            content="".join(texts),
            tool_calls=tuple(calls),
            provider_id=spec.provider_id,
            model_id=response.model or spec.model_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=usage.output_tokens or 0,
            provider_content=tuple(block.to_dict() for block in response.content)
            if calls
            else None,
        )
