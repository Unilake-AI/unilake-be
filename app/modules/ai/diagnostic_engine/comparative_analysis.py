"""Phân tích so sánh ngang hàng (Comparative Analysis) xác định."""

from __future__ import annotations

from typing import Any

from app.modules.ai.decision_engine.statistics import descriptive_summary, percentage_point_diff


def compare_target_against_peers(
    target_value: float | None,
    peer_values: list[float | None],
) -> dict[str, Any]:
    """So sánh giá trị của đối tượng mục tiêu với trung vị và trung bình nhóm cùng kỳ."""
    stats = descriptive_summary(peer_values)
    delta_vs_median = percentage_point_diff(target_value, stats["median"])
    delta_vs_mean = percentage_point_diff(target_value, stats["mean"])
    return {
        "target_value": target_value,
        "peer_count": stats["count"],
        "peer_median": stats["median"],
        "peer_mean": stats["mean"],
        "delta_vs_median_pp": delta_vs_median,
        "delta_vs_mean_pp": delta_vs_mean,
    }
