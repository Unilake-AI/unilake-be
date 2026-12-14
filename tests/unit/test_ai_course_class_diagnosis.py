"""Chẩn đoán học phần dùng số liệu theo lớp học phần, giảng viên và điểm thành phần."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.core.exceptions import AppException
from app.modules.ai.decision_engine.decision_card import DecisionVerdict
from app.modules.ai.diagnostic_engine.class_breakdown import analyze_class_breakdown
from app.modules.ai.gold_access.repository import query_course_class_performance
from app.modules.ai.orchestration.orchestrator import run_ai_chat
from app.modules.ai.schemas import AIChatRequest, ChatFollowUpContext

sys.path.insert(0, str(Path(__file__).parent))
from test_ai_end_to_end_decision_chat import (
    _acad_manager_auth,
    _all_pass_row,
    _FakeGoldMartSession,
    _FakeMappingsResult,
    _sample_course_rows,
)


def _class_row(
    class_code: str,
    lecturer: str | None,
    graded: int,
    failed: int,
    midterm: str | None,
    final: str | None,
) -> dict[str, Any]:
    return {
        "owner_department_id": 100,
        "course_code": "CS101",
        "course_name": "Nhập môn Khoa học máy tính",
        "semester_code": "2025-HK1",
        "academic_year": "2025-2026",
        "class_code": class_code,
        "primary_lecturer_code": lecturer,
        "lecturer_codes": [lecturer] if lecturer else [],
        "total_enrollments": 25,
        "graded_count": graded,
        "passed_count": graded - failed,
        "failed_count": failed,
        "pending_count": 25 - graded,
        "failure_rate": Decimal(str(round(failed * 100 / graded, 2))) if graded else None,
        "grade_completion_rate": Decimal(str(round(graded * 100 / 25, 2))),
        "midterm_count": graded if midterm else 0,
        "avg_midterm_score": Decimal(midterm) if midterm else None,
        "final_count": graded if final else 0,
        "avg_final_score": Decimal(final) if final else None,
        "avg_total_score": None,
        "mart_snapshot_id": "class-mart-1",
        "source_gold_snapshot_ids": ["gold-1"],
        "source_dataset_ids": [10],
        "recipe_version": "course-class-performance-v1",
        "published_at": datetime.now(UTC) - timedelta(hours=1),
        "quality_limitations": [],
    }


def _class_rows() -> list[dict[str, Any]]:
    # CS101: 48 lượt có điểm, 20 không đạt — tập trung ở lớp L01.
    return [
        _class_row("L01", "GV1", 24, 16, "6.2", "3.4"),
        _class_row("L02", "GV2", 24, 4, "6.5", "6.0"),
    ]


def test_analysis_compares_classes_lecturers_and_components() -> None:
    result = analyze_class_breakdown(_class_rows())
    assert [c["class_code"] for c in result.classes] == ["L01", "L02"]
    assert result.has_class_comparison
    assert result.has_components
    findings = " ".join(result.comparative_findings)
    assert "cao nhất ở lớp L01 (giảng viên GV1) (66.67%)" in findings
    assert "thấp nhất ở lớp L02 (giảng viên GV2) (16.67%)" in findings
    assert "chênh 50 điểm phần trăm" in findings
    assert "giảng viên GV1: 66.67% (16/24 lượt, 1 lớp)" in findings
    assert result.component_scores == {
        "avg_midterm_score": 6.35,
        "midterm_count": 48,
        "avg_final_score": 4.7,
        "final_count": 48,
        "final_minus_midterm": -1.65,
    }
    assert "thấp hơn giữa kỳ 1.65 điểm" in findings
    assert any("tập trung ở lớp L01" in f for f in result.associated_factors)
    assert any("cuối kỳ" in f for f in result.associated_factors)


def test_analysis_flags_uniform_classes_and_low_midterm() -> None:
    rows = [
        _class_row("L01", "GV1", 20, 8, "3.8", "3.9"),
        _class_row("L02", "GV1", 20, 7, "4.2", "4.0"),
    ]
    result = analyze_class_breakdown(rows)
    assert any("tương đối đồng đều" in f for f in result.associated_factors)
    assert any("ngay từ giữa kỳ" in f for f in result.associated_factors)
    # Cùng một giảng viên: không so sánh theo giảng viên.
    assert not any("theo giảng viên" in f for f in result.comparative_findings)


def test_analysis_single_class_without_component_scores() -> None:
    result = analyze_class_breakdown([_class_row("L01", None, 20, 5, None, None)])
    assert not result.has_class_comparison
    assert result.component_scores is None
    assert any("chỉ có 1 lớp" in f for f in result.observed_facts)


@pytest.mark.asyncio
async def test_repository_filters_by_department_and_course() -> None:
    captured: dict[str, Any] = {}

    class _Session:
        async def execute(self, statement: Any, params: dict[str, Any]) -> Any:
            captured["sql"] = str(statement)
            captured["params"] = params
            return _FakeMappingsResult(_class_rows())

    res = await query_course_class_performance(
        _Session(),  # type: ignore[arg-type]
        _acad_manager_auth(),
        academic_year="2025-2026",
        semester_code="2025-HK1",
        course_code="CS101",
    )
    assert "FROM gold.course_class_performance" in captured["sql"]
    assert "owner_department_id = ANY(:allowed_department_ids)" in captured["sql"]
    assert captured["params"]["allowed_department_ids"] == [100]
    assert captured["params"]["course_code"] == "CS101"
    assert res.status == "AVAILABLE"
    assert {e.dimensions["class_code"] for e in res.evidence} == {"L01", "L02"}


@pytest.mark.asyncio
async def test_repository_returns_no_data_without_departments() -> None:
    auth = _acad_manager_auth()
    object.__setattr__(auth, "department_ids", frozenset())
    res = await query_course_class_performance(
        None,  # type: ignore[arg-type]
        auth,
        academic_year="2025-2026",
        semester_code="2025-HK1",
        course_code="CS101",
    )
    assert res.rows == ()


async def _ask(class_rows: list[dict[str, Any]]) -> Any:
    return await run_ai_chat(
        auth=_acad_manager_auth(),
        payload=AIChatRequest(
            message="Vì sao học phần CS101 có tỷ lệ không đạt cao?",
            context=ChatFollowUpContext(
                academic_year="2025-2026", semester_code="2025-HK1", course_code="CS101"
            ),
        ),
        request_id="req-class-diag",
        session=_FakeGoldMartSession(  # type: ignore[arg-type]
            [*_sample_course_rows(), _all_pass_row("CS201")], class_rows=class_rows
        ),
    )


@pytest.mark.asyncio
async def test_why_question_gets_class_and_component_comparison() -> None:
    resp = await _ask(_class_rows())
    assert resp.executed_tools == ["diagnose_course_failure"]
    diag = resp.domain_results[0]["data"][0]
    assert [c["class_code"] for c in diag["class_breakdown"]] == ["L01", "L02"]
    assert diag["component_scores"]["final_minus_midterm"] == -1.65
    missing = " ".join(diag["missing_evidence"]).lower()
    assert "chuyên cần" in missing
    assert "tiên quyết" in missing
    assert "lớp học phần" not in missing
    assert "điểm thành phần" not in missing

    card = resp.decision
    assert card is not None
    assert card.verdict == DecisionVerdict.MONITOR
    assert "41,7%" in card.headline
    assert "tập trung ở lớp L01 (giảng viên GV1) với 66,7%" in card.headline
    assert "điểm cuối kỳ trung bình (4,7) thấp hơn giữa kỳ (6,3)" in card.headline
    assert "chưa đủ để xác định nguyên nhân" not in card.headline
    facts = {f.label: f for f in card.key_facts}
    assert facts["Lớp không đạt cao nhất trong 2 lớp"].value == "lớp L01 (giảng viên GV1): 66,7%"
    assert facts["Điểm trung bình giữa kỳ → cuối kỳ"].value == "6,3 → 4,7"
    assert card.confidence.level == "Trung bình"
    reasons = " ".join(card.confidence.reasons).lower()
    assert "chuyên cần của sinh viên và kết quả học phần tiên quyết" in reasons
    assert "lớp học phần và giảng viên" not in reasons
    texts = [card.headline, *card.confidence.reasons, *(s.action for s in card.next_steps)]
    assert not any("_code" in t or "gold" in t.lower() for t in texts)


@pytest.mark.asyncio
async def test_missing_class_mart_keeps_hypothesis_card() -> None:
    resp = await _ask([])
    diag = resp.domain_results[0]["data"][0]
    assert diag["class_breakdown"] == []
    assert len(diag["missing_evidence"]) == 4
    assert resp.decision is not None
    assert resp.decision.verdict == DecisionVerdict.NEED_DATA


@pytest.mark.asyncio
async def test_unavailable_class_mart_does_not_break_diagnosis(monkeypatch) -> None:
    async def _boom(*_: Any, **__: Any) -> Any:
        raise AppException("x", code="SOURCE_UNAVAILABLE", status_code=503)

    monkeypatch.setattr("app.modules.ai.tools.academic_tools.query_course_class_performance", _boom)
    resp = await _ask(_class_rows())
    assert resp.domain_results[0]["data"][0]["status"] == "AVAILABLE"
    assert resp.domain_results[0]["data"][0]["class_breakdown"] == []
