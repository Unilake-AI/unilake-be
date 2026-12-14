"""Phân loại ý định câu hỏi tiếng Việt (Intent Classifier) xác định."""

from __future__ import annotations

import re
from enum import StrEnum


class ChatIntent(StrEnum):
    DESCRIPTIVE_ANALYTICS = "DESCRIPTIVE_ANALYTICS"
    COMPARATIVE_ANALYTICS = "COMPARATIVE_ANALYTICS"
    DIAGNOSTIC_ANALYTICS = "DIAGNOSTIC_ANALYTICS"
    PRESCRIPTIVE_ANALYTICS = "PRESCRIPTIVE_ANALYTICS"
    WHAT_IF_ANALYSIS = "WHAT_IF_ANALYSIS"
    BUSINESS_ANALYTICS = "BUSINESS_ANALYTICS"
    DECISION_SUPPORT = "DECISION_SUPPORT"
    GOVERNANCE_ANALYSIS = "GOVERNANCE_ANALYSIS"
    SYSTEM_MONITORING = "SYSTEM_MONITORING"
    CLARIFICATION_NEEDED = "CLARIFICATION_NEEDED"
    GENERAL_CONVERSATION = "GENERAL_CONVERSATION"


_DIAGNOSTIC_KW = re.compile(
    r"(?i)(vì sao|tại sao|nguyên nhân|yếu tố nào liên quan|lý do|tăng đột biến|giảm mạnh|chẩn đoán)"
)
_DECISION_KW = re.compile(
    r"(?i)(đề xuất|khuyến nghị|ưu tiên|rà soát|rủi ro|xếp hạng|nên làm gì|cần chú ý)"
)
_GOVERNANCE_KW = re.compile(
    r"(?i)(quarantine|cách ly|chất lượng dữ liệu|data quality|lineage|nguồn gốc|xuất bản|publish|block)"
)
_SYSTEM_KW = re.compile(
    r"(?i)(worker|heartbeat|pipeline|job lỗi|failed job|hệ thống|hàng đợi|timeout)"
)
_COURSE_PERF_KW = re.compile(r"(?i)(học phần|môn học|tỷ lệ trượt|tỷ lệ đạt|rớt môn|nhập điểm)")
_YEAR_OR_SEM_RE = re.compile(r"(?i)(20\d{2}|hk\s*[123]|học kỳ)")


_ACADEMIC_YEAR_RE = re.compile(r"\b(20\d{2}-20\d{2})\b")
_SEMESTER_CODE_RE = re.compile(r"\b(20\d{2}-HK[123]|HK[123]-20\d{2}(?:-20\d{2})?)\b", re.IGNORECASE)
# Mã học phần dạng CS101 hoặc HP-CNTT-101.
_COURSE_CODE_RE = re.compile(r"\b((?:[A-Z]{2,6}-)?[A-Z]{2,6}-?\d{2,4})\b")


_ACADEMIC_ENTITY_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"(?i)\bkhoa\b"), "import_academic_faculty_v2", "khoa"),
    (re.compile(r"(?i)\bngành\b"), "import_academic_major_v2", "ngành đào tạo"),
    (re.compile(r"(?i)\bchương trình\b"), "import_academic_program_v1", "chương trình đào tạo"),
    (re.compile(r"(?i)\bsinh viên\b"), "student", "sinh viên"),
    (re.compile(r"(?i)\blớp học phần\b|\blớp\b"), "class", "lớp học phần"),
    (re.compile(r"(?i)\bhọc kỳ\b"), "semester", "học kỳ"),
    (re.compile(r"(?i)\bhọc phần\b|\bmôn học\b"), "course", "học phần"),
)


def resolve_academic_entity(message: str) -> tuple[str | None, str | None]:
    """Ánh xạ thuật ngữ tiếng Việt sang entity thực tế trong `gold.academic_summary`."""
    for pattern, entity_key, label in _ACADEMIC_ENTITY_PATTERNS:
        if pattern.search(message):
            return entity_key, label
    return None, None


