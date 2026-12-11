"""Hardened Cloud-Only Free-Tier Multi-LLM Gateway cho UniLake AI (Phase 6).

Tính năng bảo mật & vận hành:
- Cloud-only, Free-tier-only (chặn Ollama/local, chặn non-HTTPS, chặn host ngoài allowlist, chặn paid models).
- QuotaManager tách biệt Global Daily Budget, Provider RPM/TPM/RPD, Model RPM/RPD,
  tự động reset theo ngày UTC, tôn trọng Retry-After, giới hạn concurrent requests.
- Outbound Privacy Protection: kết hợp Classification + Field Allowlist/Blocklist + Regex
  trên toàn bộ messages, tool schemas và tool results.
- Error Handling phân biệt rõ lỗi không fallback (400/401/403/privacy/unauthorized tool)
  với lỗi được fallback (429/5xx/404/timeout/network/invalid JSON).
- Multi-turn Tool Calling: giữ `call_id`, bắt buộc `allowed_tool_names` khi có tool calls.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.core.exceptions import AppException


class ProviderTier(StrEnum):
    PREMIUM = "premium"  # Claude (trả phí, chỉ khi LLM_FREE_ONLY_ENFORCED=false)
    PRIMARY = "primary"  # Groq Free Tier
    SECONDARY = "secondary"  # Gemini Free Tier
    FALLBACK = "fallback"  # OpenRouter Free
    MOCK = "mock"  # Testing only


class OutboundDataClassification(StrEnum):
    PUBLIC_SYNTHETIC = "PUBLIC_SYNTHETIC"
    APPROVED_AGGREGATE = "APPROVED_AGGREGATE"
    RESTRICTED_INTERNAL = "RESTRICTED_INTERNAL"  # Cấm gửi lên Cloud


@dataclass(frozen=True)
class ModelCapabilityProfile:
    verified_free_policy: bool
    supports_function_calling: bool


# Allowlist HTTPS hosts được phê duyệt (chỉ chấp nhận HTTPS)
APPROVED_HTTPS_HOSTS: dict[str, str] = {
    "groq": "api.groq.com",
    "gemini": "generativelanguage.googleapis.com",
    "openrouter": "openrouter.ai",
    "anthropic": "api.anthropic.com",
}

# Model trả phí đã phê duyệt; chỉ được đăng ký khi tắt LLM_FREE_ONLY_ENFORCED.
APPROVED_PAID_MODEL_PROFILES: dict[tuple[str, str], ModelCapabilityProfile] = {
    ("anthropic", "claude-opus-5-5"): ModelCapabilityProfile(False, True),
    ("anthropic", "claude-sonnet-5-5"): ModelCapabilityProfile(False, True),
    ("anthropic", "claude-haiku-5-5"): ModelCapabilityProfile(False, True),
}

# Danh mục model miễn phí đã xác minh capability (không mặc định mọi model đều có FC hay đều free)
VERIFIED_FREE_MODEL_PROFILES: dict[tuple[str, str], ModelCapabilityProfile] = {
    ("groq", "qwen/qwen3.8-27b"): ModelCapabilityProfile(True, True),
    ("groq", "qwen/qwen3-32b"): ModelCapabilityProfile(True, True),
    ("groq", "openai/gpt-oss-20b"): ModelCapabilityProfile(True, True),
    ("groq", "openai/gpt-oss-120b"): ModelCapabilityProfile(True, True),
    ("gemini", "gemini-2.5-flash"): ModelCapabilityProfile(True, True),
    ("gemini", "gemini-2.5-flash-lite"): ModelCapabilityProfile(True, True),
    ("gemini", "gemini-2.0-flash"): ModelCapabilityProfile(True, True),
    ("gemini", "gemini-2.0-flash-lite"): ModelCapabilityProfile(True, False),
    ("openrouter", "meta-llama/llama-3.3-70b-instruct:free"): ModelCapabilityProfile(True, True),
    ("openrouter", "qwen/qwen3-32b:free"): ModelCapabilityProfile(True, True),
}

_FORBIDDEN_LOCAL_HINTS = ("ollama", "localhost", "127.0.0.1", "0.0.0.0", "vllm", "llama.cpp")
_FORBIDDEN_OUTBOUND_FIELDS = frozenset(
    {
        "full_name",
        "national_id",
        "citizen_id",
        "cccd",
        "date_of_birth",
        "email",
        "phone",
        "phone_number",
        "address",
        "password",
        "secret",
        "api_key",
        "token",
        "access_token",
        "refresh_token",
        "connection_string",
        "database_url",
        "raw_payload",
    }
)
_CLOUD_PRIVACY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"postgresql(?:\+\w+)?://[^\s\"']+", re.IGNORECASE),
    re.compile(r"(?i)(password|secret|api[_-]?key|bearer\s+[a-z0-9._-]+)\s*[:=]?\s*[^\s,;]+"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    re.compile(r"\b(?:\+84|0)\d{9,10}\b"),
)


def _walk_forbidden_keys(obj: Any) -> str | None:
    """Duyệt đệ quy dict/list để chặn các trường PII/secret bị cấm trước khi gửi ra Cloud."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).strip().lower() in _FORBIDDEN_OUTBOUND_FIELDS:
                return str(k)
            found = _walk_forbidden_keys(v)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _walk_forbidden_keys(item)
            if found:
                return found
    elif isinstance(obj, str) and obj.strip().startswith(("{", "[")):
        try:
            parsed = json.loads(obj)
            return _walk_forbidden_keys(parsed)
        except json.JSONDecodeError:
            return None
    return None


