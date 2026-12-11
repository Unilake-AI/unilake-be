"""Middleware gắn X-Request-ID và ghi audit log toàn bộ API vào thư mục `audit/`."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING
from uuid import uuid4

from app.core.audit_logger import write_api_audit_entry

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fastapi import Request, Response


REQUEST_ID_HEADER = "X-Request-ID"


async def request_id_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Gắn mã định danh yêu cầu, đo thời gian xử lý và ghi audit log vào `audit/`."""
    request_id = request.headers.get(REQUEST_ID_HEADER, str(uuid4()))
    request.state.request_id = request_id
    started = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers[REQUEST_ID_HEADER] = request_id
        return response
    finally:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        write_api_audit_entry(
            {
                "request_id": request_id,
                "api": f"{request.method} {request.url.path}",
                "method": request.method,
                "path": request.url.path,
                "query_keys": sorted(request.query_params.keys()),
                "status_code": status_code,
                "latency_ms": latency_ms,
                "client_ip": request.client.host if request.client else None,
                "error_code": getattr(request.state, "error_code", None),
                "error_message": getattr(request.state, "error_message", None),
                "error_detail": getattr(request.state, "error_detail", None),
            }
        )
