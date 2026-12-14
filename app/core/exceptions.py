"""Ngoại lệ ứng dụng và các hàm xử lý HTTP trả về thông báo thân thiện (non-tech) trên toàn hệ thống."""

from __future__ import annotations

import re
from typing import Any

from fastapi import Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

_TECH_LEAK_PATTERN = re.compile(
    r"(?i)(sqlalchemy|asyncpg|psycopg|traceback|postgresql://|select\s+.+\s+from|"
    r"insert\s+into|syntax\s+error|column\s+\"|relation\s+\"|internal\s+server\s+error|"
    r"credentials\s+are\s+not\s+configured|statement_timeout|pydantic|validationerror)"
)

_DEFAULT_NON_TECH_BY_STATUS: dict[int, str] = {
    400: "Yêu cầu chưa hợp lệ. Vui lòng kiểm tra lại thông tin đã nhập.",
    401: "Phiên đăng nhập đã hết hạn hoặc chưa hợp lệ. Vui lòng đăng nhập lại.",
    403: "Bạn không có quyền thực hiện thao tác hoặc xem dữ liệu này.",
    404: "Không tìm thấy dữ liệu hoặc chức năng bạn yêu cầu.",
    405: "Thao tác này hiện không được hỗ trợ.",
    409: "Dữ liệu đang bị trùng lặp hoặc xung đột. Vui lòng kiểm tra lại.",
    422: "Thông tin gửi lên chưa đúng định dạng hoặc còn thiếu. Vui lòng kiểm tra lại.",
    429: "Bạn đang gửi yêu cầu quá nhanh. Vui lòng thử lại sau ít phút.",
    501: "Chức năng này hiện đang được phát triển và chưa khả dụng.",
    503: "Dịch vụ tạm thời chưa sẵn sàng. Vui lòng thử lại sau ít phút.",
}


def to_non_tech_message(message: str | None, status_code: int) -> str:
    """Đảm bảo mọi thông báo lỗi trả ra client đều thân thiện, không lộ chi tiết kỹ thuật."""
    fallback = _DEFAULT_NON_TECH_BY_STATUS.get(
        status_code,
        "Hệ thống đang gặp sự cố tạm thời. Vui lòng thử lại sau hoặc liên hệ quản trị viên.",
    )
    if not message or not message.strip():
        return fallback
    if _TECH_LEAK_PATTERN.search(message):
        return fallback
    return message


class AppException(Exception):  # noqa: N818
    """Ngoại lệ nghiệp vụ được biểu diễn theo cấu trúc lỗi API chuẩn."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        code: str = "APP_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details or {}
        super().__init__(message)


_SECRET_REDACT_PATTERN = re.compile(
    r"(?i)(postgresql(?:\+\w+)?://[^\s\"']+|(?:password|secret|token|api[_-]?key)\s*[:=]\s*[^\s,;]+)"
)


def _redact_for_audit_log(text: str) -> str:
    """Ẩn mật khẩu/token trước khi ghi nội dung lỗi chi tiết vào file audit log."""
    return _SECRET_REDACT_PATTERN.sub("[REDACTED]", text)


async def app_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Biểu diễn AppException theo cấu trúc lỗi non-tech chuẩn của toàn hệ thống."""
    request_id = getattr(request.state, "request_id", None)
    if not isinstance(exc, AppException):
        request.state.error_code = "INTERNAL_SERVER_ERROR"
        request.state.error_message = _redact_for_audit_log(f"{type(exc).__name__}: {exc}")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "success": False,
                "error": {
                    "code": "INTERNAL_SERVER_ERROR",
                    "message": to_non_tech_message(None, 500),
                    "details": {},
                    "request_id": request_id,
                },
            },
        )

    request.state.error_code = exc.code
    request.state.error_message = _redact_for_audit_log(exc.message)
    request.state.error_detail = exc.details or None
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "error": {
                "code": exc.code,
                "message": to_non_tech_message(exc.message, exc.status_code),
                "details": exc.details,
                "request_id": request_id,
            },
        },
    )


async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Chuyển lỗi validate dữ liệu (422) sang thông báo non-tech; ghi rõ trường lỗi vào audit log."""
    request.state.error_code = "VALIDATION_ERROR"
    field_errors = [
        {
            "field": ".".join(str(p) for p in err.get("loc", ())),
            "reason": str(err.get("msg", "")),
            "type": str(err.get("type", "")),
        }
        for err in exc.errors()
    ]
    request.state.error_message = (
        f"Validation failed on {request.method} {request.url.path}: "
        + "; ".join(f"{e['field']} ({e['reason']})" for e in field_errors)
    )
    request.state.error_detail = field_errors
    request_id = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "success": False,
            "error": {
                "code": "VALIDATION_ERROR",
                "message": _DEFAULT_NON_TECH_BY_STATUS[422],
                "details": {},
                "request_id": request_id,
            },
        },
    )


async def http_exception_handler(
    request: Request,
    exc: StarletteHTTPException,
) -> JSONResponse:
    """Chuyển HTTPException mặc định của FastAPI/Starlette sang thông báo non-tech; ghi rõ lỗi vào audit log."""
    request.state.error_code = f"HTTP_{exc.status_code}"
    raw_msg = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    request.state.error_message = _redact_for_audit_log(
        f"HTTP {exc.status_code} on {request.method} {request.url.path}: {raw_msg}"
    )
    request_id = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "error": {
                "code": f"HTTP_{exc.status_code}",
                "message": to_non_tech_message(raw_msg, exc.status_code),
                "details": {},
                "request_id": request_id,
            },
        },
    )


async def unhandled_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """Bắt mọi lỗi không lường trước (500): trả non-tech cho client, ghi rõ loại & nội dung lỗi vào audit log."""
    request.state.error_code = "INTERNAL_SERVER_ERROR"
    request.state.error_message = _redact_for_audit_log(
        f"Unhandled {type(exc).__name__} on {request.method} {request.url.path}: {exc}"
    )
    request_id = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "success": False,
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": to_non_tech_message(None, 500),
                "details": {},
                "request_id": request_id,
            },
        },
    )