_OPAQUE_PROVIDER_BLOCK_TYPES = frozenset({"thinking", "redacted_thinking"})


def _without_opaque_provider_blocks(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bỏ khối thinking do chính nhà cung cấp sinh ra (chữ ký mã hoá) khỏi phần kiểm tra quyền riêng tư.

    Chữ ký base64 có thể khớp nhầm regex số điện thoại; nội dung còn lại vẫn được kiểm tra đầy đủ.
    """
    cleaned: list[dict[str, Any]] = []
    for message in messages:
        blocks = message.get("_provider_content")
        if blocks:
            message = {
                **message,
                "_provider_content": [
                    b
                    for b in blocks
                    if not (isinstance(b, dict) and b.get("type") in _OPAQUE_PROVIDER_BLOCK_TYPES)
                ],
            }
        cleaned.append(message)
    return cleaned


def assert_cloud_safe_payload(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    classification: OutboundDataClassification = OutboundDataClassification.APPROVED_AGGREGATE,
) -> None:
    """Bảo vệ quyền riêng tư đầu ra: kiểm tra classification, field blocklist và regex trên toàn bộ payload."""
    if classification == OutboundDataClassification.RESTRICTED_INTERNAL:
        raise AppException(
            "Dữ liệu phân loại nội bộ hạn chế không được phép gửi tới Cloud LLM.",
            code="CLOUD_PRIVACY_VIOLATION",
            status_code=400,
        )

    full_payload = {"messages": _without_opaque_provider_blocks(messages), "tools": tools or []}
    forbidden_field = _walk_forbidden_keys(full_payload)
    if forbidden_field is not None:
        raise AppException(
            f"Trường dữ liệu nhạy cảm '{forbidden_field}' không được phép gửi tới Cloud LLM.",
            code="CLOUD_PRIVACY_VIOLATION",
            status_code=400,
        )

    serialized = json.dumps(full_payload, ensure_ascii=False)
    for pattern in _CLOUD_PRIVACY_PATTERNS:
        if pattern.search(serialized):
            raise AppException(
                "Nội dung chứa dữ liệu nhạy cảm không được phép gửi tới Cloud LLM.",
                code="CLOUD_PRIVACY_VIOLATION",
                status_code=400,
            )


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


def validate_free_cloud_model(spec: ModelSpec) -> ModelCapabilityProfile:
    """Fail closed: chỉ chấp nhận HTTPS endpoint được phê duyệt và model có chính sách Free Tier xác minh."""
    lower_provider = spec.provider_id.lower()
    lower_url = spec.base_url.lower()
    if any(h in lower_provider or h in lower_url for h in _FORBIDDEN_LOCAL_HINTS):
        raise ValueError(f"LOCAL_INFERENCE_FORBIDDEN: {spec.provider_id} ({spec.base_url})")

    parsed = urlparse(spec.base_url)
    expected_host = APPROVED_HTTPS_HOSTS.get(lower_provider)
    if parsed.scheme != "https" or expected_host is None or parsed.hostname != expected_host:
        raise ValueError(f"UNAPPROVED_HTTPS_ENDPOINT: {spec.base_url}")

    if not spec.is_free_tier:
        paid_profile = APPROVED_PAID_MODEL_PROFILES.get((lower_provider, spec.model_id))
        if settings.llm_free_only_enforced or paid_profile is None:
            raise ValueError(f"PAID_MODEL_FORBIDDEN: {spec.provider_id}/{spec.model_id}")
        return paid_profile

    if lower_provider == "openrouter" and not spec.model_id.endswith(":free"):
        raise ValueError(f"PAID_OPENROUTER_MODEL_FORBIDDEN: {spec.model_id}")

    profile = VERIFIED_FREE_MODEL_PROFILES.get((lower_provider, spec.model_id))
    if profile is None or not profile.verified_free_policy:
        raise ValueError(f"UNVERIFIED_FREE_MODEL: {spec.provider_id}/{spec.model_id}")

    return profile


class ProviderRegistry:
    """Danh mục Cloud Free-Tier models có xác minh HTTPS, chính sách miễn phí và capability."""

    def __init__(self, models: list[ModelSpec] | None = None) -> None:
        self._models: list[ModelSpec] = []
        if models is not None:
            for m in models:
                self.register(m)

    def register(self, spec: ModelSpec) -> None:
        if spec.provider_id != "mock":
            profile = validate_free_cloud_model(spec)
            # Ép capability thực tế theo profile đã xác minh (không tự tin cấu hình nội bộ)
            spec = ModelSpec(
                provider_id=spec.provider_id,
                model_id=spec.model_id,
                tier=spec.tier,
                base_url=spec.base_url,
                api_key=spec.api_key,
                is_free_tier=profile.verified_free_policy,
                supports_function_calling=profile.supports_function_calling
                and spec.supports_function_calling,
            )
        self._models.append(spec)

    @classmethod
    def from_settings(cls) -> ProviderRegistry:
        registry = cls()
        if settings.llm_provider.lower() == "mock":
            registry.register(
                ModelSpec(
                    provider_id="mock",
                    model_id="mock-free-fc-v1",
                    tier=ProviderTier.MOCK,
                    base_url="mock://local-test",
                    api_key="mock",
                    is_free_tier=True,
                    supports_function_calling=True,
                )
            )
            return registry

        if settings.anthropic_api_key and not settings.llm_free_only_enforced:
            for model_id in [m.strip() for m in settings.anthropic_models.split(",") if m.strip()]:
                registry.register(
                    ModelSpec(
                        provider_id="anthropic",
                        model_id=model_id,
                        tier=ProviderTier.PREMIUM,
                        base_url="https://api.anthropic.com",
                        api_key=settings.anthropic_api_key,
                        is_free_tier=False,
                    )
                )
        if settings.groq_api_key:
            for model_id in [m.strip() for m in settings.groq_models.split(",") if m.strip()]:
                registry.register(
                    ModelSpec(
                        provider_id="groq",
                        model_id=model_id,
                        tier=ProviderTier.PRIMARY,
                        base_url=settings.groq_base_url,
                        api_key=settings.groq_api_key,
                    )
                )
        if settings.gemini_api_key:
            for model_id in [m.strip() for m in settings.gemini_models.split(",") if m.strip()]:
                registry.register(
                    ModelSpec(
                        provider_id="gemini",
                        model_id=model_id,
                        tier=ProviderTier.SECONDARY,
                        base_url=settings.gemini_base_url,
                        api_key=settings.gemini_api_key,
                    )
                )
        if settings.openrouter_api_key:
            for model_id in [m.strip() for m in settings.openrouter_models.split(",") if m.strip()]:
                registry.register(
                    ModelSpec(
                        provider_id="openrouter",
                        model_id=model_id,
                        tier=ProviderTier.FALLBACK,
                        base_url=settings.openrouter_base_url,
                        api_key=settings.openrouter_api_key,
                    )
                )
        return registry

    def get_candidates(self, *, require_function_calling: bool = True) -> list[ModelSpec]:
        tier_order = {
            ProviderTier.PREMIUM: -1,
            ProviderTier.PRIMARY: 0,
            ProviderTier.SECONDARY: 1,
            ProviderTier.FALLBACK: 2,
            ProviderTier.MOCK: 3,
        }
        eligible = [
            m
            for m in self._models
            if (m.is_free_tier or not settings.llm_free_only_enforced)
            and (not require_function_calling or m.supports_function_calling)
        ]
        return sorted(eligible, key=lambda m: tier_order[m.tier])


class QuotaManager:
    """Quản lý Global Daily Budget, Provider RPM/TPM/RPD, Model RPM/RPD, Retry-After và Concurrency."""

    def __init__(
        self,
        *,
        rpm_limit: int = 20,
        tpm_limit: int = 12_000,
        rpd_limit: int = 1_000,
        daily_token_budget: int = 200_000,
        max_concurrent_requests: int = 4,
    ) -> None:
        self.rpm_limit = rpm_limit
        self.tpm_limit = tpm_limit
        self.rpd_limit = rpd_limit
        self.daily_token_budget = daily_token_budget
        self.max_concurrent_requests = max_concurrent_requests

        self._budget_date: date = datetime.now(UTC).date()
        self._global_daily_tokens: int = 0
        self._provider_rpd: dict[str, int] = {}
        self._model_rpd: dict[str, int] = {}
        self._provider_rpm: dict[str, deque[float]] = {}
        self._model_rpm: dict[str, deque[float]] = {}
        self._provider_tpm: dict[str, deque[tuple[float, int]]] = {}
        self._cooldown_until: dict[str, float] = {}
        self._semaphore = asyncio.Semaphore(max_concurrent_requests)

    def _rollover_if_new_utc_day(self, *, today: date | None = None) -> None:
        """Tự động reset daily budget & RPD khi sang ngày UTC mới (không reset tùy ý)."""
        current_day = today or datetime.now(UTC).date()
        if current_day > self._budget_date:
            self._budget_date = current_day
            self._global_daily_tokens = 0
            self._provider_rpd.clear()
            self._model_rpd.clear()

    def is_available(
        self,
        provider_id: str,
        model_id: str = "",
        *,
        now: float | None = None,
        today: date | None = None,
    ) -> bool:
        self._rollover_if_new_utc_day(today=today)
        t = now if now is not None else time.monotonic()

        if self._global_daily_tokens >= self.daily_token_budget:
            return False
        if t < self._cooldown_until.get(provider_id, 0.0):
            return False
        if self._provider_rpd.get(provider_id, 0) >= self.rpd_limit:
            return False

        model_key = f"{provider_id}/{model_id}" if model_id else provider_id
        if self._model_rpd.get(model_key, 0) >= self.rpd_limit:
            return False

        p_rpm = self._provider_rpm.setdefault(provider_id, deque())
        while p_rpm and t - p_rpm[0] >= 60.0:
            p_rpm.popleft()
        if len(p_rpm) >= self.rpm_limit:
            return False

        m_rpm = self._model_rpm.setdefault(model_key, deque())
        while m_rpm and t - m_rpm[0] >= 60.0:
            m_rpm.popleft()
        if len(m_rpm) >= self.rpm_limit:
            return False

        p_tpm = self._provider_tpm.setdefault(provider_id, deque())
        while p_tpm and t - p_tpm[0][0] >= 60.0:
            p_tpm.popleft()
        if sum(tok for _, tok in p_tpm) >= self.tpm_limit:
            return False

        return True

    def record_request(
        self,
        provider_id: str,
        model_id: str = "",
        *,
        tokens: int = 0,
        now: float | None = None,
        today: date | None = None,
    ) -> None:
        self._rollover_if_new_utc_day(today=today)
        t = now if now is not None else time.monotonic()
        model_key = f"{provider_id}/{model_id}" if model_id else provider_id
        safe_tokens = max(0, tokens)

        self._provider_rpm.setdefault(provider_id, deque()).append(t)
        self._model_rpm.setdefault(model_key, deque()).append(t)
        self._provider_rpd[provider_id] = self._provider_rpd.get(provider_id, 0) + 1
        self._model_rpd[model_key] = self._model_rpd.get(model_key, 0) + 1
        if safe_tokens:
            self._provider_tpm.setdefault(provider_id, deque()).append((t, safe_tokens))
            self._global_daily_tokens += safe_tokens

    def apply_retry_after(
        self,
        provider_id: str,
        retry_after_seconds: float,
        *,
        now: float | None = None,
    ) -> None:
        t = now if now is not None else time.monotonic()
        self._cooldown_until[provider_id] = max(
            self._cooldown_until.get(provider_id, 0.0),
            t + max(1.0, retry_after_seconds),
        )

    @property
    def semaphore(self) -> asyncio.Semaphore:
        return self._semaphore


class ProviderHealthMonitor:
    """Theo dõi sức khỏe và số lần lỗi liên tiếp của từng Cloud provider."""

    def __init__(self, *, failure_threshold: int = 3, cooldown_seconds: float = 60.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._failures: dict[str, int] = {}
        self._unhealthy_until: dict[str, float] = {}
        self._last_latency_ms: dict[str, float] = {}

    def is_healthy(self, provider_id: str, *, now: float | None = None) -> bool:
        t = now if now is not None else time.monotonic()
        return t >= self._unhealthy_until.get(provider_id, 0.0)

    def record_success(self, provider_id: str, latency_ms: float) -> None:
        self._failures[provider_id] = 0
        self._unhealthy_until.pop(provider_id, None)
        self._last_latency_ms[provider_id] = round(latency_ms, 2)

    def record_failure(self, provider_id: str, *, now: float | None = None) -> None:
        t = now if now is not None else time.monotonic()
        count = self._failures.get(provider_id, 0) + 1
        self._failures[provider_id] = count
        if count >= self.failure_threshold:
            self._unhealthy_until[provider_id] = t + self.cooldown_seconds

    def snapshot(self) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        providers = set(self._failures) | set(self._last_latency_ms)
        return {
            p: {
                "healthy": self.is_healthy(p, now=now),
                "consecutive_failures": self._failures.get(p, 0),
                "last_latency_ms": self._last_latency_ms.get(p),
            }
            for p in sorted(providers)
        }


class UsageTracker:
    """Theo dõi lượt gọi, token tiêu thụ, fallback và lỗi theo từng provider/model."""

    def __init__(self) -> None:
        self.total_calls: int = 0
        self.total_fallbacks: int = 0
        self.total_errors: int = 0
        self.by_model: dict[str, dict[str, int]] = {}

    def record_success(
        self,
        spec: ModelSpec,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        fallback_used: bool,
    ) -> None:
        self.total_calls += 1
        if fallback_used:
            self.total_fallbacks += 1
        key = f"{spec.provider_id}/{spec.model_id}"
        stat = self.by_model.setdefault(
            key, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "errors": 0}
        )
        stat["calls"] += 1
        stat["prompt_tokens"] += prompt_tokens
        stat["completion_tokens"] += completion_tokens

    def record_error(self, spec: ModelSpec) -> None:
        self.total_errors += 1
        key = f"{spec.provider_id}/{spec.model_id}"
        stat = self.by_model.setdefault(
            key, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "errors": 0}
        )
        stat["errors"] += 1


class MockLLMProvider:
    """Mock LLM Provider hỗ trợ scripted multi-turn responses cho automated tests (0 mạng, 0 quota)."""

    def __init__(self, scripted_responses: list[LLMResponse | Exception] | None = None) -> None:
        self._scripted: deque[LLMResponse | Exception] = deque(scripted_responses or [])

    async def complete(
        self,
        spec: ModelSpec,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        timeout_seconds: int,
    ) -> LLMResponse:
        if self._scripted:
            nxt = self._scripted.popleft()
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return LLMResponse(
            status="OK",
            content="Mock LLM response (zero quota consumed).",
            tool_calls=(),
            provider_id="mock",
            model_id=spec.model_id,
            prompt_tokens=10,
            completion_tokens=10,
        )


def parse_openai_compatible_response(spec: ModelSpec, body: Any) -> LLMResponse:
    """Phân tích phản hồi JSON chuẩn OpenAI-compatible; kiểm tra chặt JSON, tool_call_id và arguments."""
    if (
        not isinstance(body, dict)
        or not isinstance(body.get("choices"), list)
        or not body["choices"]
    ):
        raise LLMTransportError("Invalid provider response structure")

    choice = body["choices"][0]
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(message, dict):
        raise LLMTransportError("Missing message object in provider response")

    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    parsed_calls: list[LLMToolCall] = []
    for tc in message.get("tool_calls") or []:
        if not isinstance(tc, dict):
            raise LLMTransportError("Malformed tool_call entry")
        call_id = tc.get("id")
        if not call_id or not isinstance(call_id, str):
            raise LLMTransportError("Missing tool call ID in provider response")
        fn = tc.get("function")
        if not isinstance(fn, dict) or not fn.get("name"):
            raise LLMTransportError("Malformed tool function metadata")
        raw_args = fn.get("arguments")
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError as exc:
                raise LLMTransportError("Malformed tool arguments JSON") from exc
        elif isinstance(raw_args, dict):
            args = dict(raw_args)
        else:
            raise LLMTransportError("Invalid tool arguments type")
        if not isinstance(args, dict):
            raise LLMTransportError("Tool arguments must be a JSON object")
        extra = tc.get("extra_content")
        parsed_calls.append(
            LLMToolCall(
                call_id=call_id,
                tool_name=str(fn["name"]),
                arguments=args,
                provider_extra={"extra_content": extra} if isinstance(extra, dict) else None,
            )
        )

    return LLMResponse(
        status="OK",
        content=str(message.get("content") or ""),
        tool_calls=tuple(parsed_calls),
        provider_id=spec.provider_id,
        model_id=spec.model_id,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
    )


_MODEL_GENERATION_ERROR_CODES = frozenset({"tool_use_failed", "json_validate_failed"})


def _is_model_generation_error(resp: httpx.Response) -> bool:
    """400 do model sinh đầu ra hỏng (có thể thử model khác), phân biệt với 400 do request sai."""
    try:
        body = resp.json()
    except ValueError:
        return False
    if isinstance(body, list):  # Gemini OpenAI-compat trả lỗi dạng [{"error": {...}}]
        body = body[0] if body else {}
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, dict) and error.get("code") in _MODEL_GENERATION_ERROR_CODES


class ProviderRoutingTransport:
    """Chọn transport theo nhà cung cấp: Claude dùng SDK Anthropic, còn lại dùng OpenAI-compatible."""

    def __init__(self) -> None:
        self._openai_compatible = OpenAICompatibleCloudTransport()
        self._anthropic: LLMTransport | None = None

    async def complete(
        self,
        spec: ModelSpec,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        timeout_seconds: int,
    ) -> LLMResponse:
        if spec.provider_id == "anthropic":
            if self._anthropic is None:
                from app.modules.ai.providers.anthropic_transport import AnthropicTransport

                self._anthropic = AnthropicTransport()
            return await self._anthropic.complete(spec, messages, tools, timeout_seconds)
        return await self._openai_compatible.complete(spec, messages, tools, timeout_seconds)


class OpenAICompatibleCloudTransport:
    """HTTP transport chuẩn OpenAI-compatible dùng cho Groq, Gemini Free Tier và OpenRouter Free."""

    async def complete(
        self,
        spec: ModelSpec,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        timeout_seconds: int,
    ) -> LLMResponse:
        url = f"{spec.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {spec.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": spec.model_id,
            "messages": [
                {k: v for k, v in m.items() if not str(k).startswith("_")} for m in messages
            ],
            "temperature": 0.0,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            async with httpx.AsyncClient(timeout=float(timeout_seconds)) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMTransportError("Cloud LLM request timed out", is_timeout=True) from exc
        except httpx.HTTPError as exc:
            raise LLMTransportError(f"Cloud LLM network error: {type(exc).__name__}") from exc

        if resp.status_code == 429:
            retry_hdr = resp.headers.get("Retry-After")
            retry_after = float(retry_hdr) if retry_hdr and retry_hdr.isdigit() else 30.0
            raise LLMTransportError(
                "Cloud LLM rate limited", status_code=429, retry_after_seconds=retry_after
            )
        if resp.status_code == 400 and _is_model_generation_error(resp):
            # Model tự sinh tool call/JSON hỏng (vd Groq `tool_use_failed`): lỗi của model,
            # không phải cấu hình -> chuyển sang model kế tiếp.
            raise LLMTransportError(
                "Cloud LLM failed to generate a valid response", status_code=400
            )
        if resp.status_code in (400, 401, 403):
            # Lỗi xác thực / yêu cầu sai -> không tự động fallback để tránh che giấu lỗi cấu hình/quyền
            raise LLMTransportError(
                f"Cloud LLM rejected request ({resp.status_code})",
                status_code=resp.status_code,
                non_fallback=True,
            )
        if resp.status_code >= 400:
            raise LLMTransportError(
                f"Cloud LLM HTTP error {resp.status_code}", status_code=resp.status_code
            )

        try:
            body = resp.json()
        except ValueError as exc:
            raise LLMTransportError("Invalid JSON from Cloud LLM provider") from exc

        return parse_openai_compatible_response(spec, body)


class CloudLLMGateway:
    """Capability-aware Model Router + Priority Fallback + Privacy & Tool-Call Guard."""

    def __init__(
        self,
        *,
        registry: ProviderRegistry | None = None,
        transport: LLMTransport | None = None,
        quota_manager: QuotaManager | None = None,
        health_monitor: ProviderHealthMonitor | None = None,
        usage_tracker: UsageTracker | None = None,
    ) -> None:
        self.registry = registry or ProviderRegistry.from_settings()
        self.transport = transport or (
            MockLLMProvider()
            if settings.llm_provider.lower() == "mock"
            else ProviderRoutingTransport()
        )
        self.quota_manager = quota_manager or QuotaManager(
            rpm_limit=settings.llm_rpm_limit,
            tpm_limit=settings.llm_tpm_limit,
            rpd_limit=settings.llm_rpd_limit,
            daily_token_budget=settings.llm_daily_token_budget,
            max_concurrent_requests=settings.llm_max_concurrent_requests,
        )
        self.health_monitor = health_monitor or ProviderHealthMonitor()
        self.usage_tracker = usage_tracker or UsageTracker()

    async def generate(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        allowed_tool_names: frozenset[str] | None = None,
        classification: OutboundDataClassification = OutboundDataClassification.APPROVED_AGGREGATE,
        deterministic_fallback_content: str | None = None,
    ) -> LLMResponse:
        """Gọi Cloud Free-Tier LLM theo thứ tự Primary -> Secondary -> Fallback."""
        # 1. Bảo vệ quyền riêng tư trên toàn bộ messages + tool schemas
        assert_cloud_safe_payload(messages, tools=tools, classification=classification)

        # 2. Bắt buộc truyền allowed_tool_names khi cung cấp tools (không cho phép bỏ qua)
        if tools and allowed_tool_names is None:
            raise AppException(
                "Phải cung cấp danh sách công cụ được phép trước khi gọi LLM Function Calling.",
                code="ALLOWED_TOOLS_REQUIRED",
                status_code=400,
            )

        candidates = self.registry.get_candidates(require_function_calling=bool(tools))

        async with self.quota_manager.semaphore:
            for idx, spec in enumerate(candidates):
                if not self.health_monitor.is_healthy(spec.provider_id):
                    continue
                if not self.quota_manager.is_available(spec.provider_id, spec.model_id):
                    continue

                started = time.perf_counter()
                try:
                    response = await self.transport.complete(
                        spec, messages, tools, settings.llm_timeout_seconds
                    )
                except LLMTransportError as exc:
                    self.usage_tracker.record_error(spec)
                    self.quota_manager.record_request(spec.provider_id, spec.model_id, tokens=0)
                    if exc.non_fallback:
                        raise AppException(
                            "Yêu cầu tới dịch vụ AI bị từ chối do lỗi xác thực hoặc tham số.",
                            code=f"PROVIDER_HTTP_{exc.status_code or 400}",
                            status_code=502,
                        ) from exc
                    if exc.status_code == 429 and exc.retry_after_seconds:
                        self.quota_manager.apply_retry_after(
                            spec.provider_id, exc.retry_after_seconds
                        )
                    else:
                        self.health_monitor.record_failure(spec.provider_id)
                    continue

                # 3. Kiểm tra chặt mọi tool call trả về từ LLM
                if response.tool_calls:
                    if allowed_tool_names is None:
                        raise AppException(
                            "Không cho phép thực thi công cụ AI khi chưa xác thực danh sách quyền.",
                            code="INVALID_LLM_TOOL_CALL",
                            status_code=403,
                        )
                    for tc in response.tool_calls:
                        if tc.tool_name not in allowed_tool_names:
                            self.usage_tracker.record_error(spec)
                            raise AppException(
                                "Công cụ AI yêu cầu không nằm trong phạm vi được phép.",
                                code="INVALID_LLM_TOOL_CALL",
                                status_code=403,
                            )

                latency_ms = (time.perf_counter() - started) * 1000
                self.health_monitor.record_success(spec.provider_id, latency_ms)
                self.quota_manager.record_request(
                    spec.provider_id,
                    spec.model_id,
                    tokens=response.prompt_tokens + response.completion_tokens,
                )
                fallback_used = idx > 0
                self.usage_tracker.record_success(
                    spec,
                    prompt_tokens=response.prompt_tokens,
                    completion_tokens=response.completion_tokens,
                    fallback_used=fallback_used,
                )
                return LLMResponse(
                    status="OK",
                    content=response.content,
                    tool_calls=response.tool_calls,
                    provider_id=spec.provider_id,
                    model_id=spec.model_id,
                    prompt_tokens=response.prompt_tokens,
                    completion_tokens=response.completion_tokens,
                    fallback_used=fallback_used,
                    provider_content=response.provider_content,
                )

        if deterministic_fallback_content is not None:
            return LLMResponse(
                status="DETERMINISTIC_FALLBACK",
                content=deterministic_fallback_content,
                provider_id="none",
                model_id="deterministic",
                fallback_used=True,
            )

        raise AppException(
            "Dịch vụ AI tạm thời không khả dụng. Vui lòng thử lại sau ít phút.",
            code="PROVIDER_UNAVAILABLE",
            status_code=503,
        )
