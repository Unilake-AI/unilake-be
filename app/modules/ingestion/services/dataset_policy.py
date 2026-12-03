"""Enforce the configured business workflows for a receiving dataset."""

from __future__ import annotations

from app.core.exceptions import AppException


def resolve_import_type(allowed: list[str] | None, requested: str | None) -> str | None:
    if allowed is None:
        return requested
    if requested in allowed:
        return requested
    if requested is None and len(allowed) == 1:
        return allowed[0]
    if not allowed:
        raise AppException(
            "Bộ dữ liệu này chưa hỗ trợ nạp tệp lẻ.",
            code="DATASET_WORKFLOW_UNAVAILABLE",
            status_code=422,
        )
    raise AppException(
        "Công việc đã chọn không phù hợp với bộ dữ liệu tiếp nhận.",
        code="DATASET_WORKFLOW_MISMATCH",
        status_code=422,
    )
