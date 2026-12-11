"""Governance & System Evidence Builder.

Phân biệt rõ ràng với Business Gold Evidence:
- `source_type` luôn là `GOVERNANCE_METADATA` hoặc `SYSTEM_METRICS`, TUYỆT ĐỐI không gán nhãn `GOLD`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class GovernanceEvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(default_factory=lambda: str(uuid4()))
    source_type: Literal["GOVERNANCE_METADATA", "SYSTEM_METRICS"]
    view_key: str
    dataset_id: int | None = None
    domain: str | None = None
    job_id: str | None = None
    cleaning_run_id: str | None = None
    snapshot_id: str | None = None
    error_code: str | None = None
    metric_value: int | float | None = None
    observed_at: datetime
    filters_applied: dict[str, Any]
    limitations: list[str] = Field(default_factory=list)


def normalize_observed_at(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.now(UTC)
