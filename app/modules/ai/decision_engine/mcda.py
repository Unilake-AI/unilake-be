"""MCDA Engine — Weighted Sum Model (WSM) xác định (Deterministic).

- Xác thực tổng trọng số = 1.0 (sai số <= 1e-6).
- Loại bỏ đối tượng thiếu tiêu chí bắt buộc (không thay None bằng 0).
- Tính đóng góp từng tiêu chí (per-criterion contribution) và xếp hạng chuẩn (tie handling: 1, 1, 3).
- Điểm ưu tiên [0, 1] KHÔNG được diễn giải là xác suất rủi ro.
"""

from __future__ import annotations

from typing import Any

from app.modules.ai.decision_engine.normalization import normalize_values
from app.modules.ai.decision_engine.schemas import CriterionSpec, ScoredCandidate


def validate_weights(criteria: list[CriterionSpec]) -> None:
    if not criteria:
        raise ValueError("MCDA_INVALID_WEIGHTS: criteria list must not be empty")
    total = sum(c.weight for c in criteria)
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"MCDA_INVALID_WEIGHTS: weights must sum to 1.0, got {total:.6f}")


def score_and_rank_wsm(
    candidates: list[dict[str, Any]],
    *,
    id_field: str,
    criteria: list[CriterionSpec],
) -> tuple[list[ScoredCandidate], list[str]]:
    """Chấm điểm WSM và xếp hạng các đối tượng đủ dữ liệu; trả về (ranked, excluded_ids)."""
    validate_weights(criteria)

    eligible: list[dict[str, Any]] = []
    excluded_ids: list[str] = []
    for item in candidates:
        tid = str(item[id_field])
        if any(item.get(c.metric_key) is None for c in criteria):
            excluded_ids.append(tid)
        else:
            eligible.append(item)

    if not eligible:
        return [], excluded_ids

    # Chuẩn hóa từng tiêu chí trên tập eligible
    norm_matrix: dict[str, list[float | None]] = {}
    for c in criteria:
        raw_col = [float(item[c.metric_key]) for item in eligible]
        norm_matrix[c.metric_key] = normalize_values(
            raw_col,
            method=c.normalization,
            direction=c.direction,
        )

    scored_raw: list[tuple[str, float, dict[str, float], dict[str, Any]]] = []
    for idx, item in enumerate(eligible):
        tid = str(item[id_field])
        contributions: dict[str, float] = {}
        total_score = 0.0
        for c in criteria:
            norm_val = norm_matrix[c.metric_key][idx]
            assert norm_val is not None
            contrib = round(norm_val * c.weight, 6)
            contributions[c.metric_key] = contrib
            total_score += contrib
        scored_raw.append((tid, round(total_score, 6), contributions, item))

    # Sắp xếp xác định: điểm giảm dần, sau đó theo target_id tăng dần
    scored_raw.sort(key=lambda x: (-x[1], x[0]))

    # Standard competition ranking cho tie handling (vd: 1, 1, 3)
    ranked: list[ScoredCandidate] = []
    prev_score: float | None = None
    current_rank = 0
    for position, (tid, score, contribs, raw_item) in enumerate(scored_raw, start=1):
        if prev_score is None or score != prev_score:
            current_rank = position
            prev_score = score
        ranked.append(
            ScoredCandidate(
                target_id=tid,
                rank=current_rank,
                priority_score=score,
                criteria_contributions=contribs,
                raw_metrics={c.metric_key: raw_item[c.metric_key] for c in criteria},
            )
        )

    return ranked, excluded_ids


