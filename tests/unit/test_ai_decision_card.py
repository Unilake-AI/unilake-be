"""Thẻ quyết định: kết luận do code chốt, câu trả lời không được nói khác thẻ."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.modules.ai.decision_engine.decision_card import (
    DecisionVerdict,
    answer_contradicts_card,
    build_decision_card,
)
from app.modules.ai.decision_engine.recommendation import compose_decision_support
from app.modules.ai.orchestration.orchestrator import run_ai_chat
from app.modules.ai.providers.llm_provider import (
    CloudLLMGateway,
    LLMResponse,
    LLMToolCall,
    MockLLMProvider,
    ModelSpec,
    ProviderRegistry,
    ProviderTier,
)
from app.modules.ai.schemas import AIChatRequest, ChatFollowUpContext

sys.path.insert(0, str(Path(__file__).parent))
from test_ai_end_to_end_decision_chat import (
    _acad_manager_auth,
    _all_pass_row,
    _FakeGoldMartSession,
    _sample_course_rows,
)


def _monitor_rows() -> list[dict[str, Any]]:
    """Có lượt không đạt nhưng dưới ngưỡng cảnh báo 25% và đã nhập đủ điểm."""
    return [_sample_course_rows()[1], _all_pass_row("CS201")]


async def _chat(rows: list[dict[str, Any]], **kwargs: Any) -> Any:
    return await run_ai_chat(
        auth=_acad_manager_auth(),
        payload=AIChatRequest(message="Học phần nào cần ưu tiên rà soát?"),
        request_id="req-card",
        session=_FakeGoldMartSession(rows),  # type: ignore[arg-type]
        **kwargs,
    )


@pytest.mark.asyncio
async def test_high_failure_course_gives_act_now_card() -> None:
    resp = await _chat(_sample_course_rows())
    card = resp.decision
    assert card is not None
    assert card.verdict == DecisionVerdict.ACT_NOW
    assert card.verdict_label == "Cần xử lý"
    assert "Nhập môn Khoa học máy tính (CS101)" in card.headline
    assert "41,7%" in card.headline
    assert "1 học phần khác nên theo dõi" in card.headline
    facts = {f.label: f for f in card.key_facts}
    # 25 lượt không đạt / 93 lượt có điểm.
    assert facts["Tỷ lệ không đạt chung"].value == "26,9%"
    assert facts["Tỷ lệ không đạt Nhập môn Khoa học máy tính (CS101)"].compare.endswith("26,9%")
    # 2 lượt chưa có điểm -> độ tin cậy không thể là "Cao".
    assert card.confidence.level == "Trung bình"
    assert any("chưa có điểm" in r for r in card.confidence.reasons)
    assert sum(o.recommended for o in card.options) == 1
    assert card.next_steps
    assert card.next_steps[0].timing == "Trong tuần này"
    assert card.next_steps[0].action.startswith("Nhập môn Khoa học máy tính (CS101):")
    assert card.next_steps[-1].action.startswith("Theo dõi Cấu trúc dữ liệu (CS102)")
    assert card.next_steps[-1].requires_approval is False
    # Không lộ thuật ngữ kỹ thuật trong phương án.
    for option in card.options:
        assert not any("Gold" in t or "_" in t for t in [*option.risks, *option.needs])
    assert any("Vì sao học phần" in q for q in card.follow_up_questions)
    assert resp.requires_human_review is True
    # Câu trả lời mở đầu bằng đúng kết luận của thẻ.
    assert card.headline in resp.answer
    assert resp.presentation["show_decision_card"] is True


@pytest.mark.asyncio
async def test_failures_below_threshold_give_monitor_card() -> None:
    resp = await _chat(_monitor_rows())
    card = resp.decision
    assert card is not None
    assert card.verdict == DecisionVerdict.MONITOR
    assert "nên theo dõi" in card.headline
    assert card.confidence.level == "Cao"
    assert resp.requires_human_review is True


def test_missing_data_gives_need_data_card() -> None:
    ds = compose_decision_support(
        tool_name="recommend_course_review",
        source_status="NO_MATCHING_DATA",
        data=[],
        evidence=[],
        limitations=[],
    )
    card = build_decision_card(
        tool_name="recommend_course_review",
        source_status="NO_MATCHING_DATA",
        rows=[],
        data=[],
        limitations=[],
        decision_support=ds,
    )
    assert card is not None
    assert card.verdict == DecisionVerdict.NEED_DATA
    assert card.confidence.level == "Thấp"
    assert card.options == []
    assert card.requires_human_review is False


def test_descriptive_tools_have_no_card() -> None:
    assert (
        build_decision_card(
            tool_name="get_academic_entity_counts",
            source_status="AVAILABLE",
            rows=[],
            data=[],
            limitations=[],
            decision_support=None,
        )
        is None
    )


def _scripted_gateway(final_text: str) -> CloudLLMGateway:
    registry = ProviderRegistry(
        [
            ModelSpec(
                provider_id="mock",
                model_id="mock-scripted-v1",
                tier=ProviderTier.MOCK,
                base_url="mock://test",
                api_key="mock",
            )
        ]
    )
    scripted = [
        LLMResponse(
            status="OK",
            content="",
            tool_calls=(
                LLMToolCall(
                    call_id="call_1",
                    tool_name="recommend_course_review",
                    arguments={"academic_year": "2025-2026", "semester_code": "2025-HK1"},
                ),
            ),
        ),
        LLMResponse(status="OK", content=final_text),
    ]
    return CloudLLMGateway(registry=registry, transport=MockLLMProvider(scripted))


@pytest.mark.asyncio
async def test_llm_answer_contradicting_card_is_replaced() -> None:
    resp = await _chat(
        _sample_course_rows(),
        gateway=_scripted_gateway("Hiện không có học phần nào cần rà soát, mọi thứ ổn."),
    )
    assert resp.decision is not None
    assert resp.decision.verdict == DecisionVerdict.ACT_NOW
    assert resp.status == "DETERMINISTIC_FALLBACK"
    assert resp.answer.startswith(resp.decision.headline)


@pytest.mark.asyncio
async def test_llm_answer_consistent_with_card_is_kept() -> None:
    text = (
        "Học phần Nhập môn Khoa học máy tính cần rà soát trước: tỷ lệ không đạt 41,7%, "
        "cao hơn mức chung 26,9%."
    )
    resp = await _chat(_sample_course_rows(), gateway=_scripted_gateway(text))
    assert resp.status == "OK"
    assert resp.answer == text


def test_contradiction_check_by_verdict() -> None:
    ds = compose_decision_support(
        tool_name="recommend_course_review",
        source_status="AVAILABLE",
        data=[],
        evidence=[],
        limitations=[],
    )
    rows = [{**_all_pass_row("CS201"), "failure_rate": Decimal("0")}]
    card = build_decision_card(
        tool_name="recommend_course_review",
        source_status="AVAILABLE",
        rows=rows,
        data=[],
        limitations=[],
        decision_support=ds,
    )
    assert card is not None
    assert card.verdict == DecisionVerdict.NO_ACTION
    assert answer_contradicts_card("Học phần CS201 cần rà soát ngay.", card)
    assert not answer_contradicts_card("Chưa cần rà soát học phần nào trong kỳ này.", card)


def test_grounding_accepts_vietnamese_decimal_comma() -> None:
    from app.modules.ai.orchestration.evidence_validator import validate_grounded_answer

    outputs = [{"tool_data": [{"failure_rate": 38.46}]}]
    assert validate_grounded_answer("Tỷ lệ không đạt 38,5%.", outputs) == (True, [])
    assert validate_grounded_answer("Tỷ lệ không đạt 38,46%.", outputs) == (True, [])
    assert validate_grounded_answer("Tỷ lệ không đạt 42,5%.", outputs)[0] is False


@pytest.mark.asyncio
async def test_diagnosis_question_gets_diagnosis_card_not_no_action() -> None:
    resp = await run_ai_chat(
        auth=_acad_manager_auth(),
        payload=AIChatRequest(
            message="Vì sao học phần CS101 có tỷ lệ không đạt cao?",
            context=ChatFollowUpContext(
                academic_year="2025-2026", semester_code="2025-HK1", course_code="CS101"
            ),
        ),
        request_id="req-diag",
        session=_FakeGoldMartSession([*_sample_course_rows(), _all_pass_row("CS201")]),  # type: ignore[arg-type]
    )
    assert resp.executed_tools == ["diagnose_course_failure"]
    card = resp.decision
    assert card is not None
    assert card.use_case_id == "academic_course_failure_diagnosis"
    assert card.verdict == DecisionVerdict.NEED_DATA
    assert "41,7%" in card.headline
    assert "chưa đủ để xác định nguyên nhân" in card.headline
    assert card.confidence.level == "Trung bình"
    # Không lộ tên cột kỹ thuật.
    texts = [card.headline, *card.confidence.reasons, *(s.action for s in card.next_steps)]
    assert not any("_code" in t or "class_lecturer" in t or "gold" in t.lower() for t in texts)
    assert resp.requires_human_review is True


@pytest.mark.asyncio
async def test_course_review_card_has_failure_rate_chart_against_threshold() -> None:
    resp = await _chat(_sample_course_rows())
    chart = resp.decision.chart
    assert chart is not None
    assert chart.title.startswith("Tỷ lệ sinh viên không đạt theo học phần")
    # Xếp từ cao xuống; học phần vượt ngưỡng 25% tô đỏ, có lượt trượt nhưng dưới ngưỡng tô vàng.
    values = [b.value for b in chart.bars]
    assert values == sorted(values, reverse=True)
    tones = {b.label: b.tone for b in chart.bars}
    assert tones["CS101"] == "danger"
    assert tones["CS102"] == "warning"
    assert chart.bars[0].display == "41,7%"
    assert "lượt không đạt" in (chart.bars[0].note or "")
    refs = {r.tone: r for r in chart.references}
    assert refs["danger"].value == 25.0
    assert refs["neutral"].label == "Chung các học phần 26,9%"
    assert "1 học phần vượt ngưỡng cảnh báo 25%" in chart.takeaway


def test_class_failure_chart_highlights_outlier_class() -> None:
    from app.modules.ai.decision_engine.decision_card import _class_failure_chart

    chart = _class_failure_chart(
        [
            {"class_code": "L01", "failure_rate": 10.0, "failed_count": 2, "graded_count": 20},
            {
                "class_code": "L02",
                "failure_rate": 50.0,
                "failed_count": 10,
                "graded_count": 20,
                "lecturer_code": "GV09",
            },
        ],
        course_rate=30.0,
        course_name="CS101",
    )
    assert chart is not None
    assert [b.label for b in chart.bars] == ["Lớp L02", "Lớp L01"]
    assert chart.bars[0].tone == "danger"
    assert chart.bars[0].note.startswith("Giảng viên GV09")
    assert "Lớp L02 cao hơn hẳn" in chart.takeaway
    assert chart.references[0].value == 30.0
    assert (
        _class_failure_chart(
            [{"class_code": "L01", "failure_rate": 10.0}], course_rate=None, course_name="x"
        )
        is None
    )