def extract_academic_entities(
    message: str,
    *,
    context_academic_year: str | None = None,
    context_semester_code: str | None = None,
    context_course_code: str | None = None,
) -> dict[str, str | None]:
    """Trích xuất năm học, mã học kỳ và mã học phần từ câu hỏi hoặc ngữ cảnh tiếp nối."""
    ay_match = _ACADEMIC_YEAR_RE.search(message)
    sem_match = _SEMESTER_CODE_RE.search(message)
    course_match = _COURSE_CODE_RE.search(message)
    return {
        "academic_year": ay_match.group(1) if ay_match else context_academic_year,
        "semester_code": sem_match.group(1).upper() if sem_match else context_semester_code,
        "course_code": course_match.group(1).upper() if course_match else context_course_code,
    }


_SMALL_TALK_RE = re.compile(
    r"(?i)(hi|hello|hey|alo|hế lô|chào|xin chào|chào bạn|chào ai|cảm ơn|cám ơn|cảm ơn bạn|thanks|"
    r"thank you|ok|oke|okay|tuyệt|tạm biệt|bye)( bạn| nhé| nha| ạ)?[\s!.,?~:)]*"
)
_HELP_RE = re.compile(
    r"(?i)(bạn là ai|bạn là gì|bạn làm được gì|bạn có thể (làm|giúp|hỗ trợ) (được )?gì|"
    r"giúp (tôi|mình|em) (được )?gì|hỗ trợ (được )?(những )?gì|hướng dẫn sử dụng|trợ giúp|help)"
)
_THANKS_RE = re.compile(r"(?i)(cảm ơn|cám ơn|thanks|thank you)")
_BYE_RE = re.compile(r"(?i)(tạm biệt|bye)")


def is_small_talk(message: str) -> bool:
    """Lời chào, cảm ơn, tạm biệt hoặc câu hỏi 'bạn làm được gì' (không cần tra số liệu)."""
    text = message.strip()
    return bool(_SMALL_TALK_RE.fullmatch(text) or (_HELP_RE.search(text) and len(text) <= 80))


def small_talk_kind(message: str) -> str:
    """Phân loại lời xã giao: thanks | bye | greeting (chào hỏi hoặc hỏi khả năng)."""
    if _THANKS_RE.search(message):
        return "thanks"
    if _BYE_RE.search(message):
        return "bye"
    return "greeting"


def looks_like_course_results(message: str) -> bool:
    """Câu hỏi về kết quả học tập theo học phần (điểm, đạt/trượt, nhập điểm)."""
    return bool(_COURSE_PERF_KW.search(message) or _RESULTS_KW.search(message))


_RESULTS_KW = re.compile(r"(?i)(điểm|kết quả học tập|đạt|trượt|rớt)")


def classify_intent(message: str) -> tuple[ChatIntent, str | None]:
    """Phân loại ý định câu hỏi tiếng Việt (Descriptive / Diagnostic / Prescriptive / Governance / System)."""
    text = message.strip()
    if is_small_talk(text):
        return ChatIntent.GENERAL_CONVERSATION, None
    if _SYSTEM_KW.search(text):
        return ChatIntent.SYSTEM_MONITORING, None
    if _GOVERNANCE_KW.search(text):
        return ChatIntent.GOVERNANCE_ANALYSIS, None
    if _DIAGNOSTIC_KW.search(text):
        return ChatIntent.DIAGNOSTIC_ANALYTICS, None
    if _DECISION_KW.search(text) or re.search(r"(?i)(cải thiện|vấn đề gì|giải pháp)", text):
        return ChatIntent.PRESCRIPTIVE_ANALYTICS, None
    if _COURSE_PERF_KW.search(text) and not _YEAR_OR_SEM_RE.search(text):
        return (
            ChatIntent.CLARIFICATION_NEEDED,
            "Vui lòng cung cấp thêm năm học (ví dụ: 2025-2026) và mã học kỳ (ví dụ: 2025-HK1) "
            "để hệ thống tra cứu chính xác kết quả học phần từ tầng Gold.",
        )
    return ChatIntent.DESCRIPTIVE_ANALYTICS, None
