"""Mốc "lâu chưa cập nhật" cho từng bộ dữ liệu, dùng ở trang Giám sát dữ liệu.

Dữ liệu danh mục (khoa, ngành, chương trình…) hiếm khi đổi nên được phép lâu hơn; dữ liệu
thay đổi trong kỳ (đăng ký, điểm, lớp…) cần cập nhật thường xuyên. Đây là mốc thử nghiệm,
chưa phải quy định chính thức của phòng ban.
"""

from __future__ import annotations

from datetime import UTC, datetime

DEFAULT_STALE_AFTER_DAYS = 30
REFERENCE_STALE_AFTER_DAYS = 180

STALE_AFTER_DAYS: dict[str, int] = {
    # Danh mục: đổi theo năm học hoặc theo đợt cập nhật chương trình
    "PDT_KHOA": REFERENCE_STALE_AFTER_DAYS,
    "PDT_NGANH_DAO_TAO": REFERENCE_STALE_AFTER_DAYS,
    "PDT_CHUONG_TRINH_DAO_TAO": REFERENCE_STALE_AFTER_DAYS,
    "PDT_KHUNG_CHUONG_TRINH": REFERENCE_STALE_AFTER_DAYS,
    "PDT_HOC_PHAN": REFERENCE_STALE_AFTER_DAYS,
    "PDT_HOC_KY": REFERENCE_STALE_AFTER_DAYS,
    # Còn lại (sinh viên, lớp, đăng ký, điểm, phân công…) dùng mốc mặc định
}


def stale_after_days(dataset_code: str) -> int:
    return STALE_AFTER_DAYS.get(dataset_code.upper(), DEFAULT_STALE_AFTER_DAYS)


def days_since(moment: datetime | None, now: datetime | None = None) -> int | None:
    if moment is None:
        return None
    now = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0, (now - moment).days)
