"""What-if Scenario Analysis Engine (Phase 7.3).

- Bắt buộc gắn nhãn `SCENARIO_ASSUMPTION`, phân biệt rõ kịch bản giả định với dự báo (Prediction).
- Không thay đổi dữ liệu Gold hay dữ liệu production.
- Baseline PHẢI do Backend truy xuất từ tầng Gold được cấp quyền, không tin baseline từ client.
- Không nhận arbitrary formula hay SQL từ client.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access import AIAuthContext
from app.modules.ai.decision_engine.schemas import ValueSource
from app.modules.ai.decision_engine.statistics import percentage_point_diff, safe_percentage
from app.modules.ai.gold_access.connection import ai_gold_readonly_session
from app.modules.ai.gold_access.evidence import EvidenceItem
from app.modules.ai.tools.academic_tools import CoursePerformanceArgs, get_course_performance
from app.modules.ai.tools.admissions_tools import (
    AdmissionStatusSummaryArgs,
    get_admission_status_summary,
)


@dataclass(frozen=True)
class WhatIfScenarioSpec:
    scenario_id: str
    use_case_id: str
    domain: str
    allowed_roles: frozenset[RoleCode]
    required_baseline_metrics: tuple[str, ...]
    parameter_ranges: dict[str, tuple[float, float]]
    formula_description: str
    assumptions: tuple[str, ...]
    limitations: tuple[str, ...]


WHAT_IF_SCENARIO_REGISTRY: dict[str, WhatIfScenarioSpec] = {
    "academic_pending_grade_outcome": WhatIfScenarioSpec(
        scenario_id="academic_pending_grade_outcome",
        use_case_id="academic_course_review",
        domain="academic",
        allowed_roles=frozenset({RoleCode.ACADEMIC_MANAGER, RoleCode.VIEWER}),
        required_baseline_metrics=(
            "passed_count",
            "failed_count",
            "pending_count",
            "total_enrollments",
        ),
        parameter_ranges={"assumed_pending_pass_pct": (0.0, 100.0)},
        formula_description=(
            "projected_passed = passed_count + round(pending_count * assumed_pending_pass_pct / 100); "
            "projected_failed = failed_count + (pending_count - added_passed)."
        ),
        assumptions=(
            "SCENARIO_ASSUMPTION: Giả định toàn bộ lượt pending được chấm điểm và đạt theo tỷ lệ giả định.",
            "Đây là kịch bản giả định (what-if), KHÔNG phải dự báo thống kê hay Machine Learning.",
        ),
        limitations=(
            "Không phản ánh phân bố điểm thực tế của nhóm pending; không thay đổi dữ liệu Gold.",
        ),
    ),
    "admissions_pending_processing": WhatIfScenarioSpec(
        scenario_id="admissions_pending_processing",
        use_case_id="admissions_review",
        domain="admissions",
        allowed_roles=frozenset({RoleCode.ADMISSIONS_MANAGER, RoleCode.VIEWER}),
        required_baseline_metrics=("pending_count", "total_count"),
        parameter_ranges={"processed_pending_pct": (0.0, 100.0)},
        formula_description=(
            "remaining_pending = pending_count - round(pending_count * processed_pending_pct / 100)."
        ),
        assumptions=(
            "SCENARIO_ASSUMPTION: Giả định tỷ lệ hồ sơ PENDING được xử lý hoàn tất trong đợt xét tuyển.",
            "Đây là kịch bản giả định, KHÔNG dự báo tỷ lệ trúng tuyển hay xác nhận nhập học.",
        ),
        limitations=(
            "Thiếu dữ liệu chỉ tiêu (admission_quota) và xác nhận nhập học (enrollment_status).",
        ),
    ),
}


class WhatIfRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    scenario_id: str = Field(min_length=1, max_length=100)
    entity_filters: dict[str, Any] = Field(default_factory=dict)
    parameters: dict[str, float] = Field(default_factory=dict)


class WhatIfResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    scenario_id: str
    status: str  # COMPUTED | INSUFFICIENT_BASELINE
    value_source: ValueSource = ValueSource.SCENARIO_ASSUMPTION
    baseline_metrics: dict[str, Any]
    scenario_parameters: dict[str, float]
    computed_results: dict[str, Any]
    differences: dict[str, Any]
    assumptions: list[str]
    supporting_evidence: list[EvidenceItem]
    limitations: list[str]
    requires_human_review: bool = True


def _validate_parameters(spec: WhatIfScenarioSpec, params: dict[str, float]) -> dict[str, float]:
    validated: dict[str, float] = {}
    for key, (low, high) in spec.parameter_ranges.items():
        if key not in params:
            raise AppException(
                f"Thiếu tham số kịch bản bắt buộc '{key}'.",
                code="INVALID_SCENARIO_PARAMETERS",
                status_code=422,
            )
        val = float(params[key])
        if val < low or val > high:
            raise AppException(
                f"Tham số '{key}' phải nằm trong khoảng [{low}, {high}].",
                code="INVALID_SCENARIO_PARAMETERS",
                status_code=422,
            )
        validated[key] = val
    return validated


async def run_what_if_scenario(
    *,
    auth: AIAuthContext,
    payload: WhatIfRequest,
    request_id: str,
    session: AsyncSession | None = None,
) -> WhatIfResponse:
    """Thực thi kịch bản What-if trên baseline thực tế lấy từ Gold (không tin baseline từ client)."""
    spec = WHAT_IF_SCENARIO_REGISTRY.get(payload.scenario_id)
    if spec is None:
        raise AppException(
            f"Kịch bản What-if '{payload.scenario_id}' không được hỗ trợ.",
            code="UNSUPPORTED_SCENARIO",
            status_code=400,
        )
    if not (auth.roles & spec.allowed_roles):
        raise AppException(
            f"Bạn không có quyền chạy kịch bản What-if '{payload.scenario_id}'.",
            code="FORBIDDEN",
            status_code=403,
        )
    auth.require_domain(spec.domain)
    params = _validate_parameters(spec, payload.parameters)

    async def _exec(db: AsyncSession) -> WhatIfResponse:
        if payload.scenario_id == "academic_pending_grade_outcome":
            ay = payload.entity_filters.get("academic_year")
            sem = payload.entity_filters.get("semester_code")
            cc = payload.entity_filters.get("course_code")
            if not ay or not sem or not cc:
                raise AppException(
                    "Cần cung cấp academic_year, semester_code và course_code trong entity_filters.",
                    code="INVALID_SCENARIO_PARAMETERS",
                    status_code=422,
                )
            res, rows = await get_course_performance(
                db,
                auth,
                CoursePerformanceArgs(
                    academic_year=str(ay), semester_code=str(sem), course_code=str(cc)
                ),
            )
            if not rows:
                return WhatIfResponse(
                    request_id=request_id,
                    scenario_id=spec.scenario_id,
                    status="INSUFFICIENT_BASELINE",
                    baseline_metrics={},
                    scenario_parameters=params,
                    computed_results={},
                    differences={},
                    assumptions=list(spec.assumptions),
                    supporting_evidence=res.evidence,
                    limitations=list(spec.limitations)
                    + ["Không tìm thấy baseline trong gold.course_performance."],
                )
            row = rows[0]
            passed = int(row["passed_count"])
            failed = int(row["failed_count"])
            pending = int(row["pending_count"])
            total = int(row["total_enrollments"])
            base_pass_rate = row["pass_rate"]
            base_fail_rate = row["failure_rate"]

            added_passed = round(pending * params["assumed_pending_pass_pct"] / 100.0)
            added_failed = pending - added_passed
            proj_passed = passed + added_passed
            proj_failed = failed + added_failed
            proj_eval = proj_passed + proj_failed
            proj_pass_rate = safe_percentage(proj_passed, proj_eval)
            proj_fail_rate = safe_percentage(proj_failed, proj_eval)

            return WhatIfResponse(
                request_id=request_id,
                scenario_id=spec.scenario_id,
                status="COMPUTED",
                baseline_metrics={
                    "course_code": row["course_code"],
                    "passed_count": passed,
                    "failed_count": failed,
                    "pending_count": pending,
                    "total_enrollments": total,
                    "pass_rate": base_pass_rate,
                    "failure_rate": base_fail_rate,
                },
                scenario_parameters=params,
                computed_results={
                    "projected_passed_count": proj_passed,
                    "projected_failed_count": proj_failed,
                    "projected_pass_rate": proj_pass_rate,
                    "projected_failure_rate": proj_fail_rate,
                },
                differences={
                    "pass_rate_delta_pp": percentage_point_diff(proj_pass_rate, base_pass_rate),
                    "failure_rate_delta_pp": percentage_point_diff(proj_fail_rate, base_fail_rate),
                },
                assumptions=list(spec.assumptions),
                supporting_evidence=res.evidence,
                limitations=list(spec.limitations) + list(res.limitations),
            )

        # admissions_pending_processing
        res, rows = await get_admission_status_summary(db, auth, AdmissionStatusSummaryArgs())
        if not rows:
            return WhatIfResponse(
                request_id=request_id,
                scenario_id=spec.scenario_id,
                status="INSUFFICIENT_BASELINE",
                baseline_metrics={},
                scenario_parameters=params,
                computed_results={},
                differences={},
                assumptions=list(spec.assumptions),
                supporting_evidence=res.evidence,
                limitations=list(spec.limitations)
                + ["Không tìm thấy baseline trong gold.admissions_summary."],
            )
        pending_cnt = sum(
            int(r["record_count"])
            for r in rows
            if str(r.get("group_value")).upper() in ("PENDING", "SUBMITTED")
        )
        total_cnt = sum(int(r["record_count"]) for r in rows)
        base_share = safe_percentage(pending_cnt, total_cnt)
        processed = round(pending_cnt * params["processed_pending_pct"] / 100.0)
        rem_pending = pending_cnt - processed
        proj_share = safe_percentage(rem_pending, total_cnt)
        return WhatIfResponse(
            request_id=request_id,
            scenario_id=spec.scenario_id,
            status="COMPUTED",
            baseline_metrics={
                "pending_count": pending_cnt,
                "total_count": total_cnt,
                "pending_share_pct": base_share,
            },
            scenario_parameters=params,
            computed_results={
                "remaining_pending_count": rem_pending,
                "projected_pending_share_pct": proj_share,
            },
            differences={"pending_share_delta_pp": percentage_point_diff(proj_share, base_share)},
            assumptions=list(spec.assumptions),
            supporting_evidence=res.evidence,
            limitations=list(spec.limitations) + list(res.limitations),
        )

    if session is not None:
        return await _exec(session)
    async with ai_gold_readonly_session() as gold_session:
        return await _exec(gold_session)
