"""Evidence Builder for AI Gold-only query results.

Evidence is deterministically constructed from actual Gold query rows,
never generated or modified by an LLM.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(default_factory=lambda: str(uuid4()))
    dataset_key: str
    dataset_id: int
    domain: str
    scope: str
    gold_snapshot_id: str
    silver_snapshot_id: str
    recipe_version: str
    published_at: datetime
    metric_key: str
    metric_value: int
    counting_unit: str
    dimensions: dict[str, Any]
    filters_applied: dict[str, Any]
    row_count: int
    freshness_warning: bool = False
    data_coverage: str | None = None
    limitations: list[str] = Field(default_factory=list)


def build_evidence_items(
    *,
    rows: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    dataset_key: str,
    counting_unit: str,
    filters_applied: dict[str, Any],
    freshness_warning: bool,
    limitations: tuple[str, ...] | list[str],
) -> list[EvidenceItem]:
    """Tạo danh sách EvidenceItem xác định từ dữ liệu Gold thực tế (không do LLM sinh ra)."""
    row_count = len(rows)
    items: list[EvidenceItem] = []
    for row in rows:
        published_raw = row["finished_at"]
        if isinstance(published_raw, str):
            published_at = datetime.fromisoformat(published_raw.replace("Z", "+00:00"))
        else:
            published_at = published_raw
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=UTC)

        dims = row.get("dimensions") or {}
        if not isinstance(dims, dict):
            dims = {"raw": dims}

        items.append(
            EvidenceItem(
                dataset_key=dataset_key,
                dataset_id=int(row["dataset_id"]),
                domain=str(row["domain"]),
                scope=str(row["scope"]),
                gold_snapshot_id=str(row["gold_snapshot_id"]),
                silver_snapshot_id=str(row["silver_snapshot_id"]),
                recipe_version=str(row["recipe_version"]),
                published_at=published_at,
                metric_key=str(row["metric"]),
                metric_value=int(row["value"]),
                counting_unit=counting_unit,
                dimensions=dims,
                filters_applied=dict(filters_applied),
                row_count=row_count,
                freshness_warning=freshness_warning,
                data_coverage=None,  # Gold views do not yet expose quarantine/quality coverage
                limitations=list(limitations),
            )
        )
    return items
