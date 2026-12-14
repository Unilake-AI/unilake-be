"""Unit & security tests for Shared Diagnostic Analytics Engine & diagnose_course_failure."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access.authorization import AIAuthContext
from app.modules.ai.access.domain_scope import AuthorizedScope
from app.modules.ai.access.role_policy import ROLE_CAPABILITIES, ROLE_DATA_SOURCES
from app.modules.ai.diagnostic_engine.anomaly_detection import detect_high_outlier_iqr
from app.modules.ai.diagnostic_engine.comparative_analysis import compare_target_against_peers
from app.modules.ai.orchestration.intent_classifier import ChatIntent, classify_intent
from app.modules.ai.schemas import AnalyticsQueryRequest
from app.modules.ai.service import execute_analytics_tool


def test_intent_classifier_distinguishes_descriptive_diagnostic_prescriptive() -> None:
    assert (
        classify_intent("Vì sao tỷ lệ trượt môn CS101 HK1 2025-2026 tăng cao?")[0]
        == ChatIntent.DIAGNOSTIC_ANALYTICS
    )
    assert (
        classify_intent("Đề xuất học phần cần ưu tiên rà soát HK1 2025-2026")[0]
        == ChatIntent.PRESCRIPTIVE_ANALYTICS
    )
    assert (
        classify_intent("Thống kê phân bố sinh viên theo trạng thái")[0]
        == ChatIntent.DESCRIPTIVE_ANALYTICS
    )


def test_comparative_analysis_and_iqr_outlier_detection() -> None:
    comp = compare_target_against_peers(45.0, [10.0, 12.0, 14.0, 16.0])
    assert comp["peer_median"] == 13.0
    assert comp["delta_vs_median_pp"] == 32.0

    outlier = detect_high_outlier_iqr(45.0, [10.0, 12.0, 14.0, 16.0])
    assert outlier["evaluated"] is True
    assert outlier["is_high_outlier"] is True


class _FakeResult:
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
        if "gold.course_class_performance" in str(statement):
            return _FakeResult([])
        if "SELECT 1 FROM" in str(statement):
            return _FakeResult([{"one": 1}] if self._rows else [])
        return _FakeResult(self._rows)


@pytest.mark.asyncio
async def test_diagnose_course_failure_structured_output_and_rbac() -> None:
    acad_mgr = AIAuthContext(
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
    now = datetime.now(UTC) - timedelta(hours=1)
    rows = [
        {
            "owner_department_id": 100,
            "course_code": code,
            "course_name": f"Course {code}",
            "semester_code": "2025-HK1",
            "academic_year": "2025-2026",
            "total_enrollments": 50,
            "graded_count": graded,
            "passed_count": graded - failed,
            "failed_count": failed,
            "pending_count": 50 - graded,
            "pass_rate": Decimal(str(round((graded - failed) * 100 / graded, 2))),
            "failure_rate": Decimal(str(round(failed * 100 / graded, 2))),
            "grade_completion_rate": Decimal(str(round(graded * 100 / 50, 2))),
            "mart_snapshot_id": "mart-1",
            "source_gold_snapshot_ids": ["g-1"],
            "source_dataset_ids": [10],
            "recipe_version": "course-performance-mart-v1",
            "published_at": now,
            "quality_limitations": [],
        }
        for code, graded, failed in [
            ("CS101", 40, 20),  # 50% fail, 80% completion (outlier + incomplete)
            ("CS102", 50, 5),  # 10%
            ("CS103", 50, 6),  # 12%
            ("CS104", 50, 7),  # 14%
            ("CS105", 50, 8),  # 16%
        ]
    ]

    resp = await execute_analytics_tool(
        _FakeMartSession(rows),  # type: ignore[arg-type]
        acad_mgr,
        AnalyticsQueryRequest(
            tool_name="diagnose_course_failure",
            arguments={
                "academic_year": "2025-2026",
                "semester_code": "2025-HK1",
                "course_code": "CS101",
            },
        ),
        request_id="req-diag-1",
    )
    diag = resp.data[0]
    assert diag["status"] == "AVAILABLE"
    assert len(diag["observed_facts"]) >= 1
    assert len(diag["comparative_findings"]) >= 1
    assert len(diag["associated_factors"]) >= 1
    assert len(diag["missing_evidence"]) >= 3  # Explicitly lists missing class/midterm/prereq data
    assert diag["requires_human_review"] is True

    # HR_MANAGER bị chặn gọi diagnose_course_failure
    hr_mgr = AIAuthContext(
        user_id=2,
        roles=frozenset({RoleCode.HR_MANAGER}),
        allowed_domains=frozenset({"hr"}),
        department_ids=frozenset({200}),
        allowed_dataset_ids=frozenset({30}),
        allowed_capabilities=ROLE_CAPABILITIES[RoleCode.HR_MANAGER],
        allowed_data_sources=ROLE_DATA_SOURCES[RoleCode.HR_MANAGER],
    )
    with pytest.raises(AppException) as exc:
        await execute_analytics_tool(
            _FakeMartSession(rows),  # type: ignore[arg-type]
            hr_mgr,
            AnalyticsQueryRequest(
                tool_name="diagnose_course_failure",
                arguments={
                    "academic_year": "2025-2026",
                    "semester_code": "2025-HK1",
                    "course_code": "CS101",
                },
            ),
            request_id="req-diag-deny",
        )
    assert exc.value.code == "FORBIDDEN"
