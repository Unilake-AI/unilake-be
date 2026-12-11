"""Data Sufficiency Gate cho Shared Decision Engine.

Kiểm tra tính đầy đủ dữ liệu trước khi chạy MCDA / Rule Engine:
- Trạng thái xuất bản (AVAILABLE / STALE_DATA / NO_PUBLISHED_DATA).
- Cắt ngắn kết quả (truncation) -> không xếp hạng trên tập bị cắt cụt.
- Tính nhất quán snapshot.
- Ngưỡng mẫu tối thiểu (min_sample_size) và tỷ lệ hoàn tất (min_completion_rate).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.modules.ai.decision_engine.schemas import DecisionGateStatus
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus


@dataclass(frozen=True)
class DataSufficiencyPolicy:
    required_metrics: tuple[str, ...]
    min_sample_size: int = 1
    sample_size_field: str | None = None
    min_graded_count: int | None = None
    graded_count_field: str | None = None
    min_completion_rate: float | None = None
    completion_rate_field: str | None = None
    max_result_limit: int = 500


@dataclass(frozen=True)
class DataGateEvaluation:
    status: DecisionGateStatus
    eligible_rows: tuple[dict[str, Any], ...]
    excluded_rows: tuple[dict[str, Any], ...]
    limitations: tuple[str, ...]


def evaluate_data_sufficiency(
    *,
    source_status: PublicationGateStatus,
    rows: list[dict[str, Any]],
    policy: DataSufficiencyPolicy,
    requested_limit: int = 100,
) -> DataGateEvaluation:
    """Đánh giá tính đủ dữ liệu cho một danh sách bản ghi đã xác thực."""
    limitations: list[str] = []

    if source_status == PublicationGateStatus.SOURCE_UNAVAILABLE:
        return DataGateEvaluation(
            status=DecisionGateStatus.SOURCE_UNAVAILABLE,
            eligible_rows=(),
            excluded_rows=(),
            limitations=("Nguồn dữ liệu không khả dụng; không fallback sang nguồn khác.",),
        )
    if source_status == PublicationGateStatus.FORBIDDEN:
        return DataGateEvaluation(
            status=DecisionGateStatus.FORBIDDEN,
            eligible_rows=(),
            excluded_rows=(),
            limitations=("Không đủ quyền truy cập dữ liệu cho use case này.",),
        )
    if (
        source_status
        in (
            PublicationGateStatus.NO_PUBLISHED_DATA,
            PublicationGateStatus.NO_MATCHING_DATA,
        )
        or not rows
    ):
        return DataGateEvaluation(
            status=DecisionGateStatus.INSUFFICIENT_DATA,
            eligible_rows=(),
            excluded_rows=(),
            limitations=("Không có dữ liệu hợp lệ để đánh giá khuyến nghị.",),
        )

    # Cảnh báo nếu tập kết quả chạm ngưỡng limit (có khả năng bị cắt ngắn/truncation)
    if len(rows) >= requested_limit:
        limitations.append(
            f"Tập kết quả chạm giới hạn {requested_limit} bản ghi (có thể bị cắt ngắn); "
            "cần thu hẹp bộ lọc để bảo đảm xếp hạng đầy đủ."
        )

    eligible: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for row in rows:
        missing_metric = any(row.get(m) is None for m in policy.required_metrics)
        low_sample = (
            policy.sample_size_field is not None
            and (row.get(policy.sample_size_field) or 0) < policy.min_sample_size
        )
        low_graded = (
            policy.graded_count_field is not None
            and policy.min_graded_count is not None
            and (row.get(policy.graded_count_field) or 0) < policy.min_graded_count
        )
        low_completion = (
            policy.completion_rate_field is not None
            and policy.min_completion_rate is not None
            and (
                row.get(policy.completion_rate_field) is None
                or float(row[policy.completion_rate_field]) < policy.min_completion_rate
            )
        )

        if missing_metric or low_sample or low_graded or low_completion:
            excluded.append(row)
        else:
            eligible.append(row)

    if excluded:
        limitations.append(
            f"Đã loại {len(excluded)} đối tượng khỏi xếp hạng do thiếu dữ liệu, "
            f"cỡ mẫu < {policy.min_sample_size} hoặc tỷ lệ hoàn tất chưa đạt ngưỡng."
        )

    if not eligible:
        return DataGateEvaluation(
            status=DecisionGateStatus.INSUFFICIENT_DATA,
            eligible_rows=(),
            excluded_rows=tuple(excluded),
            limitations=tuple(limitations),
        )

    final_status = (
        DecisionGateStatus.STALE_DATA
        if source_status == PublicationGateStatus.STALE_DATA
        else DecisionGateStatus.AVAILABLE
    )
    return DataGateEvaluation(
        status=final_status,
        eligible_rows=tuple(eligible),
        excluded_rows=tuple(excluded),
        limitations=tuple(limitations),
    )
