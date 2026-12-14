"""Chuẩn hóa tiêu chí (Normalization) cho MCDA.

Không bao giờ thay giá trị None bằng 0; giữ nguyên None để tầng MCDA xử lý rõ ràng.
"""

from __future__ import annotations

from app.modules.ai.decision_engine.schemas import CriterionDirection, NormalizationMethod


def normalize_values(
    values: list[float | None],
    *,
    method: NormalizationMethod = NormalizationMethod.MIN_MAX,
    direction: CriterionDirection = CriterionDirection.BENEFIT,
) -> list[float | None]:
    """Chuẩn hóa danh sách giá trị về thang [0.0, 1.0] theo hướng BENEFIT hoặc COST."""
    clean = [v for v in values if v is not None]
    if not clean:
        return [None for _ in values]

    min_v = min(clean)
    max_v = max(clean)

    normalized: list[float | None] = []
    for v in values:
        if v is None:
            normalized.append(None)
            continue

        if method == NormalizationMethod.MIN_MAX:
            if max_v == min_v:
                score = 1.0 if max_v > 0 else 0.0
            elif direction == CriterionDirection.BENEFIT:
                score = (v - min_v) / (max_v - min_v)
            else:
                score = (max_v - v) / (max_v - min_v)
        elif method == NormalizationMethod.MAX_RATIO:
            if max_v <= 0:
                score = 0.0
            elif direction == CriterionDirection.BENEFIT:
                score = v / max_v
            else:
                score = 1.0 - (v / max_v)
        else:
            raise ValueError(f"Unsupported normalization method: {method}")

        normalized.append(round(max(0.0, min(1.0, score)), 6))
    return normalized
