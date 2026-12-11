"""Tiện ích liên kết Evidence References cho Decision Engine."""

from __future__ import annotations

from typing import Any


def extract_evidence_ids(evidence_items: list[Any]) -> list[str]:
    """Trích xuất danh sách evidence_id xác định từ Business Gold hoặc Governance Evidence."""
    ids: list[str] = []
    for item in evidence_items:
        eid = getattr(item, "evidence_id", None)
        if eid:
            ids.append(str(eid))
    return ids
