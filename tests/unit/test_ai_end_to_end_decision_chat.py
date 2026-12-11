"""End-to-End Decision Chat Acceptance Tests (Mock/Deterministic mode, 0 quota burn)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.core.roles import RoleCode
from app.modules.ai.access.authorization import AIAuthContext
from app.modules.ai.access.domain_scope import AuthorizedScope
from app.modules.ai.access.role_policy import ROLE_CAPABILITIES, ROLE_DATA_SOURCES
from app.modules.ai.orchestration.orchestrator import run_ai_chat
from app.modules.ai.schemas import AIChatRequest, ChatFollowUpContext


def _acad_manager_auth() -> AIAuthContext:
    return AIAuthContext(
        user_id=1,
        roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
        allowed_domains=frozenset({"academic"}),
        department_ids=frozenset({100}),
        allowed_dataset_ids=frozenset({10}),
        authorized_scopes=(
            AuthorizedScope(
                role=RoleCode.ACADEMIC_MANAGER,
                domain="academic",
                department_id=100,
                dataset_ids=frozenset({10}),
                capabilities=ROLE_CAPABILITIES[RoleCode.ACADEMIC_MANAGER],
            ),
        ),
        allowed_capabilities=ROLE_CAPABILITIES[RoleCode.ACADEMIC_MANAGER],
        allowed_data_sources=ROLE_DATA_SOURCES[RoleCode.ACADEMIC_MANAGER],
    )


class _FakeMappingsResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> tuple[int] | None:
        return (1,) if self._rows else None


class _FakeGoldMartSession:
    def __init__(
        self, rows: list[dict[str, Any]], class_rows: list[dict[str, Any]] | None = None
    ) -> None:
        self._rows = rows
        self._class_rows = class_rows or []

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        if "gold.course_class_performance" in sql:
            return _FakeMappingsResult(self._class_rows)
        if "GROUP BY academic_year, semester_code" in sql:
            if not self._rows:
                return _FakeMappingsResult([])
            return _FakeMappingsResult(
                [
                    {
                        "academic_year": "2025-2026",
                        "semester_code": "2025-HK1",
                        "course_count": len(self._rows),
                        "latest_published_at": self._rows[0]["published_at"],
                    }
                ]
            )
        if "SELECT 1 FROM" in sql:
            return _FakeMappingsResult([{"one": 1}] if self._rows else [])
        return _FakeMappingsResult(self._rows)


def _sample_course_rows() -> list[dict[str, Any]]:
    now = datetime.now(UTC) - timedelta(hours=1)
    return [
        {
            "owner_department_id": 100,
            "course_code": "CS101",
            "course_name": "Nhập môn Khoa học máy tính",
            "semester_code": "2025-HK1",
            "academic_year": "2025-2026",
            "total_enrollments": 50,
            "graded_count": 48,
            "passed_count": 28,
            "failed_count": 20,
            "pending_count": 2,
            "pass_rate": Decimal("58.33"),
            "failure_rate": Decimal("41.67"),
            "grade_completion_rate": Decimal("96.00"),
            "mart_snapshot_id": "mart-2025-hk1",
            "source_gold_snapshot_ids": ["gold-1"],
            "source_dataset_ids": [10],
            "recipe_version": "course-performance-mart-v1",
            "published_at": now,
            "quality_limitations": [],
        },
        {
            "owner_department_id": 100,
            "course_code": "CS102",
            "course_name": "Cấu trúc dữ liệu",
            "semester_code": "2025-HK1",
            "academic_year": "2025-2026",
            "total_enrollments": 45,
            "graded_count": 45,
            "passed_count": 40,
            "failed_count": 5,
            "pending_count": 0,
            "pass_rate": Decimal("88.89"),
            "failure_rate": Decimal("11.11"),
            "grade_completion_rate": Decimal("100.00"),
            "mart_snapshot_id": "mart-2025-hk1",
            "source_gold_snapshot_ids": ["gold-1"],
            "source_dataset_ids": [10],
            "recipe_version": "course-performance-mart-v1",
            "published_at": now,
            "quality_limitations": [],
        },
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    [
        "Nên làm gì để cải thiện kết quả học tập?",
        "Học phần nào cần ưu tiên rà soát?",
    ],
)
async def test_academic_decision_questions_return_full_decision_support_not_mock_text(
    question: str,
) -> None:
    session = _FakeGoldMartSession(_sample_course_rows())
    resp = await run_ai_chat(
        auth=_acad_manager_auth(),
        payload=AIChatRequest(message=question),
        request_id="req-e2e-1",
        session=session,  # type: ignore[arg-type]
    )
    assert resp.status == "OK"
    assert "Mock LLM response" not in resp.answer
    assert resp.executed_tools == ["recommend_course_review"]
    assert resp.decision_support is not None
    assert len(resp.decision_support.alternative_solutions) >= 1
    assert len(resp.decision_support.action_plan) >= 1
    assert len(resp.evidence) >= 1
    assert "2025-2026 / 2025-HK1" in resp.answer


@pytest.mark.asyncio
async def test_diagnostic_and_follow_up_context_routing() -> None:
    session = _FakeGoldMartSession(_sample_course_rows())
    resp = await run_ai_chat(
        auth=_acad_manager_auth(),
        payload=AIChatRequest(
            message="Vì sao môn đó tỷ lệ không đạt cao?",
            context=ChatFollowUpContext(
                academic_year="2025-2026",
                semester_code="2025-HK1",
                course_code="CS101",
            ),
        ),
        request_id="req-e2e-diag",
        session=session,  # type: ignore[arg-type]
    )
    assert resp.status == "OK"
    assert resp.executed_tools == ["diagnose_course_failure"]
    assert resp.decision_support is not None
    assert resp.decision_support.diagnostic_findings is not None
    assert len(resp.decision_support.diagnostic_findings.missing_evidence) >= 3


@pytest.mark.asyncio
async def test_no_gold_data_returns_insufficient_data_without_review_flag() -> None:
    empty_session = _FakeGoldMartSession([])
    resp = await run_ai_chat(
        auth=_acad_manager_auth(),
        payload=AIChatRequest(message="Học phần nào cần ưu tiên rà soát?"),
        request_id="req-e2e-empty",
        session=empty_session,  # type: ignore[arg-type]
    )
    assert resp.status == "INSUFFICIENT_DATA"
    assert "chưa có điểm học phần nào được công bố" in resp.answer
    # Không có học kỳ nào để chọn nên không hỏi lại người dùng năm học/học kỳ.
    assert resp.clarification is None
    assert resp.requires_human_review is False
    assert resp.limitations == []
    assert "Mock LLM response" not in resp.answer


class _PublishedButNotAggregatedSession:
    """Có điểm trong gold.academic_summary nhưng mart gold.course_performance còn trống."""

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        if "FROM gold.academic_summary" in sql:
            return _FakeMappingsResult([{"one": 1}])
        return _FakeMappingsResult([])


@pytest.mark.asyncio
async def test_published_grades_without_mart_say_aggregation_pending() -> None:
    resp = await run_ai_chat(
        auth=_acad_manager_auth(),
        payload=AIChatRequest(message="Học phần nào cần ưu tiên rà soát?"),
        request_id="req-e2e-pending-mart",
        session=_PublishedButNotAggregatedSession(),  # type: ignore[arg-type]
    )
    assert resp.status == "INSUFFICIENT_DATA"
    assert "chưa tổng hợp xong" in resp.answer
    assert "quản trị dữ liệu" in resp.answer


class _BrokenGoldSession:
    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        from sqlalchemy.exc import ProgrammingError

        raise ProgrammingError("SELECT", {}, Exception("permission denied"))


@pytest.mark.asyncio
async def test_gold_query_error_is_not_reported_as_missing_data() -> None:
    from app.core.exceptions import AppException

    with pytest.raises(AppException) as exc_info:
        await run_ai_chat(
            auth=_acad_manager_auth(),
            payload=AIChatRequest(message="Học phần nào cần ưu tiên rà soát?"),
            request_id="req-e2e-broken",
            session=_BrokenGoldSession(),  # type: ignore[arg-type]
        )
    assert exc_info.value.code == "SOURCE_UNAVAILABLE"
    assert exc_info.value.status_code == 503


def _all_pass_row(code: str) -> dict[str, Any]:
    return {
        **_sample_course_rows()[1],
        "course_code": code,
        "course_name": f"Học phần {code}",
        "passed_count": 45,
        "failed_count": 0,
        "pass_rate": Decimal("100.00"),
        "failure_rate": Decimal("0.00"),
    }


@pytest.mark.asyncio
async def test_all_passing_courses_answer_no_review_needed() -> None:
    resp = await run_ai_chat(
        auth=_acad_manager_auth(),
        payload=AIChatRequest(message="Học phần nào cần ưu tiên rà soát?"),
        request_id="req-e2e-all-pass",
        session=_FakeGoldMartSession([_all_pass_row("CS201"), _all_pass_row("CS202")]),  # type: ignore[arg-type]
    )
    assert resp.status == "OK"
    assert "Chưa cần ưu tiên rà soát học phần nào" in resp.answer
    assert "2025-HK1" in resp.answer
    assert "Ưu tiên 1" not in resp.answer
    assert resp.recommendations == []
    assert resp.requires_human_review is False
    # Đủ dữ liệu, không có vấn đề: kết luận NO_ACTION, không phải "thiếu dữ liệu".
    assert resp.decision is not None
    assert resp.decision.verdict == "NO_ACTION"
    assert resp.decision.options == []
    assert resp.decision.confidence.level == "Cao"
    assert resp.decision_support is not None
    assert resp.decision_support.status == "AVAILABLE"
    assert resp.decision_support.recommended_solution is None
    assert resp.presentation is not None
    assert resp.presentation["show_decision_card"] is True


@pytest.mark.asyncio
async def test_only_courses_with_failures_are_ranked_in_plain_language() -> None:
    rows = [*_sample_course_rows(), _all_pass_row("CS201")]
    resp = await run_ai_chat(
        auth=_acad_manager_auth(),
        payload=AIChatRequest(message="Học phần nào cần ưu tiên rà soát?"),
        request_id="req-e2e-mixed",
        session=_FakeGoldMartSession(rows),  # type: ignore[arg-type]
    )
    assert resp.status == "OK"
    ranked = [r["target_object"]["course_code"] for r in resp.recommendations]
    assert ranked == ["CS101", "CS102"]
    assert resp.findings[0].startswith("Ưu tiên 1: học phần CS101")
    assert "20/48 lượt không đạt" in resp.findings[0]
    assert all("WSM" not in f for f in resp.findings)
    assert all("WSM" not in lim for lim in resp.limitations)
    assert any("1 học phần khác không có lượt không đạt" in lim for lim in resp.limitations)
    assert resp.requires_human_review is True
