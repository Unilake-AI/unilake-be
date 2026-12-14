"""Bộ điều phối AI Analytics thống nhất (Phase 3: ToolRegistry + Authorization Gate + Multi-Domain Tools)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.ai.access import AIAuthContext
from app.modules.ai.access.role_policy import DataSourceClass
from app.modules.ai.access.tool_permission import (
    TOOL_REGISTRY,
    authorize_tool_execution,
    is_tool_authorized,
)
from app.modules.ai.gold_access.connection import ai_gold_readonly_session
from app.modules.ai.governance_access.connection import ai_gov_readonly_session
from app.modules.ai.schemas import (
    AIContextResponse,
    AnalyticsQueryRequest,
    AnalyticsQueryResponse,
)
from app.modules.ai.tools.academic_tools import (
    AcademicEntityCountsArgs,
    CoursePerformanceArgs,
    DiagnoseCourseFailureArgs,
    StudentDistributionArgs,
    diagnose_course_failure,
    get_academic_entity_counts,
    get_course_performance,
    get_student_distribution,
    recommend_course_review,
)
from app.modules.ai.tools.admissions_tools import (
    AdmissionStatusSummaryArgs,
    ApplicationDistributionArgs,
    get_admission_status_summary,
    get_application_distribution,
    recommend_admissions_review,
)
from app.modules.ai.tools.executive_tools import (
    CrossDomainOverviewArgs,
    ExecutiveReviewArgs,
    get_cross_domain_overview,
    recommend_executive_review,
)
from app.modules.ai.tools.governance_tools import (
    GovernanceScopedArgs,
    get_data_quality_summary,
    get_dataset_lineage,
    get_dataset_publication_status,
    get_quarantine_summary,
    recommend_dataset_review,
    recommend_staff_data_review,
)
from app.modules.ai.tools.hr_tools import (
    AssignmentDistributionArgs,
    EmployeeDistributionArgs,
    HRReviewArgs,
    LecturerDistributionArgs,
    get_assignment_distribution,
    get_employee_distribution,
    get_lecturer_distribution,
    recommend_hr_review,
)
from app.modules.ai.tools.system_tools import (
    SystemPipelineArgs,
    SystemWorkerArgs,
    get_failed_jobs_summary,
    get_pipeline_health,
    get_worker_health,
    recommend_system_review,
)

ToolHandler = Callable[
    [AsyncSession, AIAuthContext, Any],
    Awaitable[tuple[Any, list[dict[str, Any]]]],
]

_TOOL_DISPATCH: dict[str, tuple[type[BaseModel], ToolHandler]] = {
    "get_student_distribution": (StudentDistributionArgs, get_student_distribution),
    "get_academic_entity_counts": (AcademicEntityCountsArgs, get_academic_entity_counts),
    "get_course_performance": (CoursePerformanceArgs, get_course_performance),
    "recommend_course_review": (CoursePerformanceArgs, recommend_course_review),
    "diagnose_course_failure": (DiagnoseCourseFailureArgs, diagnose_course_failure),
    "get_application_distribution": (ApplicationDistributionArgs, get_application_distribution),
    "get_admission_status_summary": (AdmissionStatusSummaryArgs, get_admission_status_summary),
    "recommend_admissions_review": (AdmissionStatusSummaryArgs, recommend_admissions_review),
    "get_employee_distribution": (EmployeeDistributionArgs, get_employee_distribution),
    "get_lecturer_distribution": (LecturerDistributionArgs, get_lecturer_distribution),
    "get_assignment_distribution": (AssignmentDistributionArgs, get_assignment_distribution),
    "recommend_hr_review": (HRReviewArgs, recommend_hr_review),
    "get_cross_domain_overview": (CrossDomainOverviewArgs, get_cross_domain_overview),
    "recommend_executive_review": (ExecutiveReviewArgs, recommend_executive_review),
    "get_data_quality_summary": (GovernanceScopedArgs, get_data_quality_summary),
    "get_quarantine_summary": (GovernanceScopedArgs, get_quarantine_summary),
    "get_dataset_publication_status": (GovernanceScopedArgs, get_dataset_publication_status),
    "get_dataset_lineage": (GovernanceScopedArgs, get_dataset_lineage),
    "recommend_dataset_review": (GovernanceScopedArgs, recommend_dataset_review),
    "recommend_staff_data_review": (GovernanceScopedArgs, recommend_staff_data_review),
    "get_pipeline_health": (SystemPipelineArgs, get_pipeline_health),
    "get_worker_health": (SystemWorkerArgs, get_worker_health),
    "get_failed_jobs_summary": (SystemPipelineArgs, get_failed_jobs_summary),
    "recommend_system_review": (SystemPipelineArgs, recommend_system_review),
}


def tool_args_model(tool_name: str) -> type[BaseModel] | None:
    """Model tham số của tool (dùng để sinh JSON schema cho LLM Function Calling)."""
    entry = _TOOL_DISPATCH.get(tool_name)
    return entry[0] if entry else None


def build_ai_context_response(auth: AIAuthContext) -> AIContextResponse:
    """Đóng gói phạm vi AI an toàn cho Frontend (không lộ credentials hay metadata nội bộ)."""
    tool_availability = {
        name: spec.availability_status.value
        for name, spec in TOOL_REGISTRY.items()
        if is_tool_authorized(auth, spec)
    }
    return AIContextResponse(
        roles=sorted(r.value for r in auth.roles),
        allowed_domains=sorted(auth.allowed_domains),
        allowed_capabilities=sorted(c.value for c in auth.allowed_capabilities),
        allowed_tools=list(auth.allowed_tools),
        allowed_data_sources=sorted(s.value for s in auth.allowed_data_sources),
        tool_availability=tool_availability,
    )


async def execute_analytics_tool(
    session: AsyncSession | None,
    auth: AIAuthContext,
    payload: AnalyticsQueryRequest,
    *,
    request_id: str,
) -> AnalyticsQueryResponse:
    """Xác thực quyền qua ToolRegistry + Authorization Gate rồi thực thi đúng boundary DB."""
    spec = authorize_tool_execution(auth, payload.tool_name)

    entry = _TOOL_DISPATCH.get(payload.tool_name)
    if entry is None:
        raise AppException(
            f"Tool '{payload.tool_name}' chưa được triển khai.",
            code="UNSUPPORTED",
            status_code=501,
        )

    args_model, handler = entry
    try:
        validated_args = args_model.model_validate(payload.arguments)
    except ValidationError as exc:
        raise AppException(
            f"Tham số không hợp lệ cho tool '{payload.tool_name}': {exc.errors()[0]['msg']}",
            code="INVALID_TOOL_ARGUMENTS",
            status_code=422,
        ) from exc

    if session is not None:
        query_result, data = await handler(session, auth, validated_args)
    elif spec.data_source_class == DataSourceClass.BUSINESS_GOLD:
        async with ai_gold_readonly_session() as gold_session:
            query_result, data = await handler(gold_session, auth, validated_args)
    else:
        async with ai_gov_readonly_session() as gov_session:
            query_result, data = await handler(gov_session, auth, validated_args)

    from app.modules.ai.decision_engine.recommendation import compose_decision_support

    decision_support = compose_decision_support(
        tool_name=payload.tool_name,
        source_status=query_result.status.value,
        data=data,
        evidence=query_result.evidence,
        limitations=list(query_result.limitations),
    )

    from app.modules.ai.decision_engine.decision_card import build_decision_card

    decision_card = build_decision_card(
        tool_name=payload.tool_name,
        source_status=query_result.status.value,
        rows=query_result.rows,
        data=data,
        limitations=list(query_result.limitations),
        decision_support=decision_support,
    )

    return AnalyticsQueryResponse(
        request_id=request_id,
        status=query_result.status,
        data=data,
        evidence=query_result.evidence,
        limitations=list(query_result.limitations),
        decision_support=decision_support,
        decision_card=decision_card,
    )
