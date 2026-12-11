"""Câu trả lời xã giao cho chế độ dự phòng (không có LLM): chào hỏi, cảm ơn, giới thiệu khả năng."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.roles import RoleCode

if TYPE_CHECKING:
    from app.modules.ai.access import AIAuthContext

_ROLE_CAPABILITIES: tuple[tuple[frozenset[RoleCode], str, tuple[str, ...]], ...] = (
    (
        frozenset({RoleCode.ACADEMIC_MANAGER}),
        "xem quy mô đào tạo, kết quả học tập theo học phần và gợi ý học phần cần ưu tiên rà soát",
        (
            "Học phần nào cần ưu tiên rà soát?",
            "Hiện có bao nhiêu sinh viên?",
            "Vì sao học phần HP-CNTT-101 có nhiều sinh viên không đạt?",
        ),
    ),
    (
        frozenset({RoleCode.ADMISSIONS_MANAGER}),
        "xem tình hình hồ sơ tuyển sinh và các điểm cần rà soát",
        (
            "Tình hình hồ sơ tuyển sinh hiện nay thế nào?",
            "Có điểm nào cần rà soát trong tuyển sinh?",
        ),
    ),
    (
        frozenset({RoleCode.HR_MANAGER}),
        "xem cơ cấu nhân sự, giảng viên và phân công công tác",
        ("Cơ cấu nhân sự hiện nay thế nào?", "Có điểm nào cần rà soát về nhân sự?"),
    ),
    (
        frozenset({RoleCode.VIEWER}),
        "xem tổng quan Đào tạo, Tuyển sinh và Nhân sự toàn trường",
        ("Tình hình chung của trường hiện nay thế nào?", "Lĩnh vực nào cần chú ý?"),
    ),
    (
        frozenset({RoleCode.DATA_ADMIN}),
        "theo dõi chất lượng dữ liệu, dữ liệu bị cách ly và tình trạng công bố",
        ("Bộ dữ liệu nào đang có vấn đề chất lượng?", "Dữ liệu nào chưa được công bố?"),
    ),
    (
        frozenset({RoleCode.ADMIN}),
        "theo dõi tình trạng xử lý dữ liệu và các tác vụ lỗi",
        ("Hệ thống xử lý dữ liệu có ổn không?", "Có tác vụ nào đang lỗi?"),
    ),
    (
        frozenset({RoleCode.ACADEMIC_STAFF, RoleCode.ADMISSIONS_STAFF, RoleCode.HR_STAFF}),
        "kiểm tra dữ liệu bạn đã nạp và các lỗi cần sửa",
        ("Dữ liệu mình nạp có lỗi gì không?", "File nào cần sửa lại?"),
    ),
)


def _capabilities(auth: AIAuthContext) -> tuple[list[str], list[str]]:
    abilities: list[str] = []
    examples: list[str] = []
    for roles, ability, samples in _ROLE_CAPABILITIES:
        if auth.roles & roles:
            abilities.append(ability)
            examples.extend(samples)
    return abilities, examples[:3]


def build_small_talk_answer(kind: str, auth: AIAuthContext) -> str:
    """Trả lời lời chào / cảm ơn / tạm biệt bằng giọng trò chuyện, kèm gợi ý câu hỏi theo vai trò."""
    if kind == "thanks":
        return "Không có gì ạ! Bạn cần xem thêm số liệu nào thì cứ hỏi mình nhé."
    if kind == "bye":
        return "Tạm biệt bạn! Khi cần tra cứu số liệu, bạn cứ quay lại hỏi mình nhé."
    abilities, examples = _capabilities(auth)
    answer = "Chào bạn! Mình là trợ lý UniLake AI."
    if abilities:
        answer += " Mình có thể giúp bạn " + "; ".join(abilities) + "."
    if examples:
        answer += "\n\nBạn có thể thử hỏi:\n" + "\n".join(f"- {q}" for q in examples)
    return answer


def build_unclear_question_answer(auth: AIAuthContext) -> str:
    """Câu chưa rõ ý ở chế độ dự phòng: hỏi lại thay vì tự chạy một phân tích không liên quan."""
    _, examples = _capabilities(auth)
    answer = "Mình chưa rõ bạn muốn xem số liệu nào. Bạn nói cụ thể hơn giúp mình nhé"
    if examples:
        answer += ", ví dụ:\n" + "\n".join(f"- {q}" for q in examples)
    else:
        answer += "."
    return answer
