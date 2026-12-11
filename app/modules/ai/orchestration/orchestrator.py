"""Unified LLM Orchestrator cho `POST /api/v1/ai/chat` (Phase 6.3).

Luồng 13 bước có giới hạn vòng lặp (MAX_ROUNDS=3), kiểm tra privacy ở mọi vòng,
recheck authorization trước mỗi tool call, và kiểm định Evidence Grounding.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access import AIAuthContext
from app.modules.ai.gold_access.connection import ai_gold_readonly_session
from app.modules.ai.gold_access.repository import (
    has_published_academic_results,
    list_published_academic_periods,
)
from app.modules.ai.orchestration.business_translator import (
    build_descriptive_insights,
    translate_descriptive_count_answer,
)
from app.modules.ai.orchestration.context_builder import (
    build_authorized_tool_schemas,
    select_conversational_system_prompt,
)
from app.modules.ai.decision_engine.decision_card import (
    answer_contradicts_card,
    render_card_answer,
)
from app.modules.ai.orchestration.evidence_validator import validate_grounded_answer
from app.modules.ai.orchestration.intent_classifier import (
    ChatIntent,
    classify_intent,
    extract_academic_entities,
    looks_like_course_results,
    resolve_academic_entity,
    small_talk_kind,
)
from app.modules.ai.orchestration.small_talk import (
    build_small_talk_answer,
    build_unclear_question_answer,
)
from app.modules.ai.orchestration.response_builder import (
    assemble_chat_response,
    build_deterministic_answer,
    latest_decision_card,
)
from app.modules.ai.orchestration.tool_router import execute_routed_tool_calls
from app.modules.ai.providers.llm_provider import (
    CloudLLMGateway,
    OutboundDataClassification,
)
from app.modules.ai.schemas import (
    AIChatRequest,
    AIChatResponse,
    AnalyticsQueryRequest,
    AnalyticsQueryResponse,
    ClarificationContext,
)
from app.modules.ai.service import execute_analytics_tool

MAX_ORCHESTRATION_ROUNDS = 4


def _card_for_llm(card: Any) -> dict[str, Any]:
    """Phần thẻ quyết định gửi cho LLM: kết luận, căn cứ, phương án, độ tin cậy, bước tiếp theo."""
    dumped: dict[str, Any] = card.model_dump(
        mode="json",
        include={
            "verdict",
            "verdict_label",
            "headline",
            "key_facts",
            "options",
            "confidence",
            "next_steps",
            "watch_metric",
        },
    )
    return dumped


logger = logging.getLogger(__name__)


async def _run_deterministic_decision_chat(
    *,
    auth: AIAuthContext,
    payload: AIChatRequest,
    intent: ChatIntent,
    request_id: str,
    session: AsyncSession | None = None,
) -> AIChatResponse:
    """Thực thi trực tiếp Decision/Diagnostic Engine cho câu hỏi tiếng Việt (không phụ thuộc Cloud LLM)."""
    if intent == ChatIntent.GENERAL_CONVERSATION:
        return _plain_chat_response(
            request_id=request_id,
            intent=intent,
            answer=build_small_talk_answer(small_talk_kind(payload.message), auth),
        )
    ctx = payload.context
    entities = extract_academic_entities(
        payload.message,
        context_academic_year=ctx.academic_year if ctx else None,
        context_semester_code=ctx.semester_code if ctx else None,
        context_course_code=ctx.course_code if ctx else None,
    )
    extra_notes: list[str] = []

    # Chọn tool phù hợp theo role & intent đã xác thực
    tool_name: str | None = None
    tool_args: dict[str, Any] = {}

    if RoleCode.ADMIN in auth.roles and intent == ChatIntent.SYSTEM_MONITORING:
        tool_name = "recommend_system_review"
    elif RoleCode.DATA_ADMIN in auth.roles:
        tool_name = "recommend_dataset_review"
    elif auth.roles & {RoleCode.ACADEMIC_STAFF, RoleCode.ADMISSIONS_STAFF, RoleCode.HR_STAFF}:
        tool_name = "recommend_staff_data_review"
    elif RoleCode.ADMISSIONS_MANAGER in auth.roles:
        tool_name = "recommend_admissions_review"
    elif RoleCode.HR_MANAGER in auth.roles:
        tool_name = "recommend_hr_review"
    elif RoleCode.ACADEMIC_MANAGER in auth.roles or RoleCode.VIEWER in auth.roles:
        resolved_entity, entity_label = resolve_academic_entity(payload.message)

        # 1. Câu hỏi thống kê/đếm mô tả (vd: "Hiện tại có bao nhiêu khoa?", "Có bao nhiêu sinh viên?")
        # -> Dùng get_academic_entity_counts trên gold.academic_summary, KHÔNG dùng gold.course_performance!
        if intent == ChatIntent.DESCRIPTIVE_ANALYTICS and resolved_entity is not None:
            tool_name = "get_academic_entity_counts"
            tool_args = {"entity": resolved_entity}
            resp = await execute_analytics_tool(
                session,
                auth,
                AnalyticsQueryRequest(tool_name=tool_name, arguments=tool_args),
                request_id=request_id,
            )
            if not resp.data:
                answer = f"Hiện chưa có dữ liệu về {entity_label} được công bố trong phạm vi quản lý của bạn."
                return assemble_chat_response(
                    request_id=request_id,
                    status="INSUFFICIENT_DATA",
                    answer=answer,
                    intent=intent,
                    tool_results=[(tool_name, resp)],
                    provider="deterministic",
                    model="decision-engine-v1",
                    fallback_used=False,
                    roles=auth.roles,
                )
            answer = translate_descriptive_count_answer(
                entity_label=entity_label,
                rows=resp.data,
            )
            desc_findings, desc_recommendations = build_descriptive_insights(
                entity_label=entity_label,
                rows=resp.data,
            )
            return assemble_chat_response(
                request_id=request_id,
                status="OK",
                answer=answer,
                intent=intent,
                tool_results=[(tool_name, resp)],
                provider="deterministic",
                model="decision-engine-v1",
                fallback_used=False,
                roles=auth.roles,
                extra_findings=desc_findings,
                extra_recommendations=desc_recommendations,
            )

        if (
            intent == ChatIntent.DESCRIPTIVE_ANALYTICS
            and RoleCode.VIEWER not in auth.roles
            and not entities["course_code"]
            and not looks_like_course_results(payload.message)
        ):
            # Không nhận ra câu hỏi: hỏi lại thay vì tự chạy rà soát học phần không liên quan.
            return _plain_chat_response(
                request_id=request_id,
                intent=intent,
                answer=build_unclear_question_answer(auth),
                status="NEEDS_CLARIFICATION",
            )

        if (
            RoleCode.VIEWER in auth.roles
            and intent != ChatIntent.DIAGNOSTIC_ANALYTICS
            and not entities["course_code"]
        ):
            tool_name = "recommend_executive_review"
            if entities["academic_year"] and entities["semester_code"]:
                tool_args = {
                    "academic_year": entities["academic_year"],
                    "semester_code": entities["semester_code"],
                }
        else:
            # Auto-resolve học kỳ mới nhất đã publish từ gold.course_performance nếu user chưa cung cấp
            ay = entities["academic_year"]
            sem = entities["semester_code"]
            if not ay or not sem:
                if session is not None:
                    periods = await list_published_academic_periods(session, auth)
                    results_published = not periods and await has_published_academic_results(
                        session, auth
                    )
                else:
                    async with ai_gold_readonly_session() as gold_db:
                        periods = await list_published_academic_periods(gold_db, auth)
                        results_published = not periods and await has_published_academic_results(
                            gold_db, auth
                        )
                if not periods:
                    # Điểm đã công bố nhưng chưa có trong bảng tổng hợp: lỗi ở bước tổng hợp,
                    # không phải việc người quản lý cần làm.
                    answer = (
                        "Điểm học phần đã được công bố nhưng hệ thống chưa tổng hợp xong số liệu kết quả "
                        "theo học phần. Vui lòng thử lại sau ít phút; nếu vẫn chưa có, hãy báo quản trị dữ liệu."
                        if results_published
                        else (
                            "Hiện chưa có điểm học phần nào được công bố trong phạm vi quản lý của bạn. "
                            "Khi phòng Đào tạo nạp và công bố bảng điểm, bạn có thể hỏi lại."
                        )
                    )
                    return assemble_chat_response(
                        request_id=request_id,
                        status="INSUFFICIENT_DATA",
                        answer=answer,
                        intent=intent,
                        tool_results=[],
                        provider="deterministic",
                        model="decision-engine-v1",
                        fallback_used=False,
                    )
                latest = periods[0]
                ay = latest["academic_year"]
                sem = latest["semester_code"]
                extra_notes.append(
                    f"Hệ thống tự động chọn học kỳ mới nhất đã được công bố: {ay} / {sem}."
                )

            if intent == ChatIntent.DIAGNOSTIC_ANALYTICS and entities["course_code"]:
                tool_name = "diagnose_course_failure"
                tool_args = {
                    "academic_year": ay,
                    "semester_code": sem,
                    "course_code": entities["course_code"],
                }
            else:
                tool_name = "recommend_course_review"
                tool_args = {"academic_year": ay, "semester_code": sem}

    if tool_name is None or tool_name not in auth.allowed_tools:
        return assemble_chat_response(
            request_id=request_id,
            status="INSUFFICIENT_DATA",
            answer="Không tìm thấy công cụ phân tích phù hợp trong phạm vi quyền của bạn cho câu hỏi này.",
            intent=intent,
            tool_results=[],
            provider="deterministic",
            model="decision-engine-v1",
            fallback_used=False,
        )

    resp = await execute_analytics_tool(
        session,
        auth,
        AnalyticsQueryRequest(tool_name=tool_name, arguments=tool_args),
        request_id=request_id,
    )
    tool_results = [(tool_name, resp)]
    answer = build_deterministic_answer(tool_results)
    if extra_notes:
        answer = f"{extra_notes[0]}\n{answer}"
    # "Không có gì cần xử lý" trên dữ liệu đủ là một kết luận, không phải thiếu dữ liệu.
    concluded = resp.decision_card is not None and resp.decision_card.verdict.value != "NEED_DATA"
    return assemble_chat_response(
        request_id=request_id,
        status="OK" if resp.data or concluded else "INSUFFICIENT_DATA",
        answer=answer,
        intent=intent,
        tool_results=tool_results,
        provider="deterministic",
        model="decision-engine-v1",
        fallback_used=False,
    )


def _plain_chat_response(
    *,
    request_id: str,
    intent: ChatIntent,
    answer: str,
    status: str = "OK",
    provider: str = "deterministic",
    model: str = "decision-engine-v1",
    fallback_used: bool = False,
) -> AIChatResponse:
    """Câu trả lời trò chuyện không kèm số liệu, nên không có giới hạn hay bằng chứng."""
    return assemble_chat_response(
        request_id=request_id,
        status=status,
        answer=answer,
        intent=intent,
        tool_results=[],
        provider=provider,
        model=model,
        fallback_used=fallback_used,
    )


MAX_LLM_HISTORY_TURNS = 10

_DOMAIN_LABELS = {"academic": "Đào tạo", "admissions": "Tuyển sinh", "hr": "Nhân sự"}
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_TOOL_REQUIRED_NUDGE = (
    "Câu trả lời vừa rồi có số liệu chưa được tra cứu nên đã bị loại. Không đưa ra số liệu tự đoán: "
    "hãy gọi công cụ phù hợp để lấy số liệu thật, hoặc trả lời không kèm số và hỏi lại người dùng."
)
_NO_GROUNDED_DATA_ANSWER = (
    "Mình chưa có số liệu đã công bố để trả lời chính xác câu này. "
    "Bạn có thể hỏi cụ thể hơn (ví dụ: học kỳ nào, học phần nào) để mình tra cứu nhé."
)


async def _build_context_notes(
    auth: AIAuthContext, session: AsyncSession | None
) -> tuple[list[str], list[dict[str, Any]]]:
    """Ngữ cảnh đã xác thực cho LLM: lĩnh vực được xem và các học kỳ đã công bố kết quả."""
    notes: list[str] = []
    domains = [_DOMAIN_LABELS[d] for d in sorted(auth.allowed_domains) if d in _DOMAIN_LABELS]
    if domains:
        notes.append("Người dùng được xem dữ liệu lĩnh vực: " + ", ".join(domains) + ".")
    if "academic" not in auth.allowed_domains or not auth.department_ids:
        return notes, []
    try:
        if session is not None:
            periods = await list_published_academic_periods(session, auth)
        else:
            async with ai_gold_readonly_session() as gold_db:
                periods = await list_published_academic_periods(gold_db, auth)
    except Exception as exc:
        # Thiếu ngữ cảnh chỉ khiến LLM hỏi lại học kỳ, không được làm hỏng cuộc trò chuyện.
        logger.warning("Không lấy được danh sách học kỳ cho ngữ cảnh AI (%s)", type(exc).__name__)
        return notes, []
    if not periods:
        notes.append("Chưa có học kỳ nào được công bố kết quả học phần.")
        return notes, []
    latest = periods[0]
    notes.append(
        "Học kỳ đã công bố kết quả gần nhất: "
        f"semester_code={latest['semester_code']}, academic_year={latest['academic_year']}. "
        "Khi người dùng không nói rõ học kỳ, dùng học kỳ này và cho người dùng biết."
    )
    others = [f"{p['semester_code']} ({p['academic_year']})" for p in periods[1:5]]
    if others:
        notes.append("Các học kỳ đã công bố khác: " + ", ".join(others) + ".")
    return notes, periods


def _clean_llm_text(content: str) -> str:
    return _THINK_BLOCK_RE.sub("", content or "").strip()


async def _answer_without_llm(
    *,
    auth: AIAuthContext,
    payload: AIChatRequest,
    intent: ChatIntent,
    request_id: str,
    session: AsyncSession | None,
) -> AIChatResponse:
    """Mọi nhà cung cấp LLM đều lỗi: trả lời bằng chế độ cơ bản thay vì báo lỗi 503."""
    resp = await _run_deterministic_decision_chat(
        auth=auth, payload=payload, intent=intent, request_id=request_id, session=session
    )
    if intent == ChatIntent.GENERAL_CONVERSATION:
        return resp.model_copy(update={"fallback_used": True})
    note = "Trợ lý đang tạm dùng chế độ trả lời cơ bản vì dịch vụ AI đang quá tải."
    return resp.model_copy(update={"fallback_used": True, "limitations": [note, *resp.limitations]})


async def run_ai_chat(
    *,
    auth: AIAuthContext,
    payload: AIChatRequest,
    request_id: str,
    gateway: CloudLLMGateway | None = None,
    session: AsyncSession | None = None,
) -> AIChatResponse:
    """Điều phối hội thoại tiếng Việt có Function Calling, phân quyền 9 roles và Evidence Grounding."""
    intent, clarification = classify_intent(payload.message)

    # Chế độ Mock (không có LLM thật): luồng xác định dựa trên quy tắc.
    if gateway is None and settings.llm_provider.lower() == "mock":
        if intent == ChatIntent.CLARIFICATION_NEEDED and clarification is not None:
            return assemble_chat_response(
                request_id=request_id,
                status="NEEDS_CLARIFICATION",
                answer=clarification,
                intent=intent,
                tool_results=[],
                provider="none",
                model="deterministic",
                fallback_used=False,
                clarification=ClarificationContext(
                    missing_fields=["academic_year", "semester_code"],
                    available_options=[],
                    suggested_question="Học phần nào cần ưu tiên rà soát trong học kỳ 2025-HK1 năm học 2025-2026?",
                    authorized_context={"domains": sorted(auth.allowed_domains)},
                ),
            )
        return await _run_deterministic_decision_chat(
            auth=auth,
            payload=payload,
            intent=intent,
            request_id=request_id,
            session=session,
        )

    gw = gateway or CloudLLMGateway()
    context_notes, published_periods = await _build_context_notes(auth, session)
    tool_schemas = build_authorized_tool_schemas(auth, published_periods=published_periods)
    allowed_tool_names = frozenset(auth.allowed_tools)
    system_prompt = select_conversational_system_prompt(auth, context_notes)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        *(
            {"role": turn.role, "content": turn.content}
            for turn in payload.history[-MAX_LLM_HISTORY_TURNS:]
        ),
        {"role": "user", "content": payload.message},
    ]
    # Số đã có trong cuộc trò chuyện (câu hỏi, lịch sử, ngữ cảnh) không bị coi là số liệu bịa.
    conversation_text = "\n".join(str(m["content"]) for m in messages)
    tool_results: list[tuple[str, AnalyticsQueryResponse]] = []
    extra_limitations: list[str] = []
    last_provider = "mock"
    last_model = "mock-free"
    any_fallback = False
    nudged = False

    for _round in range(MAX_ORCHESTRATION_ROUNDS):
        deterministic_text = build_deterministic_answer(tool_results) if tool_results else None
        try:
            llm_resp = await gw.generate(
                messages=messages,
                tools=tool_schemas or None,
                allowed_tool_names=allowed_tool_names if tool_schemas else None,
                classification=OutboundDataClassification.APPROVED_AGGREGATE,
                deterministic_fallback_content=deterministic_text,
            )
        except AppException as exc:
            if exc.code == "PROVIDER_UNAVAILABLE" and tool_results:
                return assemble_chat_response(
                    request_id=request_id,
                    status="DETERMINISTIC_FALLBACK",
                    answer=build_deterministic_answer(tool_results),
                    intent=intent,
                    tool_results=tool_results,
                    provider="none",
                    model="deterministic",
                    fallback_used=True,
                    extra_limitations=[
                        *extra_limitations,
                        "Dịch vụ AI tạm thời không khả dụng; trả kết quả trực tiếp từ số liệu hệ thống.",
                    ],
                )
            if exc.code == "PROVIDER_UNAVAILABLE":
                return await _answer_without_llm(
                    auth=auth,
                    payload=payload,
                    intent=intent,
                    request_id=request_id,
                    session=session,
                )
            raise

        last_provider = llm_resp.provider_id
        last_model = llm_resp.model_id
        any_fallback = any_fallback or llm_resp.fallback_used

        if llm_resp.status == "DETERMINISTIC_FALLBACK":
            return assemble_chat_response(
                request_id=request_id,
                status="DETERMINISTIC_FALLBACK",
                answer=llm_resp.content,
                intent=intent,
                tool_results=tool_results,
                provider=last_provider,
                model=last_model,
                fallback_used=True,
                extra_limitations=extra_limitations,
            )

        if not llm_resp.tool_calls:
            final_answer = _clean_llm_text(llm_resp.content)
            final_status = "OK"
            # Kiểm định Evidence Grounding: nếu LLM bịa số liệu -> dùng câu trả lời xác định
            is_grounded, ungrounded = validate_grounded_answer(
                final_answer,
                [
                    {
                        "tool_data": r.data,
                        "notes": list(r.limitations),
                        "decision_card": _card_for_llm(r.decision_card)
                        if r.decision_card is not None
                        else None,
                    }
                    for _, r in tool_results
                ],
                conversation_text=conversation_text,
            )
            card = latest_decision_card(tool_results)
            if is_grounded and card is not None and answer_contradicts_card(final_answer, card):
                logger.info("Câu trả lời LLM lệch kết luận của thẻ quyết định (%s).", card.verdict)
                any_fallback = True
                final_answer = render_card_answer(card)
                final_status = "DETERMINISTIC_FALLBACK"
            if not is_grounded and not tool_results and not nudged and tool_schemas:
                # Model trả số liệu mà chưa tra cứu: nhắc một lần để gọi công cụ thay vì đoán.
                logger.info("LLM đưa số chưa tra cứu %s; yêu cầu gọi công cụ.", ungrounded[:5])
                nudged = True
                messages.append({"role": "system", "content": _TOOL_REQUIRED_NUDGE})
                continue
            if not is_grounded:
                logger.info("Câu trả lời LLM có số chưa có căn cứ: %s", ungrounded[:5])
                any_fallback = True
                if tool_results:
                    extra_limitations.append(
                        "Câu trả lời được lấy trực tiếp từ số liệu hệ thống để đảm bảo chính xác."
                    )
                    final_answer = build_deterministic_answer(tool_results)
                    final_status = "DETERMINISTIC_FALLBACK"
                else:
                    final_answer = _NO_GROUNDED_DATA_ANSWER
                    final_status = "INSUFFICIENT_DATA"

            return assemble_chat_response(
                request_id=request_id,
                status=final_status,
                answer=final_answer,
                intent=intent,
                tool_results=tool_results,
                provider=last_provider,
                model=last_model,
                fallback_used=any_fallback,
                extra_limitations=extra_limitations,
            )

        # Thực thi tool calls qua Authorization Gate & ToolRegistry
        executed = await execute_routed_tool_calls(
            session=session,
            auth=auth,
            tool_calls=llm_resp.tool_calls,
            request_id=request_id,
        )
        # Ghi nhận assistant tool_calls + tool results (giữ nguyên tool_call_id cho multi-turn)
        messages.append(
            {
                "role": "assistant",
                "content": llm_resp.content or "",
                "tool_calls": [
                    {
                        "id": tc.call_id,
                        "type": "function",
                        "function": {
                            "name": tc.tool_name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                        **(tc.provider_extra or {}),
                    }
                    for tc, _ in executed
                ],
                # Claude: gửi lại nguyên vẹn content blocks (kể cả thinking) ở vòng sau.
                **(
                    {"_provider_content": list(llm_resp.provider_content)}
                    if llm_resp.provider_content
                    else {}
                ),
            }
        )
        for tc, result in executed:
            if isinstance(result, AppException):
                # Trả lỗi cho LLM để nó sửa tham số hoặc giải thích cho người dùng.
                content: dict[str, Any] = {
                    "status": "ERROR",
                    "code": result.code,
                    "message": result.message,
                }
            else:
                tool_results.append((tc.tool_name, result))
                content = {"status": result.status.value, "data": result.data}
                if result.limitations:
                    # Ghi chú của công cụ giúp LLM giải thích đúng (vd vì sao danh sách trống).
                    content["notes"] = list(result.limitations)
                if result.decision_card is not None:
                    # Kết luận đã chốt bằng code; LLM chỉ diễn đạt lại.
                    content["decision_card"] = _card_for_llm(result.decision_card)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.call_id,
                    "content": json.dumps(content, ensure_ascii=False, default=str),
                }
            )

    # Vượt quá MAX_ORCHESTRATION_ROUNDS -> trả deterministic response an toàn (chống infinite loop)
    if not tool_results:
        return _plain_chat_response(
            request_id=request_id,
            intent=intent,
            answer=_NO_GROUNDED_DATA_ANSWER,
            status="INSUFFICIENT_DATA",
            provider=last_provider,
            model=last_model,
            fallback_used=True,
        )
    return assemble_chat_response(
        request_id=request_id,
        status="DETERMINISTIC_FALLBACK",
        answer=build_deterministic_answer(tool_results),
        intent=intent,
        tool_results=tool_results,
        provider=last_provider,
        model=last_model,
        fallback_used=True,
        extra_limitations=extra_limitations,
    )
