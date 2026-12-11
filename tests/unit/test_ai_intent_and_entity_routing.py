"""Regression tests for AI Intent Routing & Vietnamese Business Entity Resolution."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.roles import RoleCode
from app.modules.ai.access.authorization import AIAuthContext
from app.modules.ai.access.domain_scope import AuthorizedScope
from app.modules.ai.access.role_policy import ROLE_CAPABILITIES, ROLE_DATA_SOURCES
from app.modules.ai.orchestration.orchestrator import run_ai_chat
from app.modules.ai.schemas import AIChatRequest


def _acad_mgr() -> AIAuthContext:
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


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> tuple[int] | None:
        return (1,) if self._rows else None


class _GoldSummaryOnlySession:
    """Fake session that ONLY serves gold.academic_summary and FAILS if gold.course_performance is touched."""

    def __init__(self, count_by_entity: dict[str, int]) -> None:
        self._counts = count_by_entity
        self.queried_sql: list[str] = []

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        self.queried_sql.append(sql)
        assert "gold.course_performance" not in sql, (
            "Descriptive query must NOT touch gold.course_performance!"
        )
        if "SELECT 1 FROM" in sql:
            return _FakeResult([{"one": 1}])
        entity = (params or {}).get("entity", "")
        if "gold.academic_summary" in sql and entity in self._counts:
            return _FakeResult(
                [
                    {
                        "dataset_id": 10,
                        "domain": "academic",
                        "scope": f"academic:{entity}",
                        "gold_snapshot_id": "g-snap-1",
                        "silver_snapshot_id": "s-snap-1",
                        "recipe_version": "group-counts-v2",
                        "finished_at": datetime.now(UTC) - timedelta(hours=1),
                        "entity": entity,
                        "metric": "record_count",
                        "dimensions": {},
                        "value": self._counts[entity],
                    }
                ]
            )
        return _FakeResult([])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "expected_entity", "expected_count", "expected_label"),
    [
        ("Hiện tại có bao nhiêu khoa?", "import_academic_faculty_v2", 12, "khoa"),
        ("Có bao nhiêu ngành đào tạo?", "import_academic_major_v2", 28, "ngành đào tạo"),
        ("Có bao nhiêu sinh viên?", "student", 4500, "sinh viên"),
    ],
)
async def test_descriptive_entity_questions_route_to_gold_summary_not_course_performance(
    question: str,
    expected_entity: str,
    expected_count: int,
    expected_label: str,
) -> None:
    session = _GoldSummaryOnlySession({expected_entity: expected_count})
    resp = await run_ai_chat(
        auth=_acad_mgr(),
        payload=AIChatRequest(message=question),
        request_id="req-desc-1",
        session=session,  # type: ignore[arg-type]
    )
    assert resp.status == "OK"
    assert resp.intent == "DESCRIPTIVE_ANALYTICS"
    assert resp.executed_tools == ["get_academic_entity_counts"]
    assert resp.decision_support is None  # Câu hỏi thống kê đơn giản không chạy Decision Engine
    formatted_count = f"{expected_count:,}".replace(",", ".")
    assert formatted_count in resp.answer or str(expected_count) in resp.answer
    assert expected_label in resp.answer
    assert len(resp.evidence) == 1


class _EntityCountMartSession:
    """Fake session phục vụ mart `gold.academic_entity_counts` (đếm mã không trùng)."""

    def __init__(self, counts: dict[str, int]) -> None:
        self._counts = counts
        self.queried_sql: list[str] = []

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        self.queried_sql.append(sql)
        entity = (params or {}).get("entity", "")
        if "gold.academic_entity_counts" in sql and entity in self._counts:
            return _FakeResult(
                [
                    {
                        "owner_department_id": 100,
                        "entity": entity,
                        "distinct_count": self._counts[entity],
                        "source_upload_count": 2,
                        "mart_snapshot_id": "m-1",
                        "source_gold_snapshot_ids": ["g-1", "g-2"],
                        "source_dataset_ids": [10],
                        "recipe_version": "academic-entity-counts-v1",
                        "published_at": datetime.now(UTC) - timedelta(hours=1),
                        "quality_limitations": [],
                    }
                ]
            )
        return _FakeResult([])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "mart_entity", "label"),
    [
        ("Có bao nhiêu sinh viên?", "student", "sinh viên"),
        ("Hiện tại có bao nhiêu khoa?", "faculty", "khoa"),
    ],
)
async def test_entity_counts_use_distinct_mart_when_published(
    question: str, mart_entity: str, label: str
) -> None:
    session = _EntityCountMartSession({mart_entity: 100})
    resp = await run_ai_chat(
        auth=_acad_mgr(),
        payload=AIChatRequest(message=question),
        request_id="req-distinct",
        session=session,  # type: ignore[arg-type]
    )
    assert resp.status == "OK"
    assert resp.executed_tools == ["get_academic_entity_counts"]
    assert f"**100 {label}**" in resp.answer
    assert "mã không trùng" in resp.answer
    assert not any("gold.academic_summary" in sql for sql in session.queried_sql)


@pytest.mark.asyncio
async def test_missing_faculty_data_reports_specific_gap_not_course_performance() -> None:
    session = _GoldSummaryOnlySession({})
    resp = await run_ai_chat(
        auth=_acad_mgr(),
        payload=AIChatRequest(message="Hiện tại có bao nhiêu khoa?"),
        request_id="req-desc-empty",
        session=session,  # type: ignore[arg-type]
    )
    assert resp.status == "INSUFFICIENT_DATA"
    assert resp.executed_tools == ["get_academic_entity_counts"]
    assert "khoa" in resp.answer
    assert "học phần" not in resp.answer