def score_and_rank_topsis(
    candidates: list[dict[str, Any]],
    *,
    id_field: str,
    criteria: list[CriterionSpec],
) -> tuple[list[ScoredCandidate], list[str]]:
    """TOPSIS thực nghiệm độc lập (Vector Normalization + Ideal Best/Worst + Closeness Coefficient).

    Xử lý an toàn: missing values (loại bỏ), mẫu số = 0 (constant zero column -> 0.0), và ties.
    """
    import math
    from app.modules.ai.decision_engine.schemas import CriterionDirection

    validate_weights(criteria)

    eligible: list[dict[str, Any]] = []
    excluded_ids: list[str] = []
    for item in candidates:
        tid = str(item[id_field])
        if any(item.get(c.metric_key) is None for c in criteria):
            excluded_ids.append(tid)
        else:
            eligible.append(item)

    if not eligible:
        return [], excluded_ids

    # Vector normalization * weight
    weighted_matrix: dict[str, list[float]] = {}
    ideal_best: dict[str, float] = {}
    ideal_worst: dict[str, float] = {}

    for c in criteria:
        col = [float(item[c.metric_key]) for item in eligible]
        denom = math.sqrt(sum(v * v for v in col))
        w_col = [(v / denom) * c.weight if denom > 0 else 0.0 for v in col]
        weighted_matrix[c.metric_key] = w_col
        if c.direction == CriterionDirection.BENEFIT:
            ideal_best[c.metric_key] = max(w_col)
            ideal_worst[c.metric_key] = min(w_col)
        else:
            ideal_best[c.metric_key] = min(w_col)
            ideal_worst[c.metric_key] = max(w_col)

    scored_raw: list[tuple[str, float, dict[str, float], dict[str, Any]]] = []
    for idx, item in enumerate(eligible):
        tid = str(item[id_field])
        d_pos = math.sqrt(
            sum(
                (weighted_matrix[c.metric_key][idx] - ideal_best[c.metric_key]) ** 2
                for c in criteria
            )
        )
        d_neg = math.sqrt(
            sum(
                (weighted_matrix[c.metric_key][idx] - ideal_worst[c.metric_key]) ** 2
                for c in criteria
            )
        )
        denom = d_pos + d_neg
        closeness = round(d_neg / denom, 6) if denom > 0 else 0.5
        contribs = {c.metric_key: round(weighted_matrix[c.metric_key][idx], 6) for c in criteria}
        scored_raw.append((tid, closeness, contribs, item))

    scored_raw.sort(key=lambda x: (-x[1], x[0]))
    ranked: list[ScoredCandidate] = []
    prev_score: float | None = None
    current_rank = 0
    for position, (tid, score, contribs, raw_item) in enumerate(scored_raw, start=1):
        if prev_score is None or score != prev_score:
            current_rank = position
            prev_score = score
        ranked.append(
            ScoredCandidate(
                target_id=tid,
                rank=current_rank,
                priority_score=score,
                criteria_contributions=contribs,
                raw_metrics={c.metric_key: raw_item[c.metric_key] for c in criteria},
            )
        )
    return ranked, excluded_ids


def compare_wsm_and_topsis(
    candidates: list[dict[str, Any]],
    *,
    id_field: str,
    criteria: list[CriterionSpec],
    top_k: int = 3,
) -> dict[str, Any]:
    """So sánh thực nghiệm WSM vs TOPSIS: Spearman, Kendall, Top-K agreement và thời gian chạy."""
    import time

    t0 = time.perf_counter()
    wsm_ranked, excluded = score_and_rank_wsm(candidates, id_field=id_field, criteria=criteria)
    wsm_ms = round((time.perf_counter() - t0) * 1000, 4)

    t1 = time.perf_counter()
    topsis_ranked, _ = score_and_rank_topsis(candidates, id_field=id_field, criteria=criteria)
    topsis_ms = round((time.perf_counter() - t1) * 1000, 4)

    n = len(wsm_ranked)
    if n < 2:
        return {
            "candidate_count": n,
            "excluded_count": len(excluded),
            "spearman_rho": None,
            "kendall_tau": None,
            "top_k_agreement": None,
            "wsm_ms": wsm_ms,
            "topsis_ms": topsis_ms,
        }

    wsm_rank_map = {r.target_id: r.rank for r in wsm_ranked}
    topsis_rank_map = {r.target_id: r.rank for r in topsis_ranked}
    ids = [r.target_id for r in wsm_ranked]

    # Spearman rank correlation
    d_sq_sum = sum((wsm_rank_map[i] - topsis_rank_map[i]) ** 2 for i in ids)
    spearman = round(1.0 - (6.0 * d_sq_sum) / (n * (n * n - 1)), 4)

    # Kendall tau-a
    concordant = 0
    discordant = 0
    for i in range(n):
        for j in range(i + 1, n):
            a, b = ids[i], ids[j]
            s1 = wsm_rank_map[a] - wsm_rank_map[b]
            s2 = topsis_rank_map[a] - topsis_rank_map[b]
            if s1 * s2 > 0:
                concordant += 1
            elif s1 * s2 < 0:
                discordant += 1
    total_pairs = n * (n - 1) / 2
    kendall = round((concordant - discordant) / total_pairs, 4) if total_pairs > 0 else None

    k = min(top_k, n)
    wsm_top_k = {r.target_id for r in wsm_ranked[:k]}
    topsis_top_k = {r.target_id for r in topsis_ranked[:k]}
    top_k_agreement = round(len(wsm_top_k & topsis_top_k) / k, 4)

    return {
        "candidate_count": n,
        "excluded_count": len(excluded),
        "spearman_rho": spearman,
        "kendall_tau": kendall,
        "top_k_agreement": top_k_agreement,
        "wsm_ms": wsm_ms,
        "topsis_ms": topsis_ms,
    }
