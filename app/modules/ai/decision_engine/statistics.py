"""Các hàm thống kê mô tả xác định (Deterministic Statistical Analysis) dùng chung.

- Không thay giá trị None bằng 0.
- Trả None khi mẫu số bằng 0.
- Không suy luận quan hệ nhân quả từ tương quan.
"""

from __future__ import annotations

import math
from statistics import median
from typing import Any


def safe_ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator


def safe_percentage(
    numerator: float | None,
    denominator: float | None,
    *,
    decimals: int = 2,
) -> float | None:
    ratio = safe_ratio(numerator, denominator)
    if ratio is None:
        return None
    return round(ratio * 100.0, decimals)


def weighted_average(
    values: list[float | None],
    weights: list[float | None],
) -> float | None:
    """Tính trung bình có trọng số, bỏ qua cặp thiếu giá trị hoặc trọng số <= 0."""
    if len(values) != len(weights):
        raise ValueError("values and weights must have equal length")
    total_w = 0.0
    weighted_sum = 0.0
    for v, w in zip(values, weights, strict=True):
        if v is None or w is None or w <= 0:
            continue
        weighted_sum += v * w
        total_w += w
    if total_w == 0.0:
        return None
    return round(weighted_sum / total_w, 4)


def absolute_diff(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None:
        return None
    return round(current - previous, 4)


def percentage_point_diff(current_pct: float | None, previous_pct: float | None) -> float | None:
    """Chênh lệch điểm phần trăm (percentage points), không dùng tỷ lệ tương đối gây hiểu nhầm."""
    return absolute_diff(current_pct, previous_pct)


def descriptive_summary(values: list[float | None]) -> dict[str, Any]:
    """Thống kê mô tả cơ bản trên các giá trị không null."""
    clean = [float(v) for v in values if v is not None]
    if not clean:
        return {
            "count": 0,
            "missing_count": len(values),
            "min": None,
            "max": None,
            "mean": None,
            "median": None,
            "std_dev": None,
        }
    n = len(clean)
    mean_val = sum(clean) / n
    variance = sum((x - mean_val) ** 2 for x in clean) / n
    return {
        "count": n,
        "missing_count": len(values) - n,
        "min": min(clean),
        "max": max(clean),
        "mean": round(mean_val, 4),
        "median": round(float(median(clean)), 4),
        "std_dev": round(math.sqrt(variance), 4),
    }


def distribution_summary(counts: dict[str, int]) -> dict[str, Any]:
    """Tóm tắt phân bố tỷ trọng theo nhóm từ số đếm không âm."""
    total = sum(v for v in counts.values() if v >= 0)
    shares = {k: safe_percentage(float(v), float(total)) for k, v in counts.items()}
    return {"total": total, "counts": dict(counts), "shares_pct": shares}
