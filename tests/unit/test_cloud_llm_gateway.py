"""Hardened unit tests for Cloud-Only Free-Tier Multi-LLM Gateway (zero quota burn)."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

import pytest

from app.core.exceptions import AppException
from app.modules.ai.providers.llm_provider import (
    CloudLLMGateway,
    LLMResponse,
    LLMToolCall,
    LLMTransportError,
    ModelSpec,
    OutboundDataClassification,
    ProviderHealthMonitor,
    ProviderRegistry,
    ProviderTier,
    QuotaManager,
    UsageTracker,
    assert_cloud_safe_payload,
    parse_openai_compatible_response,
    validate_free_cloud_model,
)


def _three_tier_registry() -> ProviderRegistry:
    return ProviderRegistry(
        [
            ModelSpec(
                provider_id="groq",
                model_id="qwen/qwen3.8-27b",
                tier=ProviderTier.PRIMARY,
                base_url="https://api.groq.com/openai/v1",
                api_key="test-groq",
            ),
            ModelSpec(
                provider_id="gemini",
                model_id="gemini-2.5-flash",
                tier=ProviderTier.SECONDARY,
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                api_key="test-gemini",
            ),
            ModelSpec(
                provider_id="openrouter",
                model_id="meta-llama/llama-3.3-70b-instruct:free",
                tier=ProviderTier.FALLBACK,
                base_url="https://openrouter.ai/api/v1",
                api_key="test-or",
            ),
        ]
    )


def test_free_only_https_and_no_local_ollama_enforcement() -> None:
    with pytest.raises(ValueError, match="LOCAL_INFERENCE_FORBIDDEN"):
        validate_free_cloud_model(
            ModelSpec(
                provider_id="ollama",
                model_id="qwen2.5:7b",
                tier=ProviderTier.PRIMARY,
                base_url="http://localhost:11434/v1",
                api_key="none",
            )
        )

    # Chặn non-HTTPS endpoint
    with pytest.raises(ValueError, match="UNAPPROVED_HTTPS_ENDPOINT"):
        validate_free_cloud_model(
            ModelSpec(
                provider_id="groq",
                model_id="qwen/qwen3.8-27b",
                tier=ProviderTier.PRIMARY,
                base_url="http://api.groq.com/openai/v1",
                api_key="k",
            )
        )

    with pytest.raises(ValueError, match="PAID_MODEL_FORBIDDEN"):
        validate_free_cloud_model(
            ModelSpec(
                provider_id="groq",
                model_id="qwen/qwen3.8-27b",
                tier=ProviderTier.PRIMARY,
                base_url="https://api.groq.com/openai/v1",
                api_key="k",
                is_free_tier=False,
            )
        )

    with pytest.raises(ValueError, match="PAID_OPENROUTER_MODEL_FORBIDDEN"):
        validate_free_cloud_model(
            ModelSpec(
                provider_id="openrouter",
                model_id="openai/gpt-4o",
                tier=ProviderTier.FALLBACK,
                base_url="https://openrouter.ai/api/v1",
                api_key="k",
            )
        )


def test_unsupported_function_calling_model_filtered_out() -> None:
    reg = ProviderRegistry(
        [
            ModelSpec(
                provider_id="gemini",
                model_id="gemini-2.0-flash-lite",  # Verified profile has supports_function_calling=False
                tier=ProviderTier.SECONDARY,
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                api_key="k",
                supports_function_calling=True,  # Even if caller claims True, registry enforces verified profile!
            )
        ]
    )
    assert reg.get_candidates(require_function_calling=True) == []
    assert len(reg.get_candidates(require_function_calling=False)) == 1


def test_quota_daily_reset_and_isolation() -> None:
    qm = QuotaManager(rpm_limit=1, tpm_limit=100, rpd_limit=2, daily_token_budget=150)
    day1 = date(2026, 12, 10)
    day2 = day1 + timedelta(days=1)

    qm.record_request("groq", "qwen/qwen3.8-27b", tokens=150, now=10.0, today=day1)
    assert qm.is_available("groq", "qwen/qwen3.8-27b", now=11.0, today=day1) is False
    # Sang ngày UTC mới -> global daily budget tự động reset
    assert qm.is_available("groq", "qwen/qwen3.8-27b", now=80.0, today=day2) is True
    # Isolation giữa provider groq và gemini
    qm.record_request("groq", "qwen/qwen3.8-27b", tokens=10, now=81.0, today=day2)
    assert qm.is_available("groq", "qwen/qwen3.8-27b", now=82.0, today=day2) is False
    assert qm.is_available("gemini", "gemini-2.5-flash", now=82.0, today=day2) is True


def test_outbound_privacy_classification_and_field_blocklist() -> None:
    with pytest.raises(AppException) as exc_cls:
        assert_cloud_safe_payload(
            [{"role": "user", "content": "ok"}],
            classification=OutboundDataClassification.RESTRICTED_INTERNAL,
        )
    assert exc_cls.value.code == "CLOUD_PRIVACY_VIOLATION"

    # Chặn raw student/employee field (full_name / national_id) trong tool result JSON
    with pytest.raises(AppException) as exc_field:
        assert_cloud_safe_payload(
            [{"role": "tool", "content": '{"full_name": "Nguyen Van A", "count": 10}'}]
        )
    assert exc_field.value.code == "CLOUD_PRIVACY_VIOLATION"

    # Chặn regex email/DB URL
    with pytest.raises(AppException) as exc_regex:
        assert_cloud_safe_payload([{"role": "user", "content": "sv@uni.edu.vn"}])
    assert exc_regex.value.code == "CLOUD_PRIVACY_VIOLATION"


def test_parse_invalid_json_and_missing_tool_call_id() -> None:
    spec = _three_tier_registry().get_candidates()[0]
    with pytest.raises(LLMTransportError, match="Missing tool call ID"):
        parse_openai_compatible_response(
            spec,
            {"choices": [{"message": {"tool_calls": [{"function": {"name": "t", "arguments": "{}"}}]}}]},
        )
    with pytest.raises(LLMTransportError, match="Malformed tool arguments JSON"):
        parse_openai_compatible_response(
            spec,
            {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"id": "call_1", "function": {"name": "t", "arguments": "{bad"}}
                            ]
                        }
                    }
                ]
            },
        )


@pytest.mark.asyncio
async def test_priority_fallback_concurrency_and_non_fallback_401() -> None:
    class _FallbackTransport:
        def __init__(self) -> None:
            self.called: list[str] = []

        async def complete(
            self,
            spec: ModelSpec,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None,
            timeout_seconds: int,
        ) -> LLMResponse:
            self.called.append(spec.provider_id)
            if spec.provider_id == "groq":
                raise LLMTransportError("Rate limit", status_code=429, retry_after_seconds=45.0)
            if spec.provider_id == "gemini":
                raise LLMTransportError("Timeout", is_timeout=True)
            return LLMResponse(
                status="OK",
                content="OpenRouter Free response",
                provider_id=spec.provider_id,
                model_id=spec.model_id,
                prompt_tokens=50,
                completion_tokens=20,
            )

    transport = _FallbackTransport()
    quota = QuotaManager(rpm_limit=10, daily_token_budget=10_000, max_concurrent_requests=2)
    health = ProviderHealthMonitor()
    usage = UsageTracker()
    gateway = CloudLLMGateway(
        registry=_three_tier_registry(),
        transport=transport,
        quota_manager=quota,
        health_monitor=health,
        usage_tracker=usage,
    )

    resp = await gateway.generate(messages=[{"role": "user", "content": "Tóm tắt tỷ lệ đạt HK1"}])
    assert transport.called == ["groq", "gemini", "openrouter"]
    assert resp.provider_id == "openrouter"
    assert resp.fallback_used is True
    assert quota.is_available("groq", "qwen/qwen3.8-27b") is False

    # HTTP 401 (auth denied) KHÔNG được fallback sang provider khác
    class _AuthDeniedTransport:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(self, *args: Any, **kwargs: Any) -> LLMResponse:
            self.calls += 1
            raise LLMTransportError("Unauthorized", status_code=401, non_fallback=True)

    t401 = _AuthDeniedTransport()
    gw401 = CloudLLMGateway(registry=_three_tier_registry(), transport=t401)
    with pytest.raises(AppException) as exc401:
        await gw401.generate(messages=[{"role": "user", "content": "Hello"}])
    assert exc401.value.code == "PROVIDER_HTTP_401"
    assert t401.calls == 1  # Không fallback!


@pytest.mark.asyncio
async def test_unauthorized_tool_call_and_allowed_tools_required() -> None:
    class _BadToolTransport:
        async def complete(
            self,
            spec: ModelSpec,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None,
            timeout_seconds: int,
        ) -> LLMResponse:
            return LLMResponse(
                status="OK",
                content="",
                tool_calls=(LLMToolCall(call_id="call_1", tool_name="drop_db", arguments={}),),
                provider_id=spec.provider_id,
                model_id=spec.model_id,
            )

    gateway = CloudLLMGateway(registry=_three_tier_registry(), transport=_BadToolTransport())

    # Không cho phép truyền tools mà bỏ qua allowed_tool_names
    with pytest.raises(AppException) as exc_req:
        await gateway.generate(
            messages=[{"role": "user", "content": "Xem"}],
            tools=[{"type": "function", "function": {"name": "get_course_performance"}}],
            allowed_tool_names=None,
        )
    assert exc_req.value.code == "ALLOWED_TOOLS_REQUIRED"

    with pytest.raises(AppException) as exc:
        await gateway.generate(
            messages=[{"role": "user", "content": "Xem"}],
            allowed_tool_names=frozenset({"get_course_performance"}),
        )
    assert exc.value.code == "INVALID_LLM_TOOL_CALL"
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_concurrent_requests_bounded() -> None:
    active = 0
    max_seen = 0

    class _SlowTransport:
        async def complete(self, spec: ModelSpec, *args: Any, **kwargs: Any) -> LLMResponse:
            nonlocal active, max_seen
            active += 1
            max_seen = max(max_seen, active)
            await asyncio.sleep(0.02)
            active -= 1
            return LLMResponse(status="OK", content="ok", provider_id=spec.provider_id, model_id=spec.model_id)

    qm = QuotaManager(rpm_limit=50, daily_token_budget=50_000, max_concurrent_requests=2)
    gw = CloudLLMGateway(registry=_three_tier_registry(), transport=_SlowTransport(), quota_manager=qm)
    await asyncio.gather(*[gw.generate(messages=[{"role": "user", "content": f"q{i}"}]) for i in range(5)])
    assert max_seen <= 2
