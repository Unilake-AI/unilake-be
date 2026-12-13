"""Tổng hợp "Hoạt động nhập liệu" cho trưởng phòng.

Nhật ký nhập liệu thô có nhiều lần "Thất bại", nhưng phần lớn đã được sửa bằng một lần nhập thành
công sau đó. Module này trả lời câu hỏi trưởng phòng thật sự cần:
"Dữ liệu của từng bộ đã cập nhật chưa, và còn lần nhập lỗi nào đang treo không?"

Quy tắc:
- Lần nhập **thành công** là lần đã ghi vào hệ thống (trạng thái COMPLETED, hoặc NEEDS_FIX: đã ghi
  nhưng còn vài dòng cần sửa).
- Lần nhập **lỗi** (FAILED) được coi là **đã khắc phục** nếu sau đó cùng bộ dữ liệu có lần thành
  công. Chỉ lần lỗi chưa khắc phục mới đưa vào "Cần xử lý"; với mỗi bộ dữ liệu chỉ giữ lần lỗi mới
  nhất để danh sách không lặp.
- Bộ dữ liệu **lâu chưa nhập** khi chưa từng nhập thành công, hoặc lần thành công gần nhất đã quá
  mốc của bộ đó (cùng mốc với trang "Chất lượng dữ liệu").

Hàm ở đây là hàm thuần (không đọc cơ sở dữ liệu) để dễ kiểm thử.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from app.core.data_freshness import days_since, stale_after_days
from app.modules.manager.analytics_schemas import (
    IngestionDatasetStatus,
    IngestionFailureItem,
    IngestionSummaryResponse,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

WINDOW_DAYS = 7  # các con số "lượt nhập" tính trong chừng này ngày gần nhất
SUCCESS_STATUSES = frozenset({"COMPLETED", "NEEDS_FIX"})
FAILED_STATUS = "FAILED"

# Lý do lỗi viết cho trưởng phòng (không phải cho người nhập), kèm việc cần làm tiếp.
# Mã không có trong bảng dùng DEFAULT_ERROR.
ERROR_TEXTS: dict[str, tuple[str, str]] = {
    "IMPORT_FACULTY_REIMPORT_REQUIRED": (
        "Danh mục Khoa đã thay đổi sau khi tệp được tiếp nhận nên tệp không còn khớp.",
        "Nhân viên tạo lần nhập mới từ tệp này.",
    ),
    "AUTO_PIPELINE_PROCESSING_FAILED": (
        "Bước xử lý tự động bị lỗi giữa chừng.",
        "Báo quản trị viên kiểm tra, sau đó nhân viên nhập lại tệp.",
    ),
    "AUTO_PIPELINE_DATA_OR_CONFIGURATION_INVALID": (
        "Dữ liệu hoặc cấu hình xử lý tự động chưa hợp lệ.",
        "Nhân viên kiểm tra lại tệp nguồn; nếu tệp đúng thì báo quản trị viên.",
    ),
    "IMPORT_CONTRACT_NOT_REGISTERED": (
        "Hệ thống chưa hỗ trợ xử lý bộ dữ liệu này.",
        "Báo quản trị viên thiết lập bộ dữ liệu.",
    ),
    "IMPORT_COLUMN_REQUIRED": (
        "Tệp thiếu cột bắt buộc.",
        "Nhân viên bổ sung cột theo mẫu rồi nhập lại.",
    ),
    "IMPORT_REFERENCE_MISSING": (
        "Tệp có mã tham chiếu chưa có trong danh mục (ví dụ mã khoa, mã học phần).",
        "Nhập danh mục còn thiếu trước, rồi nhập lại tệp này.",
    ),
}
DEFAULT_ERROR = (
    "Tệp chưa xử lý được.",
    "Nhân viên mở lần nhập này để xem chi tiết lỗi và nhập lại.",
)


def explain_error(code: str | None) -> tuple[str, str]:
    """(lý do, việc cần làm) cho một mã lỗi."""
    return ERROR_TEXTS.get(code or "", DEFAULT_ERROR)


# Cùng các mã lỗi trên nhưng viết cho chính nhân viên nhập liệu (trang Tổng quan của nhân viên).
STAFF_ACTIONS: dict[str, str] = {
    "IMPORT_FACULTY_REIMPORT_REQUIRED": "Danh mục Khoa vừa đổi; tải lại tệp này ở trang Nạp dữ liệu.",
    "AUTO_PIPELINE_PROCESSING_FAILED": "Báo quản trị viên kiểm tra, sau đó nạp lại tệp.",
    "AUTO_PIPELINE_DATA_OR_CONFIGURATION_INVALID": (
        "Kiểm tra lại tệp nguồn; nếu tệp đúng thì báo quản trị viên."
    ),
    "IMPORT_CONTRACT_NOT_REGISTERED": "Báo quản trị viên thiết lập bộ dữ liệu này.",
    "IMPORT_COLUMN_REQUIRED": "Bổ sung cột còn thiếu theo mẫu rồi nạp lại.",
    "IMPORT_REFERENCE_MISSING": "Nạp danh mục còn thiếu trước, rồi nạp lại tệp này.",
}
DEFAULT_STAFF_ACTION = "Mở lần nạp này để xem chi tiết lỗi, sửa tệp rồi nạp lại."


def staff_action(code: str | None) -> str:
    """Việc nhân viên cần làm với một lần nạp lỗi."""
    return STAFF_ACTIONS.get(code or "", DEFAULT_STAFF_ACTION)


@dataclass(frozen=True)
class Attempt:
    """Một lần nhập tệp, đã rút gọn từ nhật ký pipeline."""

    job_id: int
    file_name: str
    dataset_id: int
    dataset_name: str
    uploaded_by: str | None
    uploaded_at: datetime | None
    status: str
    error_code: str | None
    synced_records: int | None


@dataclass(frozen=True)
class DatasetRef:
    dataset_id: int
    dataset_code: str
    dataset_name: str


def as_utc(moment: datetime | None) -> datetime | None:
    """DB lưu giờ UTC không kèm múi giờ; gắn UTC để so sánh được với giờ hiện tại."""
    if moment is None or moment.tzinfo is not None:
        return moment
    return moment.replace(tzinfo=UTC)


def _at(a: Attempt) -> datetime:
    return as_utc(a.uploaded_at) or datetime.min.replace(tzinfo=UTC)


def last_success_by_dataset(attempts: Sequence[Attempt]) -> dict[int, Attempt]:
    """Lần nhập thành công gần nhất của từng bộ dữ liệu."""
    result: dict[int, Attempt] = {}
    for a in attempts:
        if a.status in SUCCESS_STATUSES:
            best = result.get(a.dataset_id)
            if best is None or _at(a) > _at(best):
                result[a.dataset_id] = a
    return result


def resolved_at(attempt: Attempt, last_success: dict[int, Attempt]) -> datetime | None:
    """Thời điểm lần nhập lỗi được khắc phục (lần thành công sau nó); None nếu chưa."""
    if attempt.status != FAILED_STATUS:
        return None
    ok = last_success.get(attempt.dataset_id)
    return ok.uploaded_at if ok and _at(ok) > _at(attempt) else None


def _fmt_day(moment: datetime | None) -> str:
    return moment.strftime("%d/%m") if moment else "—"


def _others(rest: Sequence[IngestionFailureItem]) -> str:
    """Câu phụ nêu tên các bộ khác cũng đang lỗi (tối đa 2 tên)."""
    if not rest:
        return ""
    names = ", ".join(f.dataset_name for f in rest[:2])
    more = f" và {len(rest) - 2} bộ khác" if len(rest) > 2 else ""
    return f" {names}{more} cũng đang lỗi."


def build_summary(
    attempts: Sequence[Attempt],
    datasets: Sequence[DatasetRef],
    *,
    now: datetime | None = None,
) -> IngestionSummaryResponse:
    now = now or datetime.now(UTC)
    since = now - timedelta(days=WINDOW_DAYS)
    last_success = last_success_by_dataset(attempts)

    # --- Lỗi chưa khắc phục: mỗi bộ dữ liệu giữ lần lỗi mới nhất -------------------------------
    open_by_dataset: dict[int, Attempt] = {}
    for a in attempts:
        if a.status == FAILED_STATUS and resolved_at(a, last_success) is None:
            cur = open_by_dataset.get(a.dataset_id)
            if cur is None or _at(a) > _at(cur):
                open_by_dataset[a.dataset_id] = a
    open_failures = []
    for a in sorted(open_by_dataset.values(), key=_at, reverse=True):
        text, action = explain_error(a.error_code)
        ok = last_success.get(a.dataset_id)
        open_failures.append(
            IngestionFailureItem(
                job_id=a.job_id,
                file_name=a.file_name,
                dataset_id=a.dataset_id,
                dataset_name=a.dataset_name,
                uploaded_by=a.uploaded_by,
                uploaded_at=a.uploaded_at,
                error_code=a.error_code,
                error_text=text,
                action=action,
                fallback_at=ok.uploaded_at if ok else None,
            )
        )

    # --- Tình trạng từng bộ dữ liệu -------------------------------------------------------------
    latest: dict[int, Attempt] = {}
    for a in attempts:
        cur = latest.get(a.dataset_id)
        if cur is None or _at(a) > _at(cur):
            latest[a.dataset_id] = a
    rows = []
    for ref in datasets:
        ok = last_success.get(ref.dataset_id)
        last = latest.get(ref.dataset_id)
        limit = stale_after_days(ref.dataset_code)
        age = days_since(ok.uploaded_at if ok else None, now)
        rows.append(
            IngestionDatasetStatus(
                dataset_id=ref.dataset_id,
                dataset_name=ref.dataset_name,
                last_success_at=ok.uploaded_at if ok else None,
                last_success_file=ok.file_name if ok else None,
                last_success_by=ok.uploaded_by if ok else None,
                last_success_rows=ok.synced_records if ok else None,
                latest_attempt_at=last.uploaded_at if last else None,
                latest_status=last.status if last else None,
                has_open_failure=ref.dataset_id in open_by_dataset,
                stale_after_days=limit,
                days_since_success=age,
                is_stale=age is None or age > limit,
            )
        )
    # Bộ có lỗi treo trước, rồi bộ lâu chưa nhập, rồi theo tên.
    rows.sort(key=lambda r: (not r.has_open_failure, not r.is_stale, r.dataset_name))

    recent = [a for a in attempts if a.uploaded_at and _at(a) >= since]
    succeeded = sum(1 for a in recent if a.status in SUCCESS_STATUSES)
    failed = sum(1 for a in recent if a.status == FAILED_STATUS)
    # Bộ chưa từng nhập thành công không phải "lâu chưa cập nhật": nói riêng để không mâu thuẫn.
    never = [r for r in rows if r.last_success_at is None and not r.has_open_failure]
    stale = [r for r in rows if r.is_stale and r.last_success_at is not None]

    # --- Kết luận ---------------------------------------------------------------------------------
    healthy = len(rows) - len(open_failures)
    conclusion = []
    if open_failures:
        first = open_failures[0]
        fallback = (
            f"hệ thống vẫn dùng dữ liệu ngày {_fmt_day(first.fallback_at)}"
            if first.fallback_at
            else "bộ này chưa có dữ liệu nào trong hệ thống"
        )
        conclusion.append(
            f"{healthy}/{len(rows)} bộ dữ liệu nhập thành công ở lần gần nhất; "
            f"{first.dataset_name} nhập lỗi ngày {_fmt_day(first.uploaded_at)}, {fallback}."
            + _others(open_failures[1:])
        )
    elif never:
        names = ", ".join(r.dataset_name for r in never[:3])
        more = f" và {len(never) - 3} bộ khác" if len(never) > 3 else ""
        conclusion.append(
            f"{len(rows) - len(never)}/{len(rows)} bộ dữ liệu đã nhập thành công; "
            f"{names}{more} chưa từng được nhập."
        )
    else:
        conclusion.append(f"Cả {len(rows)} bộ dữ liệu đều nhập thành công ở lần gần nhất.")
    resolved_recent = sum(
        1 for a in recent if a.status == FAILED_STATUS and resolved_at(a, last_success)
    )
    if recent:
        line = f"{WINDOW_DAYS} ngày qua có {len(recent)} lượt nhập, {succeeded} lượt thành công"
        if failed:
            line += f", {failed} lượt lỗi ({resolved_recent} lượt đã được sửa bằng lần nhập sau)"
        conclusion.append(line + ".")
    else:
        conclusion.append(f"{WINDOW_DAYS} ngày qua không có lượt nhập nào.")
    if stale:
        names = ", ".join(r.dataset_name for r in stale[:3])
        more = f" và {len(stale) - 3} bộ khác" if len(stale) > 3 else ""
        conclusion.append(f"{len(stale)} bộ lâu chưa được cập nhật: {names}{more}.")

    return IngestionSummaryResponse(
        window_days=WINDOW_DAYS,
        uploads_recent=len(recent),
        succeeded_recent=succeeded,
        failed_recent=failed,
        uploaders_recent=len({a.uploaded_by for a in recent if a.uploaded_by}),
        open_failures=open_failures,
        datasets=rows,
        conclusion=conclusion,
    )
