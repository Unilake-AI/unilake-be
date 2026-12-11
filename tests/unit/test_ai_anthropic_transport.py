"""Claude provider: chuyển đổi messages sang Messages API và chính sách model trả phí."""

from __future__ import annotations

import json

import pytest

from app.core.config import settings
from app.modules.ai.providers.anthropic_transport import to_anthropic_request
from app.modules.ai.providers.llm_provider import (
    ModelSpec,
    ProviderRegistry,
    ProviderTier,
    assert_cloud_safe_payload,
)


def _claude_spec() -> ModelSpec:
    return ModelSpec(
        provider_id="anthropic",
        model_id="claude-opus-5-5",
        tier=ProviderTier.PREMIUM,
        base_url="https://api.anthropic.com",
        api_key="test-key",
        is_free_tier=False,
    )


def test_openai_style_conversation_maps_to_messages_api() -> None:
    tools = [
        {
            "type": "function",
            "function": {
                "name": "recommend_course_review",
                "description": "Gợi ý học phần cần rà soát",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    messages = [
        {"role": "system", "content": "Bạn là trợ lý."},
        {"role": "user", "content": "Học phần nào cần rà soát?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "t1",
                    "type": "function",
                    "function": {"name": "recommend_course_review", "arguments": '{"a": 1}'},
                },
                {
                    "id": "t2",
                    "type": "function",
                    "function": {"name": "recommend_course_review", "arguments": "{}"},
                },
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": json.dumps({"status": "AVAILABLE"})},
        {"role": "tool", "tool_call_id": "t2", "content": json.dumps({"status": "ERROR"})},
        {"role": "system", "content": "Hãy gọi công cụ."},
    ]
    system, converted, claude_tools = to_anthropic_request(messages, tools)

    assert system == "Bạn là trợ lý."
    assert [m["role"] for m in converted] == ["user", "assistant", "user", "system"]
    assert converted[1]["content"][0] == {
        "type": "tool_use",
        "id": "t1",
        "name": "recommend_course_review",
        "input": {"a": 1},
    }
    # Kết quả của các tool call song song nằm chung một lượt user.
    results = converted[2]["content"]
    assert [b["tool_use_id"] for b in results] == ["t1", "t2"]
    assert "is_error" not in results[0]
    assert results[1]["is_error"] is True
    assert claude_tools == [
        {
            "name": "recommend_course_review",
            "description": "Gợi ý học phần cần rà soát",
            "input_schema": {"type": "object", "properties": {}},
        }
    ]


def test_original_claude_blocks_are_replayed_unchanged() -> None:
    original = [
        {"type": "thinking", "thinking": "", "signature": "sig0123456789"},
        {"type": "tool_use", "id": "t1", "name": "x", "input": {}},
    ]
    messages = [
        {"role": "user", "content": "hỏi"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "t1", "function": {"name": "x", "arguments": "{}"}}],
            "_provider_content": original,
        },
    ]
    _, converted, _ = to_anthropic_request(messages, None)
    assert converted[1]["content"] == original


def test_privacy_guard_ignores_opaque_thinking_signature_but_checks_text() -> None:
    thinking = {"type": "thinking", "thinking": "", "signature": "+0912345678 opaque"}
    assert_cloud_safe_payload(
        [{"role": "assistant", "content": "", "_provider_content": [thinking]}]
    )
    with pytest.raises(Exception, match="nhạy cảm"):
        assert_cloud_safe_payload(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "_provider_content": [{"type": "text", "text": "gọi 0912345678"}],
                }
            ]
        )


def test_paid_claude_model_requires_explicit_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_free_only_enforced", True)
    with pytest.raises(ValueError, match="PAID_MODEL_FORBIDDEN"):
        ProviderRegistry([_claude_spec()])

    monkeypatch.setattr(settings, "llm_free_only_enforced", False)
    registry = ProviderRegistry([_claude_spec()])
    assert [m.model_id for m in registry.get_candidates()] == ["claude-opus-5-5"]


def test_unapproved_paid_model_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_free_only_enforced", False)
    spec = ModelSpec(
        provider_id="anthropic",
        model_id="claude-unknown",
        tier=ProviderTier.PREMIUM,
        base_url="https://api.anthropic.com",
        api_key="k",
        is_free_tier=False,
    )
    with pytest.raises(ValueError, match="PAID_MODEL_FORBIDDEN"):
        ProviderRegistry([spec])
