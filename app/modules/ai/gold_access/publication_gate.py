"""Publication Gate for AI Gold-only queries.

Validates that rows come from active published Gold views with complete
publication metadata and checks freshness against the dataset policy.
Never queries `gold.aggregate` as a fallback.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from app.modules.ai.gold_access.dataset_registry import GoldDatasetSpec


class PublicationGateStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    NO_PUBLISHED_DATA = "NO_PUBLISHED_DATA"
    NO_MATCHING_DATA = "NO_MATCHING_DATA"
    STALE_DATA = "STALE_DATA"
    FORBIDDEN = "FORBIDDEN"
    UNSUPPORTED_METRIC = "UNSUPPORTED_METRIC"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"


REQUIRED_PUBLICATION_FIELDS = (
    "dataset_id",
    "domain",
    "scope",
    "gold_snapshot_id",
    "silver_snapshot_id",
    "recipe_version",
    "finished_at",
)


@dataclass(frozen=True)
class PublicationValidationResult:
    status: PublicationGateStatus
    valid_rows: tuple[dict[str, Any], ...]
    freshness_warning: bool
    limitations: tuple[str, ...]


def _parse_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def validate_published_rows(
    *,
    rows: list[dict[str, Any]],
    spec: GoldDatasetSpec,
    has_any_published_in_domain: bool,
    now: datetime | None = None,
) -> PublicationValidationResult:
    """Kiểm tra metadata xuất bản, độ tươi (freshness) và phân biệt trạng thái dữ liệu rỗng."""
    reference_now = now or datetime.now(UTC)
    limitations: list[str] = [
        "Dữ liệu tổng hợp hiện chưa hiển thị chi tiết trạng thái kiểm duyệt từng bản ghi; "
        "cần đối chiếu thêm trước khi kết luận mức độ bao phủ 100%."
    ]
    if not spec.cross_scope_aggregation_allowed:
        limitations.append(spec.cross_scope_restriction_note)

    # Phân biệt rõ: chưa có dữ liệu xuất bản nào (NO_PUBLISHED_DATA) vs có dữ liệu nhưng lọc không khớp (NO_MATCHING_DATA)
    if not rows:
        if not has_any_published_in_domain:
            return PublicationValidationResult(
                status=PublicationGateStatus.NO_PUBLISHED_DATA,
                valid_rows=(),
                freshness_warning=False,
                limitations=tuple(limitations),
            )
        return PublicationValidationResult(
            status=PublicationGateStatus.NO_MATCHING_DATA,
            valid_rows=(),
            freshness_warning=False,
            limitations=tuple(limitations),
        )

    valid_rows: list[dict[str, Any]] = []
    stale_detected = False
    max_age = timedelta(hours=spec.max_staleness_hours)

    # Kiểm tra từng dòng phải đủ 7 trường metadata xuất bản và không bị quá hạn freshness
    for row in rows:
        missing = [
            field
            for field in REQUIRED_PUBLICATION_FIELDS
            if row.get(field) is None or row.get(field) == ""
        ]
        if missing:
            limitations.append(
                f"Loại bỏ bản ghi thiếu metadata xuất bản bắt buộc: {', '.join(missing)}."
            )
            continue

        published_at = _parse_utc(row["finished_at"])
        if published_at is None:
            limitations.append("Loại bỏ bản ghi có trường finished_at không hợp lệ.")
            continue

        if reference_now - published_at > max_age:
            stale_detected = True

        valid_rows.append(row)

    if not valid_rows:
        return PublicationValidationResult(
            status=PublicationGateStatus.NO_PUBLISHED_DATA,
            valid_rows=(),
            freshness_warning=False,
            limitations=tuple(limitations),
        )

    if stale_detected:
        limitations.append(f"Dữ liệu Gold vượt quá ngưỡng tươi mới {spec.max_staleness_hours} giờ.")
        return PublicationValidationResult(
            status=PublicationGateStatus.STALE_DATA,
            valid_rows=tuple(valid_rows),
            freshness_warning=True,
            limitations=tuple(limitations),
        )

    return PublicationValidationResult(
        status=PublicationGateStatus.AVAILABLE,
        valid_rows=tuple(valid_rows),
        freshness_warning=False,
        limitations=tuple(limitations),
    )
