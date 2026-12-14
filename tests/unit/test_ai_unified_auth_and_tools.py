"""Parameterized 9-role x 6-tool-group security & multi-domain AI tests (Phase 3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access.authorization import AIAuthContext
from app.modules.ai.access.domain_scope import AuthorizedScope
from app.modules.ai.access.role_policy import ROLE_CAPABILITIES, ROLE_DATA_SOURCES
from app.modules.ai.access.tool_permission import (
    TOOL_REGISTRY,
    ToolAvailabilityStatus,
    authorize_tool_execution,
    is_tool_authorized,
)
from app.modules.ai.gold_access.publication_gate import PublicationGateStatus
from app.modules.ai.schemas import AnalyticsQueryRequest
from app.modules.ai.service import build_ai_context_response, execute_analytics_tool


def _make_auth(role: RoleCode) -> AIAuthContext:
    domain_map: dict[RoleCode, tuple[str, ...]] = {
        RoleCode.ACADEMIC_STAFF: ("academic",),
        RoleCode.ACADEMIC_MANAGER: ("academic",),
        RoleCode.ADMISSIONS_STAFF: ("admissions",),
        RoleCode.ADMISSIONS_MANAGER: ("admissions",),
        RoleCode.HR_STAFF: ("hr",),
        RoleCode.HR_MANAGER: ("hr",),
        RoleCode.VIEWER: ("academic", "admissions", "hr"),
        RoleCode.DATA_ADMIN: (),
        RoleCode.ADMIN: (),
    }
    ds_map = {"academic": frozenset({10}), "admissions": frozenset({20}), "hr": frozenset({30})}
    domains = domain_map[role]
    scopes = tuple(
        AuthorizedScope(
            role=role,
            domain=d,
            department_id=100,
            dataset_ids=ds_map[d],
            capabilities=ROLE_CAPABILITIES[role],
        )
        for d in domains
    )
    all_ds = frozenset().union(*(s.dataset_ids for s in scopes)) if scopes else frozenset()
    return AIAuthContext(
        user_id=1,
        roles=frozenset({role}),
        allowed_domains=frozenset(domains),
        department_ids=frozenset({100}) if domains else frozenset(),
        allowed_dataset_ids=all_ds,
        authorized_scopes=scopes,
        allowed_capabilities=ROLE_CAPABILITIES[role],
        allowed_data_sources=ROLE_DATA_SOURCES[role],
    )


# Ma trận kiểm thử 9 roles x 6 tool groups (academic, admissions, hr, executive, governance, system)
@pytest.mark.parametrize(
    ("role", "tool_name", "expected_authorized"),
    [
        # Staff chỉ được dùng Business Analytics cơ bản trong đúng domain của mình
        (RoleCode.ACADEMIC_STAFF, "get_student_distribution", True),
        (RoleCode.ACADEMIC_STAFF, "get_course_performance", False),  # Staff không gọi Manager Decision Tool
        (RoleCode.ACADEMIC_STAFF, "get_employee_distribution", False),  # Không chéo domain
        (RoleCode.ACADEMIC_STAFF, "get_cross_domain_overview", False),
        (RoleCode.ADMISSIONS_STAFF, "get_application_distribution", True),
        (RoleCode.ADMISSIONS_STAFF, "get_student_distribution", False),
        (RoleCode.HR_STAFF, "get_employee_distribution", True),
        (RoleCode.HR_STAFF, "get_application_distribution", False),
        # Manager chỉ trong đúng domain của phòng ban mình
        (RoleCode.ACADEMIC_MANAGER, "get_student_distribution", True),
        (RoleCode.ACADEMIC_MANAGER, "get_course_performance", True),
        (RoleCode.ACADEMIC_MANAGER, "get_application_distribution", False),
        (RoleCode.ACADEMIC_MANAGER, "get_cross_domain_overview", False),
        (RoleCode.ADMISSIONS_MANAGER, "get_admission_status_summary", True),
        (RoleCode.ADMISSIONS_MANAGER, "get_employee_distribution", False),
        (RoleCode.HR_MANAGER, "get_lecturer_distribution", True),
        (RoleCode.HR_MANAGER, "get_assignment_distribution", True),
        (RoleCode.HR_MANAGER, "get_student_distribution", False),
        # Viewer (Hiệu trưởng) được khai thác cả 3 domain Gold & Executive Overview
        (RoleCode.VIEWER, "get_cross_domain_overview", True),
        (RoleCode.VIEWER, "get_student_distribution", True),
        (RoleCode.VIEWER, "get_course_performance", True),  # Qua BUSINESS_ANALYTICS, không cần DOMAIN_DECISION_SUPPORT
        (RoleCode.VIEWER, "recommend_course_review", True),  # Qua EXECUTIVE_DECISION_SUPPORT (NOT_IMPLEMENTED)
        (RoleCode.ACADEMIC_MANAGER, "recommend_course_review", True),  # Qua DOMAIN_DECISION_SUPPORT
        (RoleCode.ACADEMIC_STAFF, "recommend_course_review", False),  # Staff không có quyền ra quyết định
        (RoleCode.VIEWER, "get_application_distribution", True),
        (RoleCode.VIEWER, "get_employee_distribution", True),
        (RoleCode.VIEWER, "get_pipeline_health", False),
        # Data Admin không mặc định đọc Business Gold KPIs
        (RoleCode.DATA_ADMIN, "get_student_distribution", False),
        (RoleCode.DATA_ADMIN, "get_cross_domain_overview", False),
        (RoleCode.DATA_ADMIN, "get_dataset_lineage", True),  # Authorized nhưng NOT_IMPLEMENTED
        # System Admin không đọc Business Gold KPIs
        (RoleCode.ADMIN, "get_student_distribution", False),
        (RoleCode.ADMIN, "get_cross_domain_overview", False),
        (RoleCode.ADMIN, "get_pipeline_health", True),  # Authorized nhưng NOT_IMPLEMENTED
    ],
)
def test_nine_roles_six_tool_groups_matrix(
    role: RoleCode,
    tool_name: str,
    expected_authorized: bool,
) -> None:
    auth = _make_auth(role)
    spec = TOOL_REGISTRY[tool_name]
    assert is_tool_authorized(auth, spec) is expected_authorized


def test_not_implemented_decision_tool_returns_501() -> None:
    viewer = _make_auth(RoleCode.VIEWER)
    # recommend_course_review đã AVAILABLE ở Phase 5.1; kiểm tra tool ngoài registry trả 400
    with pytest.raises(AppException) as exc:
        authorize_tool_execution(viewer, "nonexistent_future_tool")
    assert exc.value.code == "UNSUPPORTED_TOOL"
    assert exc.value.status_code == 400


def test_multi_role_user_cannot_combine_cross_domain_capabilities() -> None:
    # User có cả HR_MANAGER (DOMAIN_DECISION_SUPPORT trên hr) và ACADEMIC_STAFF (chỉ BUSINESS_ANALYTICS trên academic)
    # KHÔNG được phép ghép DOMAIN_DECISION_SUPPORT của HR sang gọi get_course_performance của Academic!
    multi_auth = AIAuthContext(
        user_id=99,
        roles=frozenset({RoleCode.HR_MANAGER, RoleCode.ACADEMIC_STAFF}),
        allowed_domains=frozenset({"hr", "academic"}),
        department_ids=frozenset({100, 200}),
        allowed_dataset_ids=frozenset({10, 30}),
        authorized_scopes=(
            AuthorizedScope(
                role=RoleCode.HR_MANAGER,
                domain="hr",
                department_id=200,
                dataset_ids=frozenset({30}),
                capabilities=ROLE_CAPABILITIES[RoleCode.HR_MANAGER],
            ),
            AuthorizedScope(
                role=RoleCode.ACADEMIC_STAFF,
                domain="academic",
                department_id=100,
                dataset_ids=frozenset({10}),
                capabilities=ROLE_CAPABILITIES[RoleCode.ACADEMIC_STAFF],
            ),
        ),
        allowed_capabilities=ROLE_CAPABILITIES[RoleCode.HR_MANAGER]
        | ROLE_CAPABILITIES[RoleCode.ACADEMIC_STAFF],
        allowed_data_sources=ROLE_DATA_SOURCES[RoleCode.HR_MANAGER],
    )
    assert is_tool_authorized(multi_auth, TOOL_REGISTRY["get_student_distribution"]) is True
    assert is_tool_authorized(multi_auth, TOOL_REGISTRY["get_employee_distribution"]) is True
    assert is_tool_authorized(multi_auth, TOOL_REGISTRY["get_course_performance"]) is False
    assert is_tool_authorized(multi_auth, TOOL_REGISTRY["recommend_course_review"]) is False


def test_ai_context_response_excludes_unimplemented_from_allowed_tools() -> None:
    viewer = _make_auth(RoleCode.VIEWER)
    v_resp = build_ai_context_response(viewer)
    assert "get_cross_domain_overview" in v_resp.allowed_tools
    assert "recommend_course_review" in v_resp.allowed_tools
    assert (
        v_resp.tool_availability["recommend_course_review"]
        == ToolAvailabilityStatus.AVAILABLE.value
    )
    assert sorted(v_resp.allowed_domains) == ["academic", "admissions", "hr"]

    data_admin = _make_auth(RoleCode.DATA_ADMIN)
    ctx_resp = build_ai_context_response(data_admin)
    assert "get_dataset_lineage" in ctx_resp.allowed_tools
    assert "recommend_dataset_review" in ctx_resp.allowed_tools
    assert "get_student_distribution" not in ctx_resp.allowed_tools


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> tuple[int] | None:
        return (1,) if self._rows else None


class _MultiDomainFakeSession:
    def __init__(self, rows_by_view: dict[str, list[dict[str, Any]]]) -> None:
        self._rows_by_view = rows_by_view

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(statement)
        for view, rows in self._rows_by_view.items():
            if view in sql:
                if "SELECT 1 FROM" in sql:
                    return _FakeResult([{"one": 1}] if rows else [])
                return _FakeResult(rows)
        return _FakeResult([])


@pytest.mark.asyncio
async def test_executive_cross_domain_overview_side_by_side_and_partial_availability() -> None:
    viewer = _make_auth(RoleCode.VIEWER)
    now = datetime.now(UTC) - timedelta(hours=1)
    session = _MultiDomainFakeSession(
        {
            "gold.academic_summary": [
                {
                    "dataset_id": 10,
                    "domain": "academic",
                    "scope": "academic:ds-10",
                    "gold_snapshot_id": "snap-acad-1",
                    "silver_snapshot_id": "sil-acad-1",
                    "recipe_version": "group-counts-v2",
                    "finished_at": now,
                    "entity": "student",
                    "metric": "record_count",
                    "dimensions": {},
                    "value": 500,
                }
            ],
            "gold.admissions_summary": [],  # Chưa có dữ liệu tuyển sinh -> partial availability
            "gold.hr_summary": [
                {
                    "dataset_id": 30,
                    "domain": "hr",
                    "scope": "hr:ds-30",
                    "gold_snapshot_id": "snap-hr-1",
                    "silver_snapshot_id": "sil-hr-1",
                    "recipe_version": "group-counts-v2",
                    "finished_at": now,
                    "entity": "employee",
                    "metric": "record_count",
                    "dimensions": {},
                    "value": 120,
                }
            ],
        }
    )

    resp = await execute_analytics_tool(
        session,  # type: ignore[arg-type]
        viewer,
        AnalyticsQueryRequest(tool_name="get_cross_domain_overview", arguments={}),
        request_id="req-exec-1",
    )
    assert resp.status == PublicationGateStatus.AVAILABLE
    by_domain = {d["domain"]: d for d in resp.data}
    assert by_domain["academic"]["availability_status"] == "AVAILABLE"
    assert by_domain["academic"]["gold_snapshot_ids"] == ["snap-acad-1"]
    assert by_domain["admissions"]["availability_status"] == "NO_PUBLISHED_DATA"
    assert by_domain["hr"]["availability_status"] == "AVAILABLE"
    assert by_domain["hr"]["gold_snapshot_ids"] == ["snap-hr-1"]
    assert len(resp.evidence) == 2
    assert any("KHÔNG thực hiện join liên domain" in lim for lim in resp.limitations)
