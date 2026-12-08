"""Các giao diện máy khách LLM."""

from __future__ import annotations

import json
from typing import Any
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def ollama_chat(
    *,
    base_url: str,
    model: str,
    instructions: str,
    question: str,
    schema: dict[str, Any],
    timeout: int,
) -> str:
    request = Request(
        f"{base_url.rstrip('/')}/api/chat",
        data=json.dumps(
            {
                "model": model,
                "messages": [
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": question},
                ],
                "format": schema,
                "stream": False,
                "keep_alive": "10m",
                "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 512},
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # Keep local prompts off system-configured proxies and reject HTTP redirects.
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=timeout) as response:
        body = json.load(response)
    output = body["message"]["content"]
    if not isinstance(output, str) or not output.strip():
        raise ValueError("Empty Ollama response")
    return output


class MockLLMClient:
    """Máy khách LLM có kết quả xác định cho kiểm thử và phát triển cục bộ."""

    async def complete(self, prompt: str) -> str:
        return prompt
