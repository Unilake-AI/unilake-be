"""Phát hiện dấu hiệu bất thường (Anomaly Detection) bằng IQR trên dữ liệu thực tế."""

from __future__ import annotations

from typing import Any


def detect_high_outlier_iqr(
    target_value: float | None,
    peer_values: list[float | None],
) -> dict[str, Any]:
    """Kiểm tra đối tượng có vượt ngưỡng bất thường trên (Q3 + 1.5 * IQR) hay không."""
    clean = sorted(float(v) for v in peer_values if v is not None)
    if target_value is None or len(clean) < 4:
        return {"evaluated": False, "is_high_outlier": False, "upper_fence": None}

    n = len(clean)
    q1 = clean[n // 4]
    q3 = clean[(3 * n) // 4]
    iqr = q3 - q1
    upper_fence = round(q3 + 1.5 * iqr, 4)
    return {
        "evaluated": True,
        "is_high_outlier": float(target_value) > upper_fence,
        "upper_fence": upper_fence,
        "q1": q1,
        "q3": q3,
    }
