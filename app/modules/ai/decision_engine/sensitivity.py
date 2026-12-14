"""Phân tích độ nhạy trọng số (Weight Sensitivity Analysis) cho WSM."""

from __future__ import annotations

from typing import Any

from app.modules.ai.decision_engine.mcda import score_and_rank_wsm
from app.modules.ai.decision_engine.schemas import CriterionSpec, SensitivityCheck


def run_weight_sensitivity(
    candidates: list[dict[str, Any]],
    *,
    id_field: str,
    criteria: list[CriterionSpec],
    delta: float = 0.10,
) -> list[SensitivityCheck]:
    """Thử nghiệm biến thiên trọng số +/- delta cho từng tiêu chí để kiểm tra độ ổn định xếp hạng."""
    base_ranked, _ = score_and_rank_wsm(candidates, id_field=id_field, criteria=criteria)
    if len(base_ranked) < 2 or len(criteria) < 2:
        return []

    base_order = [r.target_id for r in base_ranked]
    base_top = base_order[0]
    checks: list[SensitivityCheck] = []

    for idx, target_c in enumerate(criteria):
        for step in (-delta, delta):
            new_w = target_c.weight + step
            if new_w <= 0.0 or new_w >= 1.0:
                continue
            remaining = 1.0 - new_w
            others_sum = sum(c.weight for i, c in enumerate(criteria) if i != idx)
            if others_sum <= 0:
                continue

            perturbed: list[CriterionSpec] = []
            for i, c in enumerate(criteria):
                w = new_w if i == idx else (c.weight / others_sum) * remaining
                perturbed.append(
                    CriterionSpec(
                        metric_key=c.metric_key,
                        weight=w,
                        direction=c.direction,
                        normalization=c.normalization,
                    )
                )

            new_ranked, _ = score_and_rank_wsm(candidates, id_field=id_field, criteria=perturbed)
            new_order = [r.target_id for r in new_ranked]
            new_top = new_order[0] if new_order else None
            checks.append(
                SensitivityCheck(
                    perturbed_metric=target_c.metric_key,
                    delta=step,
                    top_candidate_changed=(new_top != base_top),
                    rank_order_changed=(new_order != base_order),
                    new_top_target_id=new_top,
                )
            )

    return checks
