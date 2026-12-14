"""Kiểm định tính có căn cứ của câu trả lời LLM (Evidence Grounding Validator).

Phát hiện các con số bịa đặt (fabricated numerical claims) không xuất hiện trong kết quả tool.
"""

from __future__ import annotations

import json
import re
from typing import Any

# Dấu thập phân có thể là "." hoặc "," kiểu Việt Nam ("38,5%"); dấu phẩy chỉ được coi là thập phân
# khi theo sau là 1-2 chữ số, để không nhầm với dấu phân cách hàng nghìn kiểu Anh ("1,234").
_DECIMAL = r"\d+(?:\.\d+|,\d{1,2}(?!\d))?"
_NUMBER_RE = re.compile(rf"\b{_DECIMAL}%?\b")
# Số thứ tự đầu dòng của danh sách markdown ("1. ", "**2)** ", "3/ ") không phải số liệu.
_LIST_MARKER_RE = re.compile(r"(?m)^[ \t>*_#-]*\d{1,2}[.)/](?=[\s*_])")


def extract_numbers(text: str) -> set[str]:
    """Trích xuất tập các giá trị số chuẩn hóa từ văn bản."""
    nums: set[str] = set()
    for match in _NUMBER_RE.findall(text):
        cleaned = match.rstrip("%").replace(",", ".")
        try:
            val = float(cleaned)
            nums.add(f"{val:g}")
        except ValueError:
            continue
    return nums


_ANY_NUMBER_RE = re.compile(_DECIMAL)


def _numbers_anywhere(text: str) -> set[str]:
    """Mọi dãy số kể cả nằm trong mã (vd 'HK1-2026' -> 1, 2026)."""
    nums = {f"{float(m.replace(',', '.')):g}" for m in _ANY_NUMBER_RE.findall(text)}
    # Số đã làm tròn 1 chữ số thập phân (38.46 -> 38.5) cũng có căn cứ.
    nums |= {f"{round(float(n), 1):g}" for n in nums}
    return nums


def validate_grounded_answer(
    answer: str,
    tool_outputs: list[dict[str, Any]],
    *,
    conversation_text: str = "",
) -> tuple[bool, list[str]]:
    """Xác minh mọi con số trong câu trả lời LLM đều có mặt trong kết quả tool đã thực thi.

    `conversation_text`: câu hỏi, lịch sử và ngữ cảnh hệ thống; số đã có ở đó (năm học, mã học kỳ)
    được coi là có căn cứ.
    """
    answer_nums = extract_numbers(_LIST_MARKER_RE.sub("", answer))
    if not answer_nums:
        return True, []

    grounded_nums = _numbers_anywhere(conversation_text)
    if tool_outputs:
        grounded_nums |= _numbers_anywhere(
            json.dumps(tool_outputs, ensure_ascii=False, default=str)
        )
    if not grounded_nums:
        return False, sorted(answer_nums)
    ungrounded = sorted(answer_nums - grounded_nums)
    return len(ungrounded) == 0, ungrounded
