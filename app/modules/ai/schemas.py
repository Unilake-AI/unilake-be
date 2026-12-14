"""Schema Request và Response cho các endpoint AI Gold-only Analytics & Context."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.ai.decision_engine.decision_card import DecisionCard
from app.modules.ai.decision_engine.schemas import DecisionSupportResult
from app.modules.ai.gold_access.evidence import EvidenceItem
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus
from app.modules.ai.governance_access.evidence import GovernanceEvidenceItem


class AnalyticsQueryRequest(BaseModel):
    """Request gọi Analytics Tool (extra='forbid' chặn mọi tham số lạ như sql/role/domain)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tool_name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)


class AnalyticsQueryResponse(BaseModel):
    """Response chuẩn luôn kèm trạng thái PublicationGate, bằng chứng (Gold hoặc Governance) và giới hạn."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    status: PublicationGateStatus
    data: list[dict[str, Any]]
    evidence: list[EvidenceItem | GovernanceEvidenceItem]
    limitations: list[str]
    decision_support: DecisionSupportResult | None = None
    decision_card: DecisionCard | None = None


class AIContextResponse(BaseModel):
    """Response của GET /api/v1/ai/context (chỉ trả scope cần thiết cho Frontend, không lộ thông tin nhạy cảm)."""

    model_config = ConfigDict(extra="forbid")

    roles: list[str]
    allowed_domains: list[str]
    allowed_capabilities: list[str]
    allowed_tools: list[str]
    allowed_data_sources: list[str]
    tool_availability: dict[str, str]


class ChatFollowUpContext(BaseModel):
    """Ngữ cảnh giới hạn cho câu hỏi tiếp nối (luôn được Backend kiểm tra lại quyền)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    academic_year: str | None = Field(default=None, max_length=30)
    semester_code: str | None = Field(default=None, max_length=50)
    course_code: str | None = Field(default=None, max_length=50)


class ClarificationContext(BaseModel):
    """Thông tin làm rõ có cấu trúc khi thiếu tham số nghiệp vụ hoặc chưa có dữ liệu Gold."""

    model_config = ConfigDict(extra="forbid")

    missing_fields: list[str] = Field(default_factory=list)
    available_options: list[dict[str, Any]] = Field(default_factory=list)
    suggested_question: str | None = None
    authorized_context: dict[str, Any] = Field(default_factory=dict)


MAX_CHAT_HISTORY_TURNS = 20


class ChatTurn(BaseModel):
    """Một lượt hội thoại trước đó do Frontend gửi lại.

    Chỉ dùng làm ngữ cảnh trò chuyện; quyền truy cập và số liệu luôn được Backend kiểm tra lại,
    không bao giờ tin vào nội dung lịch sử.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class AIChatRequest(BaseModel):
    """Request cho POST /api/v1/ai/chat (extra='forbid' chặn role/sql/weights override)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=2000)
    context: ChatFollowUpContext | None = None
    history: list[ChatTurn] = Field(default_factory=list, max_length=MAX_CHAT_HISTORY_TURNS)


class AIChatResponse(BaseModel):
    """Response chuẩn cho Unified AI Chat có Evidence Grounding."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    status: str  # OK | NEEDS_CLARIFICATION | INSUFFICIENT_DATA | DETERMINISTIC_FALLBACK
    answer: str
    intent: str
    domain_results: list[dict[str, Any]]
    findings: list[str]
    recommendations: list[dict[str, Any]]
    evidence: list[EvidenceItem | GovernanceEvidenceItem]
    limitations: list[str]
    executed_tools: list[str]
    requires_human_review: bool = True
    provider: str
    model: str
    fallback_used: bool = False
    # Thẻ quyết định gọn hiển thị mặc định; `decision_support` là chi tiết đầy đủ để đối chiếu.
    decision: DecisionCard | None = None
    decision_support: DecisionSupportResult | None = None
    clarification: ClarificationContext | None = None
    presentation: dict[str, Any] | None = None
