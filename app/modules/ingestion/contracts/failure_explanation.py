"""Lời giải thích lỗi xử lý tự động, dùng chung cho các trang xem lỗi của tệp."""

from __future__ import annotations

from app.modules.ingestion.services.failure_explanation import REASONS as REASONS
from app.modules.ingestion.services.failure_explanation import STAGE_LABELS as STAGE_LABELS
from app.modules.ingestion.services.failure_explanation import (
    explain_failure as explain_failure,
)
