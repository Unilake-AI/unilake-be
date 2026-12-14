"""Kiểm tra kết nối Cloud-Only Free-Tier Multi-LLM Gateway.

Mặc định chạy ở chế độ Mock Provider (không gọi mạng, không tiêu hao quota).
Chỉ gọi Live Cloud Free API khi đồng thời truyền cờ `--live` VÀ đặt `ALLOW_LIVE_LLM_TESTS=1`.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from app.modules.ai.providers.llm_provider import (
    CloudLLMGateway,
    MockLLMProvider,
    OpenAICompatibleCloudTransport,
    OutboundDataClassification,
    ProviderRegistry,
)


async def _run(live: bool) -> int:
    if live:
        if os.getenv("ALLOW_LIVE_LLM_TESTS") != "1":
            print(
                "BLOCKED: Live LLM test requires ALLOW_LIVE_LLM_TESTS=1 and explicit approval.",
                file=sys.stderr,
            )
            return 2
        registry = ProviderRegistry.from_settings()
        candidates = registry.get_candidates(require_function_calling=False)
        if not candidates or candidates[0].provider_id == "mock":
            print(
                "BLOCKED: Set LLM_PROVIDER=cloud and at least one Free Tier API key in .env.",
                file=sys.stderr,
            )
            return 2
        gateway = CloudLLMGateway(
            registry=registry,
            transport=OpenAICompatibleCloudTransport(),
        )
    else:
        gateway = CloudLLMGateway(transport=MockLLMProvider())

    resp = await gateway.generate(
        messages=[{"role": "user", "content": "Synthetic health check: reply OK."}],
        classification=OutboundDataClassification.PUBLIC_SYNTHETIC,
    )
    print(
        f"STATUS={resp.status} PROVIDER={resp.provider_id} MODEL={resp.model_id} "
        f"FALLBACK={resp.fallback_used} TOKENS={resp.prompt_tokens + resp.completion_tokens}"
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Test UniLake AI Cloud Multi-LLM Gateway")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run against configured Cloud Free-Tier APIs (requires ALLOW_LIVE_LLM_TESTS=1)",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run(args.live)))


if __name__ == "__main__":
    main()
