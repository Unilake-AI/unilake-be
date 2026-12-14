"""Ngưỡng nghiệp vụ đào tạo dùng chung cho trang tổng quan và trợ lý AI.

Đặt ở một chỗ để biểu đồ, cảnh báo và kết luận của AI luôn dùng cùng một mốc.
Các ngưỡng đang ở mức thử nghiệm, chưa phải quy định chính thức.
"""

from __future__ import annotations

FAILURE_RATE_ALERT_PCT = 25.0  # Tỷ lệ không đạt từ mức này trở lên: cần rà soát học phần
GRADE_COMPLETION_TARGET_PCT = 90.0  # Tiến độ nhập điểm dưới mức này: cần đôn đốc
CLASS_LOW_FILL_PCT = (
    50.0  # Lớp học phần lấp dưới mức này so với sức chứa: lớp vắng, cân nhắc gộp/hủy
)
CLASS_FULL_FILL_PCT = 90.0  # Từ mức này đến 100%: lớp vừa đủ; trên 100%: vượt sức chứa
