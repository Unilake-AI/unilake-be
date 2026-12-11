"""Giải thích bằng lời thường vì sao bước xử lý tự động hỏng, để nhân viên biết phải làm gì."""

from __future__ import annotations

from typing import Any

STAGE_LABELS = {
    "prepare": "chuẩn bị xử lý",
    "profile": "dựng cấu hình đọc tệp",
    "cleaning": "làm sạch và kiểm tra từng dòng",
    "publish": "lưu bản dữ liệu đã làm sạch",
}

# mã lỗi -> (lý do, việc cần làm, lỗi do hệ thống chứ không do tệp)
REASONS: dict[str, tuple[str, str, bool]] = {
    "AUTO_PIPELINE_INFRASTRUCTURE_TRANSIENT": (
        "Mất kết nối tạm thời tới kho lưu trữ hoặc cơ sở dữ liệu.",
        "Đợi vài phút rồi nạp lại tệp.",
        True,
    ),
    "AUTO_PIPELINE_STORAGE_INPUT_OR_ACCESS_ERROR": (
        "Hệ thống không đọc được tệp đã lưu trong kho.",
        "Nạp lại tệp; nếu vẫn lỗi, báo quản trị viên.",
        True,
    ),
    "AUTO_PIPELINE_SCHEMA_NOT_READY": (
        "Cơ sở dữ liệu chưa được cập nhật cho bộ dữ liệu này.",
        "Báo quản trị viên cập nhật cơ sở dữ liệu, sau đó nạp lại tệp.",
        True,
    ),
    "AUTO_PIPELINE_DATABASE_CONFIGURATION_INVALID": (
        "Cơ sở dữ liệu từ chối lưu dữ liệu (sai cấu hình hoặc thiếu quyền).",
        "Báo quản trị viên kiểm tra, sau đó nạp lại tệp.",
        True,
    ),
    "AUTO_PIPELINE_SILVER_HEAD_CHANGED": (
        "Có một lần nạp khác của cùng bộ dữ liệu chạy cùng lúc.",
        "Nạp lại tệp.",
        True,
    ),
    "AUTO_PIPELINE_DATA_OR_CONFIGURATION_INVALID": (
        "Tệp hoặc cấu hình bộ dữ liệu có giá trị hệ thống không xử lý được.",
        "Kiểm tra lại tệp; nếu tệp đúng, báo quản trị viên.",
        False,
    ),
}
UNKNOWN = (
    "Hệ thống gặp lỗi chưa xác định.",
    "Nạp lại tệp; nếu vẫn lỗi, báo quản trị viên.",
    True,
)
RECOVERED_ACTION = "Các lần nạp sau đó đã chạy bình thường, nạp lại tệp này là được."


def explain_failure(
    code: str | None,
    stage: str | None,
    *,
    similar_failures: int = 0,
    recovered: bool = False,
) -> dict[str, Any]:
    reason, action, system_fault = REASONS.get(code or "", UNKNOWN)
    if system_fault and recovered:
        action = RECOVERED_ACTION
    return {
        "stage": stage,
        "stage_label": STAGE_LABELS.get(stage or ""),
        "reason": reason,
        "action": action,
        "system_fault": system_fault,
        "similar_failures": similar_failures,
        "recovered": recovered,
    }
