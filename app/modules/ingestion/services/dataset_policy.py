"""Enforce the configured business workflows for a receiving dataset."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.exceptions import AppException
from app.repositories.business_identity import MODELS

if TYPE_CHECKING:
    from app.modules.ingestion.business_imports import ImportContract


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


def workflow_target_available(contract: ImportContract) -> bool:
    return all(name in MODELS for name in contract.writes)


def require_upload_workflow(contract: ImportContract) -> None:
    if not workflow_target_available(contract):
        raise AppException(
            "Công việc chưa có bảng đích được hỗ trợ ở Gold.",
            code="IMPORT_WORKFLOW_TARGET_UNAVAILABLE",
            status_code=422,
        )
