"""Typed schemas cho Shared Diagnostic Analytics Engine.

Phân biệt rạch ròi: observed_facts, comparative_findings, associated_factors,
possible_explanations, missing_evidence, recommended_investigations, recommended_actions.
Không khẳng định quan hệ nhân quả khi chỉ có bằng chứng tương quan.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DiagnosticResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    use_case_id: str
    domain: str
    status: str  # AVAILABLE | INSUFFICIENT_DATA | STALE_DATA
    target_object: dict[str, Any]
    observed_facts: list[str] = Field(default_factory=list)
    comparative_findings: list[str] = Field(default_factory=list)
    associated_factors: list[str] = Field(default_factory=list)
    possible_explanations: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    recommended_investigations: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    evidence_references: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    # Số liệu theo lớp học phần và điểm thành phần (rỗng khi chưa có nguồn tương ứng).
    class_breakdown: list[dict[str, Any]] = Field(default_factory=list)
    component_scores: dict[str, Any] | None = None
    requires_human_review: bool = True
