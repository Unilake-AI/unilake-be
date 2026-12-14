"""Unit tests for Phase 2 Gold Course Performance Data Mart & get_course_performance tool."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access import AIAuthContext
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus
from app.modules.ai.schemas import AnalyticsQueryRequest
from app.modules.ai.service import execute_analytics_tool
from app.modules.pipeline.services.gold_course_performance_mart import (
    GoldMartSourceSnapshot,
    build_course_performance_mart,
    compute_course_performance_rows,
    validate_mart_sources,
)


def _valid_sources(*, pub_status: str | None = "PUBLISHED") -> list[GoldMartSourceSnapshot]:
    return [
        GoldMartSourceSnapshot(
            dataset_id=10,
            scope="academic:catalog",
            gold_snapshot_id="gold-snap-cat-1",
            silver_snapshot_id="silver-snap-cat-1",
            status="SUCCEEDED",
            is_active_scope_job=True,
            manifest_ref={"key": "gold/production/cat/manifest.json"},
            entities=frozenset({"course", "semester", "class"}),
            publication_status=pub_status,
        ),
        GoldMartSourceSnapshot(
            dataset_id=11,
            scope="academic:grades",
            gold_snapshot_id="gold-snap-grd-1",
            silver_snapshot_id="silver-snap-grd-1",
            status="SUCCEEDED",
            is_active_scope_job=True,
            manifest_ref={"key": "gold/production/grd/manifest.json"},
            entities=frozenset({"enrollment", "enrollment_grade"}),
            publication_status=pub_status,
        ),
    ]


def test_validate_mart_sources_multiple_valid_and_quarantine_limitation() -> None:
    snap_ids, ds_ids, refs, lims = validate_mart_sources(
        _valid_sources(pub_status="PUBLISHED_WITH_QUARANTINE")
    )
    assert snap_ids == ["gold-snap-cat-1", "gold-snap-grd-1"]
    assert ds_ids == [10, 11]
    assert len(refs) == 2
    assert any("quarantined" in lim for lim in lims)


def test_validate_mart_sources_missing_required_entity_denied() -> None:
    sources = [_valid_sources()[0]]  # Missing enrollment & enrollment_grade
    with pytest.raises(ValueError, match="GOLD_MART_MISSING_REQUIRED_SOURCE"):
        validate_mart_sources(sources)


def test_validate_mart_sources_unpublished_rejected() -> None:
    src = _valid_sources()
    src[0] = GoldMartSourceSnapshot(**{**src[0].__dict__, "status": "RUNNING"})
    with pytest.raises(ValueError, match="GOLD_MART_UNPUBLISHED_SOURCE"):
        validate_mart_sources(src)


def test_validate_mart_sources_superseded_rejected() -> None:
    src = _valid_sources()
    src[1] = GoldMartSourceSnapshot(**{**src[1].__dict__, "is_active_scope_job": False})
    with pytest.raises(ValueError, match="GOLD_MART_SUPERSEDED_SOURCE"):
        validate_mart_sources(src)


def test_compute_course_performance_dedup_grades_pending_and_zero_denominator() -> None:
    courses = [
        {"course_id": 1, "course_code": "CS101", "course_name": "Intro CS"},
        {"course_id": 2, "course_code": "MATH101", "course_name": "Calculus I"},
    ]
    semesters = [
        {"semester_id": 10, "semester_code": "2025-HK1", "academic_year": "2025-2026"},
    ]
    classes = [
        {"class_id": 100, "course_id": 1, "semester_id": 10},
        {"class_id": 200, "course_id": 2, "semester_id": 10},
    ]
    enrollments = [
        # CS101: 3 active enrollments (1 duplicate, 1 dropped excluded)
        {"enrollment_id": 1, "student_id": 11, "class_id": 100, "enrollment_status": "ENROLLED"},
        {"enrollment_id": 1, "student_id": 11, "class_id": 100, "enrollment_status": "ENROLLED"},  # dup
        {"enrollment_id": 2, "student_id": 12, "class_id": 100, "enrollment_status": "ENROLLED"},
        {"enrollment_id": 3, "student_id": 13, "class_id": 100, "enrollment_status": "ENROLLED"},
        {"enrollment_id": 4, "student_id": 14, "class_id": 100, "enrollment_status": "DROPPED"},
        # MATH101: 1 active enrollment with NULL score -> denominator 0 for pass/fail rate
        {"enrollment_id": 5, "student_id": 15, "class_id": 200, "enrollment_status": "ENROLLED"},
    ]
    grades = [
        # Multiple grade rows for enrollment 1: old F, latest B -> must pick latest (PASS)
        {
            "enrollment_grade_id": 1,
            "enrollment_id": 1,
            "total_score": 3.0,
            "letter_grade": "F",
            "registration_date": "2025-12-01",
        },
        {
            "enrollment_grade_id": 2,
            "enrollment_id": 1,
            "total_score": 7.5,
            "letter_grade": "B",
            "registration_date": "2025-12-10",
        },
        # Enrollment 2: FAIL (score 3.5, no letter grade)
        {
            "enrollment_grade_id": 3,
            "enrollment_id": 2,
            "total_score": 3.5,
            "letter_grade": None,
            "registration_date": "2025-12-10",
        },
        # Enrollment 3: pending (total_score None -> NOT 0, NOT failed)
        {
            "enrollment_grade_id": 4,
            "enrollment_id": 3,
            "total_score": None,
            "letter_grade": None,
            "registration_date": None,
        },
        # Enrollment 5: pending (total_score None)
        {
            "enrollment_grade_id": 5,
            "enrollment_id": 5,
            "total_score": None,
            "letter_grade": None,
            "registration_date": None,
        },
    ]

    rows = compute_course_performance_rows(
        owner_department_id=100,
        courses=courses,
        semesters=semesters,
        classes=classes,
        enrollments=enrollments,
        grades=grades,
    )
    by_code = {r.course_code: r for r in rows}

    cs = by_code["CS101"]
    assert cs.total_enrollments == 3
    assert cs.graded_count == 2
    assert cs.passed_count == 1
    assert cs.failed_count == 1
    assert cs.pending_count == 1
    assert cs.pass_rate == Decimal("50.0")
    assert cs.failure_rate == Decimal("50.0")
    assert cs.grade_completion_rate == Decimal("66.67")

    math = by_code["MATH101"]
    assert math.total_enrollments == 1
    assert math.graded_count == 0
    assert math.pending_count == 1
    assert math.pass_rate is None
    assert math.failure_rate is None
    assert math.grade_completion_rate == Decimal("0.0")


def test_build_course_performance_mart_lineage() -> None:
    build = build_course_performance_mart(
        owner_department_id=100,
        sources=_valid_sources(),
        courses=[{"course_id": 1, "course_code": "CS101", "course_name": "Intro CS"}],
        semesters=[{"semester_id": 10, "semester_code": "2025-HK1", "academic_year": "2025-2026"}],
        classes=[{"class_id": 100, "course_id": 1, "semester_id": 10}],
        enrollments=[
            {"enrollment_id": 1, "student_id": 11, "class_id": 100, "enrollment_status": "ENROLLED"}
        ],
        grades=[{"enrollment_grade_id": 1, "enrollment_id": 1, "total_score": 8.0, "letter_grade": "A"}],
    )
    assert build.mart_snapshot_id
    assert build.source_gold_snapshot_ids == ("gold-snap-cat-1", "gold-snap-grd-1")
    assert build.source_dataset_ids == (10, 11)
    assert len(build.rows) == 1


class _FakeMappingsResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> tuple[int] | None:
        return (1,) if self._rows else None


class _FakeMartSession:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        if "SELECT 1 FROM" in str(statement):
            return _FakeMappingsResult([{"one": 1}] if self._rows else [])
        return _FakeMappingsResult(self._rows)


@pytest.mark.asyncio
async def test_get_course_performance_tool_and_unauthorized_domain() -> None:
    hr_auth = AIAuthContext(
        user_id=2,
        roles=frozenset({RoleCode.HR_MANAGER}),
        allowed_domains=frozenset({"hr"}),
        department_ids=frozenset({200}),
        allowed_dataset_ids=frozenset({20}),
    )
    with pytest.raises(AppException) as exc:
        await execute_analytics_tool(
            _FakeMartSession([]),  # type: ignore[arg-type]
            hr_auth,
            AnalyticsQueryRequest(
                tool_name="get_course_performance",
                arguments={"academic_year": "2025-2026", "semester_code": "2025-HK1"},
            ),
            request_id="req-hr-denied",
        )
    assert exc.value.code == "FORBIDDEN"

    acad_auth = AIAuthContext(
        user_id=1,
        roles=frozenset({RoleCode.ACADEMIC_MANAGER}),
        allowed_domains=frozenset({"academic"}),
        department_ids=frozenset({100}),
        allowed_dataset_ids=frozenset({10, 11}),
    )
    mart_row = {
        "owner_department_id": 100,
        "course_code": "CS101",
        "course_name": "Intro CS",
        "semester_code": "2025-HK1",
        "academic_year": "2025-2026",
        "total_enrollments": 3,
        "graded_count": 2,
        "passed_count": 1,
        "failed_count": 1,
        "pending_count": 1,
        "pass_rate": Decimal("50.00"),
        "failure_rate": Decimal("50.00"),
        "grade_completion_rate": Decimal("66.67"),
        "mart_snapshot_id": "mart-snap-001",
        "source_gold_snapshot_ids": ["gold-snap-cat-1", "gold-snap-grd-1"],
        "source_dataset_ids": [10, 11],
        "recipe_version": "course-performance-mart-v1",
        "published_at": datetime.now(UTC) - timedelta(hours=1),
        "quality_limitations": [],
    }
    resp = await execute_analytics_tool(
        _FakeMartSession([mart_row]),  # type: ignore[arg-type]
        acad_auth,
        AnalyticsQueryRequest(
            tool_name="get_course_performance",
            arguments={"academic_year": "2025-2026", "semester_code": "2025-HK1"},
        ),
        request_id="req-cp-1",
    )
    assert resp.status == PublicationGateStatus.AVAILABLE
    assert resp.data[0]["course_code"] == "CS101"
    assert resp.data[0]["pass_rate"] == 50.0
    assert resp.evidence[0].dataset_key == "gold.course_performance"
    assert resp.evidence[0].gold_snapshot_id == "mart-snap-001"
