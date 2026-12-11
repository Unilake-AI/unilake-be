"""Router API cho UniLake AI (GET /context & POST /analytics/query)."""

from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request

from app.core.exceptions import AppException
from app.core.responses import COMMON_ERROR_RESPONSES
from app.modules.ai.access import AIAuthContext, get_ai_auth_context
from app.modules.ai.decision_engine.what_if import (
    WhatIfRequest,
    WhatIfResponse,
    run_what_if_scenario,
)
from app.modules.ai.orchestration.orchestrator import run_ai_chat
from app.modules.ai.schemas import (
    AIChatRequest,
    AIChatResponse,
    AIContextResponse,
    AnalyticsQueryRequest,
    AnalyticsQueryResponse,
)
from app.modules.ai.service import build_ai_context_response, execute_analytics_tool

router = APIRouter(prefix="/ai", tags=["ai"], responses=COMMON_ERROR_RESPONSES)

_USE_CASE_TO_TOOL: dict[str, str] = {
    "academic_course_review": "recommend_course_review",
    "admissions_review": "recommend_admissions_review",
    "hr_review": "recommend_hr_review",
    "governance_dataset_review": "recommend_dataset_review",
    "staff_data_review": "recommend_staff_data_review",
    "system_review": "recommend_system_review",
    "executive_review": "recommend_executive_review",
}


@router.get("/context", response_model=AIContextResponse)
async def get_ai_context(
    auth: AIAuthContext = Depends(get_ai_auth_context),
) -> AIContextResponse:
    """Trả về phạm vi quyền AI của người dùng hiện tại cho Frontend."""
    return build_ai_context_response(auth)


@router.get("/recommendations", response_model=AnalyticsQueryResponse)
async def get_ai_recommendations(
    request: Request,
    use_case_id: str = Query(min_length=1, max_length=100),
    academic_year: str | None = Query(default=None, max_length=30),
    semester_code: str | None = Query(default=None, max_length=50),
    course_code: str | None = Query(default=None, max_length=50),
    domain: str | None = Query(default=None, max_length=30),
    dataset_id: int | None = Query(default=None, gt=0),
    limit: int = Query(default=50, ge=1, le=200),
    auth: AIAuthContext = Depends(get_ai_auth_context),
) -> AnalyticsQueryResponse:
    """Unified Recommendation API theo use_case_id & quyền của user (không nhận role/weights từ client)."""
    tool_name = _USE_CASE_TO_TOOL.get(use_case_id)
    if tool_name is None:
        raise AppException(
            f"Use case khuyến nghị '{use_case_id}' chưa được hỗ trợ.",
            code="UNSUPPORTED_USE_CASE",
            status_code=400,
        )

    args: dict[str, object] = {"limit": limit}
    if use_case_id == "academic_course_review":
        if academic_year:
            args["academic_year"] = academic_year
        if semester_code:
            args["semester_code"] = semester_code
        if course_code:
            args["course_code"] = course_code
    elif use_case_id == "executive_review":
        if academic_year:
            args["academic_year"] = academic_year
        if semester_code:
            args["semester_code"] = semester_code
    elif use_case_id in ("admissions_review", "hr_review"):
        if dataset_id is not None:
            args["dataset_id"] = dataset_id
    elif use_case_id in ("governance_dataset_review", "staff_data_review"):
        if domain:
            args["domain"] = domain
        if dataset_id is not None:
            args["dataset_id"] = dataset_id
    elif use_case_id == "system_review":
        if domain:
            args["domain"] = domain

    request_id = getattr(request.state, "request_id", None) or str(uuid4())
    return await execute_analytics_tool(
        None,
        auth,
        AnalyticsQueryRequest(tool_name=tool_name, arguments=args),
        request_id=request_id,
    )


@router.post("/analytics/query", response_model=AnalyticsQueryResponse)
async def query_ai_analytics(
    payload: AnalyticsQueryRequest,
    request: Request,
    # auth được xác thực từ JWT + DB live; service tự chọn ai_gold_reader hoặc ai_governance_reader theo tool
    auth: AIAuthContext = Depends(get_ai_auth_context),
) -> AnalyticsQueryResponse:
    """Thực thi Analytics / Governance / System Tool đã được phê duyệt qua ToolRegistry."""
    request_id = getattr(request.state, "request_id", None) or str(uuid4())
    return await execute_analytics_tool(
        None,
        auth,
        payload,
        request_id=request_id,
    )


@router.post("/chat", response_model=AIChatResponse)
async def chat_with_ai(
    payload: AIChatRequest,
    request: Request,
    auth: AIAuthContext = Depends(get_ai_auth_context),
) -> AIChatResponse:
    """Unified AI Chat tiếng Việt có Function Calling, phân quyền 9 roles và Evidence Grounding."""
    request_id = getattr(request.state, "request_id", None) or str(uuid4())
    return await run_ai_chat(
        auth=auth,
        payload=payload,
        request_id=request_id,
    )


@router.post("/what-if", response_model=WhatIfResponse)
async def simulate_what_if_scenario(
    payload: WhatIfRequest,
    request: Request,
    auth: AIAuthContext = Depends(get_ai_auth_context),
) -> WhatIfResponse:
    """Mô phỏng kịch bản giả định (What-if) dựa trên baseline Gold đã xác thực (SCENARIO_ASSUMPTION)."""
    request_id = getattr(request.state, "request_id", None) or str(uuid4())
    return await run_what_if_scenario(
        auth=auth,
        payload=payload,
        request_id=request_id,
    )
