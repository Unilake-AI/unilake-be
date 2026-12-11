"""Allowlist metadata views (`gov_meta.*`) và bộ lọc ẩn thông tin nhạy cảm (Redaction)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.exceptions import AppException


@dataclass(frozen=True)
class GovernanceViewSpec:
    view_key: str
    view_name: str
    source_type: str  # "GOVERNANCE_METADATA" | "SYSTEM_METRICS"
    description: str


GOVERNANCE_VIEW_REGISTRY: dict[str, GovernanceViewSpec] = {
    "gov_meta.data_quality_summary": GovernanceViewSpec(
        view_key="gov_meta.data_quality_summary",
        view_name="gov_meta.data_quality_summary",
        source_type="GOVERNANCE_METADATA",
        description="Tổng hợp số lượng Data Quality issues theo dataset/domain/status.",
    ),
    "gov_meta.quarantine_summary": GovernanceViewSpec(
        view_key="gov_meta.quarantine_summary",
        view_name="gov_meta.quarantine_summary",
        source_type="GOVERNANCE_METADATA",
        description="Tổng hợp số bản ghi quarantine theo error_code (không có raw payload).",
    ),
    "gov_meta.dataset_publication_status": GovernanceViewSpec(
        view_key="gov_meta.dataset_publication_status",
        view_name="gov_meta.dataset_publication_status",
        source_type="GOVERNANCE_METADATA",
        description="Trạng thái cleaning, publication, Gold job và Gold sync theo dataset.",
    ),
    "gov_meta.pipeline_lineage": GovernanceViewSpec(
        view_key="gov_meta.pipeline_lineage",
        view_name="gov_meta.pipeline_lineage",
        source_type="GOVERNANCE_METADATA",
        description="Cạnh lineage giữa các tầng Bronze -> Silver -> Gold.",
    ),
    "gov_meta.worker_health": GovernanceViewSpec(
        view_key="gov_meta.worker_health",
        view_name="gov_meta.worker_health",
        source_type="SYSTEM_METRICS",
        description="Heartbeat và độ trễ của các Gold worker.",
    ),
    "gov_meta.pipeline_jobs_summary": GovernanceViewSpec(
        view_key="gov_meta.pipeline_jobs_summary",
        view_name="gov_meta.pipeline_jobs_summary",
        source_type="SYSTEM_METRICS",
        description="Trạng thái và mã lỗi kỹ thuật của các Gold job.",
    ),
}

_SENSITIVE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"postgresql(?:\+\w+)?://[^\s\"']+", re.IGNORECASE), "[REDACTED_DB_URL]"),
    (re.compile(r"(?i)(password|secret|api[_-]?key|token)\s*[:=]\s*[^\s,;]+"), r"\1=[REDACTED]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
    (re.compile(r"\b(?:\+84|0)\d{9,10}\b"), "[REDACTED_PHONE]"),
)


def redact_sensitive_text(value: str | None) -> str | None:
    """Loại bỏ connection strings, passwords, API keys, email và số điện thoại khỏi chuỗi text."""
    if value is None:
        return None
    sanitized = value
    for pattern, replacement in _SENSITIVE_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def require_approved_gov_view(view_key: str) -> GovernanceViewSpec:
    spec = GOVERNANCE_VIEW_REGISTRY.get(view_key)
    if spec is None:
        raise AppException(
            f"Governance metadata view '{view_key}' không nằm trong allowlist.",
            code="GOV_VIEW_NOT_ALLOWED",
            status_code=400,
        )
    return spec
