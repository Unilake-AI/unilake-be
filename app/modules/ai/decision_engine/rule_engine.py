"""Deterministic Rule Engine dùng chung cho Shared Decision Engine.

Mỗi rule được định nghĩa tường minh, có `policy_version` thử nghiệm rõ ràng
(không coi ngưỡng thử nghiệm là chính sách chính thức của nhà trường).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.modules.ai.decision_engine.schemas import TriggeredRule


@dataclass(frozen=True)
class RuleDefinition:
    rule_id: str
    domain: str
    required_metrics: tuple[str, ...]
    severity: str  # HIGH | MEDIUM | LOW | INFO
    policy_version: str
    predicate: Callable[[dict[str, Any]], bool]
    explanation_builder: Callable[[dict[str, Any]], str]
    recommended_action: str


def evaluate_rules(
    item: dict[str, Any],
    rules: tuple[RuleDefinition, ...],
    *,
    evidence_references: list[str] | None = None,
) -> list[TriggeredRule]:
    """Đánh giá tuần tự các rule xác định trên một đối tượng; bỏ qua rule thiếu metric."""
    triggered: list[TriggeredRule] = []
    refs = list(evidence_references or [])
    for rule in rules:
        if any(item.get(m) is None for m in rule.required_metrics):
            continue
        if rule.predicate(item):
            triggered.append(
                TriggeredRule(
                    rule_id=rule.rule_id,
                    domain=rule.domain,
                    severity=rule.severity,
                    explanation=rule.explanation_builder(item),
                    recommended_action=rule.recommended_action,
                    policy_version=rule.policy_version,
                    evidence_references=refs,
                )
            )
    return triggered
