"""Tổng hợp phản hồi chuẩn `AIChatResponse` và câu trả lời xác định (Deterministic Fallback)."""

from __future__ import annotations

from typing import Any

from app.core.roles import RoleCode
from app.modules.ai.decision_engine.decision_card import render_card_answer
from app.modules.ai.orchestration.business_translator import build_presentation_policy
from app.modules.ai.orchestration.intent_classifier import ChatIntent
from app.modules.ai.schemas import AIChatResponse, AnalyticsQueryResponse


def build_deterministic_answer(
    tool_results: list[tuple[str, AnalyticsQueryResponse]],
) -> str:
    """Tạo câu trả lời tiếng Việt tự nhiên, thân thiện (non-tech) từ kết quả phân tích."""
    if not tool_results:
        return "Hiện chưa có dữ liệu phù hợp trong phạm vi quản lý của bạn để trả lời câu hỏi này."

    card = latest_decision_card(tool_results)
    if card is not None:
        return render_card_answer(card)

    parts: list[str] = []
    for _tool_name, resp in tool_results:
        if not resp.data:
            parts.append("Hiện chưa có dữ liệu phù hợp cho nội dung bạn yêu cầu.")
            continue
        first = resp.data[0]
        if "finding" in first:
            findings = [str(item["finding"]) for item in resp.data[:3] if item.get("finding")]
            parts.append(" ".join(findings))
        else:
            parts.append(
                f"Hệ thống đã tổng hợp được {len(resp.data)} nhóm dữ liệu phù hợp trong phạm vi quản lý của bạn."
            )
    return "\n".join(parts)


def latest_decision_card(
    tool_results: list[tuple[str, AnalyticsQueryResponse]],
) -> Any | None:
    """Thẻ quyết định của công cụ hỗ trợ quyết định chạy sau cùng (nếu có)."""
    for _tool_name, resp in reversed(tool_results):
        if resp.decision_card is not None:
            return resp.decision_card
    return None


def assemble_chat_response(
    *,
    request_id: str,
    status: str,
    answer: str,
    intent: ChatIntent,
    tool_results: list[tuple[str, AnalyticsQueryResponse]],
    provider: str,
    model: str,
    fallback_used: bool,
    extra_limitations: list[str] | None = None,
    clarification: Any | None = None,
    roles: frozenset[RoleCode] | set[RoleCode] | None = None,
    extra_findings: list[str] | None = None,
    extra_recommendations: list[dict[str, Any]] | None = None,
) -> AIChatResponse:
    domain_results: list[dict[str, Any]] = []
    findings: list[str] = list(extra_findings or [])
    recommendations: list[dict[str, Any]] = list(extra_recommendations or [])
    all_evidence: list[Any] = []
    limitations: list[str] = list(extra_limitations or [])
    executed_tools: list[str] = []

    latest_decision_support = None
    for tool_name, resp in tool_results:
        executed_tools.append(tool_name)
        domain_results.append(
            {"tool_name": tool_name, "status": resp.status.value, "data": resp.data}
        )
        all_evidence.extend(resp.evidence)
        if resp.decision_support is not None:
            latest_decision_support = resp.decision_support
        for lim in resp.limitations:
            if lim not in limitations:
                limitations.append(lim)
        for item in resp.data:
            if isinstance(item, dict) and "finding" in item and "recommended_actions" in item:
                findings.append(str(item["finding"]))
                recommendations.append(item)

    total_rows = sum(len(resp.data) for _, resp in tool_results)
    decision_card = latest_decision_card(tool_results)
    presentation_policy = build_presentation_policy(
        intent=intent,
        roles=roles or frozenset(),
        has_decision_support=latest_decision_support is not None,
        data_row_count=total_rows,
    )
    presentation_policy.show_decision_card = decision_card is not None
    if decision_card is not None:
        requires_review = decision_card.requires_human_review
    else:
        # Không có kết quả nào thì không có gì để con người rà soát.
        requires_review = total_rows > 0

    return AIChatResponse(
        request_id=request_id,
        status=status,
        answer=answer,
        intent=intent.value,
        domain_results=domain_results,
        findings=findings,
        recommendations=recommendations,
        evidence=all_evidence,
        limitations=limitations,
        executed_tools=executed_tools,
        requires_human_review=requires_review,
        provider=provider,
        model=model,
        fallback_used=fallback_used,
        decision=decision_card,
        decision_support=latest_decision_support,
        clarification=clarification,
        presentation=presentation_policy.model_dump(),
    )
