"""Academic Analytics & Decision Tools backed exclusively by published Gold views."""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.ai.access import AIAuthContext
from app.modules.ai.gold_access.repository import (
    GoldQueryResult,
    query_academic_entity_counts,
    query_course_class_performance,
    query_course_performance_mart,
    query_gold_metric,
)

logger = logging.getLogger(__name__)

StudentDistributionGroupBy = Literal[
    "gender",
    "student_status",
    "program_id",
    "admission_year_id",
]

_GROUP_BY_TO_METRIC: dict[StudentDistributionGroupBy, str] = {
    "gender": "record_count_by_gender",
    "student_status": "record_count_by_student_status",
    "program_id": "record_count_by_program_id",
    "admission_year_id": "record_count_by_admission_year_id",
}


class StudentDistributionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    group_by: StudentDistributionGroupBy
    dataset_id: int | None = Field(default=None, gt=0)
    scope: str | None = Field(default=None, min_length=1, max_length=120)
    limit: int = Field(default=100, ge=1, le=500)


async def get_student_distribution(
    session: AsyncSession,
    auth: AIAuthContext,
    args: StudentDistributionArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Trả về phân bố sinh viên theo từng scope từ `gold.academic_summary`."""
    metric = _GROUP_BY_TO_METRIC[args.group_by]
    query_result = await query_gold_metric(
        session,
        auth,
        dataset_key="gold.academic_summary",
        entity="student",
        metric=metric,
        dimension=args.group_by,
        dataset_id=args.dataset_id,
        scope=args.scope,
        counting_unit="student_records_per_scope",
        limit=args.limit,
    )
    data = [
        {
            "dataset_id": int(row["dataset_id"]),
            "scope": str(row["scope"]),
            "group_by": args.group_by,
            "group_value": (row.get("dimensions") or {}).get(args.group_by),
            "record_count": int(row["value"]),
            "gold_snapshot_id": str(row["gold_snapshot_id"]),
            "published_at": row["finished_at"],
        }
        for row in query_result.rows
    ]
    return query_result, data


AcademicEntityName = Literal[
    "student",
    "class",
    "enrollment",
    "semester",
    "course",
    "faculty",
    "major",
    "program",
    "import_academic_faculty_v2",
    "import_academic_major_v2",
    "import_academic_program_v1",
]

# Tên thực thể trong mart đếm mã không trùng `gold.academic_entity_counts`.
_MART_ENTITY: dict[str, str] = {
    "student": "student",
    "class": "class",
    "enrollment": "enrollment",
    "semester": "semester",
    "course": "course",
    "faculty": "faculty",
    "major": "major",
    "program": "program",
    "import_academic_faculty_v2": "faculty",
    "import_academic_major_v2": "major",
    "import_academic_program_v1": "program",
}
# Tên tương ứng trong `gold.academic_summary` (số dòng theo từng file, dùng khi mart chưa có).
_SUMMARY_ENTITY: dict[str, str] = {
    "faculty": "import_academic_faculty_v2",
    "major": "import_academic_major_v2",
    "program": "import_academic_program_v1",
}


class AcademicEntityCountsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    entity: AcademicEntityName
    dataset_id: int | None = Field(default=None, gt=0)
    scope: str | None = Field(default=None, min_length=1, max_length=120)
    limit: int = Field(default=100, ge=1, le=500)


async def get_academic_entity_counts(
    session: AsyncSession,
    auth: AIAuthContext,
    args: AcademicEntityCountsArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Số lượng thực thể Đào tạo.

    Ưu tiên `gold.academic_entity_counts` (đếm mã không trùng trên mọi file đã công bố của phòng).
    Khi mart chưa có, trả về số bản ghi theo từng file từ `gold.academic_summary`.
    """
    mart_entity = _MART_ENTITY.get(args.entity)
    if mart_entity is not None and args.dataset_id is None and args.scope is None:
        try:
            mart = await query_academic_entity_counts(session, auth, entity=mart_entity)
        except AppException as exc:
            if exc.code != "SOURCE_UNAVAILABLE":
                raise
            logger.warning("Mart số lượng Đào tạo chưa sẵn sàng; dùng số liệu theo từng file.")
        else:
            if mart.rows:
                return mart, [
                    {
                        "entity": mart_entity,
                        "record_count": int(row["distinct_count"]),
                        "distinct": True,
                        "source_upload_count": int(row["source_upload_count"]),
                        "published_at": row["published_at"],
                    }
                    for row in mart.rows
                ]

    summary_entity = _SUMMARY_ENTITY.get(args.entity, args.entity)
    query_result = await query_gold_metric(
        session,
        auth,
        dataset_key="gold.academic_summary",
        entity=summary_entity,
        metric="record_count",
        dimension=None,
        dataset_id=args.dataset_id,
        scope=args.scope,
        counting_unit=f"{summary_entity}_records_per_scope",
        limit=args.limit,
    )
    data = [
        {
            "dataset_id": int(row["dataset_id"]),
            "scope": str(row["scope"]),
            "entity": args.entity,
            "record_count": int(row["value"]),
            "gold_snapshot_id": str(row["gold_snapshot_id"]),
            "published_at": row["finished_at"],
        }
        for row in query_result.rows
    ]
    return query_result, data


class CoursePerformanceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    academic_year: str = Field(min_length=1, max_length=30)
    semester_code: str = Field(min_length=1, max_length=50)
    course_code: str | None = Field(default=None, min_length=1, max_length=50)
    limit: int = Field(default=100, ge=1, le=500)


def _float_or_none(value: Any) -> float | None:
    return float(value) if value is not None else None


async def get_course_performance(
    session: AsyncSession,
    auth: AIAuthContext,
    args: CoursePerformanceArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Trả về chỉ số kết quả học tập theo học phần từ mart đã publish `gold.course_performance`."""
    query_result = await query_course_performance_mart(
        session,
        auth,
        academic_year=args.academic_year,
        semester_code=args.semester_code,
        course_code=args.course_code,
        limit=args.limit,
    )
    data = [
        {
            "course_code": str(row["course_code"]),
            "course_name": str(row["course_name"]),
            "semester_code": str(row["semester_code"]),
            "academic_year": str(row["academic_year"]),
            "total_enrollments": int(row["total_enrollments"]),
            "graded_count": int(row["graded_count"]),
            "passed_count": int(row["passed_count"]),
            "failed_count": int(row["failed_count"]),
            "pending_count": int(row["pending_count"]),
            "pass_rate": _float_or_none(row.get("pass_rate")),
            "failure_rate": _float_or_none(row.get("failure_rate")),
            "grade_completion_rate": _float_or_none(row.get("grade_completion_rate")),
            "mart_snapshot_id": str(row["mart_snapshot_id"]),
            "published_at": row["published_at"],
        }
        for row in query_result.rows
    ]
    return query_result, data


def _fmt_pct(value: Any) -> str:
    if value is None:
        return "chưa xác định"
    return f"{float(value):g}%"


def _course_review_finding(row: dict[str, Any], rank: int) -> str:
    """Câu mô tả cho người quản lý: không dùng thuật ngữ kỹ thuật hay điểm số nội bộ."""
    name = row.get("course_name")
    label = f"{row['course_code']} ({name})" if name else str(row["course_code"])
    return (
        f"Ưu tiên {rank}: học phần {label} có {row.get('failed_count') or 0}/"
        f"{row.get('graded_count') or 0} lượt không đạt (tỷ lệ không đạt "
        f"{_fmt_pct(row.get('failure_rate'))}), đã nhập điểm {_fmt_pct(row.get('grade_completion_rate'))}."
    )


async def recommend_course_review(
    session: AsyncSession,
    auth: AIAuthContext,
    args: CoursePerformanceArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Use Case A: Xếp hạng học phần cần ưu tiên rà soát bằng WSM (60% failure_rate, 40% failed_count) + Rule Engine."""
    from app.modules.ai.decision_engine.data_gate import evaluate_data_sufficiency
    from app.modules.ai.decision_engine.evidence import extract_evidence_ids
    from app.modules.ai.decision_engine.mcda import score_and_rank_wsm
    from app.modules.ai.decision_engine.recommendation import build_recommendation
    from app.modules.ai.decision_engine.registry import DECISION_USE_CASE_REGISTRY
    from app.modules.ai.decision_engine.rule_engine import evaluate_rules
    from app.modules.ai.decision_engine.sensitivity import run_weight_sensitivity
    from app.modules.ai.gold_access.publication_gate import PublicationGateStatus

    spec = DECISION_USE_CASE_REGISTRY["academic_course_review"]
    query_result, rows = await get_course_performance(session, auth, args)

    gate = evaluate_data_sufficiency(
        source_status=query_result.status,
        rows=rows,
        policy=spec.data_sufficiency_policy,
        requested_limit=args.limit,
    )
    all_limitations = list(query_result.limitations) + list(gate.limitations)

    if not gate.eligible_rows:
        return (
            GoldQueryResult(
                status=PublicationGateStatus.NO_MATCHING_DATA
                if query_result.status == PublicationGateStatus.AVAILABLE
                else query_result.status,
                rows=query_result.rows,
                evidence=query_result.evidence,
                limitations=tuple(dict.fromkeys(all_limitations)),
                freshness_warning=query_result.freshness_warning,
            ),
            [],
        )

    ev_ids = extract_evidence_ids(query_result.evidence)
    # Chỉ xếp hạng học phần có dấu hiệu cần rà soát: có lượt không đạt hoặc vi phạm quy tắc.
    # Học phần không ai trượt và đã nhập đủ điểm không được đưa vào danh sách ưu tiên,
    # nếu không mọi học phần sẽ cùng "ưu tiên #1" với điểm 0.
    triggered_by_code: dict[str, list[Any]] = {}
    flagged: list[dict[str, Any]] = []
    for row in gate.eligible_rows:
        triggered = evaluate_rules(row, spec.rule_set, evidence_references=ev_ids)
        if triggered or int(row.get("failed_count") or 0) > 0:
            triggered_by_code[str(row["course_code"])] = triggered
            flagged.append(row)

    if not flagged:
        if gate.eligible_rows:
            all_limitations.append(
                f"Đã xét {len(gate.eligible_rows)} học phần đủ dữ liệu: không học phần nào có "
                "lượt không đạt hoặc vượt ngưỡng cảnh báo, nên chưa cần ưu tiên rà soát."
            )
        return (
            GoldQueryResult(
                status=query_result.status,
                rows=query_result.rows,
                evidence=query_result.evidence,
                limitations=tuple(dict.fromkeys(all_limitations)),
                freshness_warning=query_result.freshness_warning,
            ),
            [],
        )

    all_limitations.append(
        "Thứ tự ưu tiên dựa trên tỷ lệ không đạt (trọng số 60%) và số lượt không đạt (40%). "
        "Trọng số và ngưỡng đang ở mức thử nghiệm, chưa phải quy định chính thức."
    )
    skipped = len(gate.eligible_rows) - len(flagged)
    if skipped:
        all_limitations.append(
            f"{skipped} học phần khác không có lượt không đạt và đã nhập đủ điểm nên không nằm trong danh sách."
        )

    criteria = list(spec.evaluation_criteria)
    ranked, _ = score_and_rank_wsm(flagged, id_field="course_code", criteria=criteria)
    if len(flagged) > 1:
        sensitivity = run_weight_sensitivity(flagged, id_field="course_code", criteria=criteria)
        if any(s.top_candidate_changed for s in sensitivity):
            all_limitations.append(
                "Khi thay đổi nhẹ trọng số, học phần đứng đầu có thể đổi thứ hạng."
            )

    row_by_code = {str(r["course_code"]): r for r in flagged}
    recommendations: list[dict[str, Any]] = []
    for scored in ranked:
        row = row_by_code[scored.target_id]
        triggered = triggered_by_code[scored.target_id]
        rec = build_recommendation(
            use_case_id=spec.use_case_id,
            domain=spec.domain,
            target_object={
                "course_code": row["course_code"],
                "course_name": row["course_name"],
                "academic_year": row["academic_year"],
                "semester_code": row["semester_code"],
            },
            finding=_course_review_finding(row, scored.rank),
            policy_version=spec.policy_version,
            triggered_rules=triggered,
            evidence_references=ev_ids,
            limitations=list(dict.fromkeys(all_limitations)),
            scored=scored,
        )
        recommendations.append(rec.model_dump())

    return (
        GoldQueryResult(
            status=query_result.status,
            rows=query_result.rows,
            evidence=query_result.evidence,
            limitations=tuple(dict.fromkeys(all_limitations)),
            freshness_warning=query_result.freshness_warning,
        ),
        recommendations,
    )


class DiagnoseCourseFailureArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    academic_year: str = Field(min_length=1, max_length=30)
    semester_code: str = Field(min_length=1, max_length=50)
    course_code: str = Field(min_length=1, max_length=50)


async def diagnose_course_failure(
    session: AsyncSession,
    auth: AIAuthContext,
    args: DiagnoseCourseFailureArgs,
) -> tuple[GoldQueryResult, list[dict[str, Any]]]:
    """Chẩn đoán tỷ lệ không đạt của học phần.

    Cấp học phần (`gold.course_performance`): so sánh cùng kỳ, tiến độ nhập điểm, bất thường IQR.
    Cấp lớp (`gold.course_class_performance`): so sánh các lớp, giảng viên phụ trách và điểm
    giữa kỳ so với cuối kỳ. Không suy diễn nhân quả, không bịa dữ liệu chuyên cần/môn tiên quyết.
    """
    from app.modules.ai.decision_engine.evidence import extract_evidence_ids
    from app.modules.ai.diagnostic_engine.anomaly_detection import detect_high_outlier_iqr
    from app.modules.ai.diagnostic_engine.class_breakdown import analyze_class_breakdown
    from app.modules.ai.diagnostic_engine.comparative_analysis import compare_target_against_peers
    from app.modules.ai.diagnostic_engine.registry import DIAGNOSTIC_USE_CASE_REGISTRY
    from app.modules.ai.diagnostic_engine.schemas import DiagnosticResult

    spec = DIAGNOSTIC_USE_CASE_REGISTRY["academic_course_failure_diagnosis"]
    # Lấy toàn bộ học phần cùng học kỳ để có ngữ cảnh so sánh ngang hàng
    sem_res, all_rows = await get_course_performance(
        session,
        auth,
        CoursePerformanceArgs(
            academic_year=args.academic_year,
            semester_code=args.semester_code,
            course_code=None,
            limit=500,
        ),
    )
    ev_ids = extract_evidence_ids(sem_res.evidence)
    target = next((r for r in all_rows if r["course_code"] == args.course_code), None)

    if target is None or target.get("failure_rate") is None:
        insuff = DiagnosticResult(
            use_case_id=spec.use_case_id,
            domain=spec.domain,
            status="INSUFFICIENT_DATA",
            target_object=args.model_dump(),
            observed_facts=[
                f"Không tìm thấy dữ liệu đánh giá đủ điều kiện cho học phần {args.course_code} "
                f"trong {args.academic_year} / {args.semester_code}."
            ],
            missing_evidence=list(spec.missing_sources)
            + ["Bản ghi gold.course_performance có failure_rate khác null cho học phần này."],
            recommended_investigations=[
                "Kiểm tra trạng thái xuất bản của mart gold.course_performance và tiến độ nhập điểm."
            ],
            evidence_references=ev_ids,
            limitations=list(sem_res.limitations),
        )
        return sem_res, [insuff.model_dump()]

    peer_rates = [r.get("failure_rate") for r in all_rows if r["course_code"] != args.course_code]
    comp = compare_target_against_peers(target["failure_rate"], peer_rates)
    outlier = detect_high_outlier_iqr(target["failure_rate"], peer_rates)

    observed_facts = [
        f"Học phần {target['course_code']} ({target['course_name']}) có {target['total_enrollments']} lượt đăng ký, "
        f"{target['graded_count']} lượt đã có điểm ({target['grade_completion_rate']}%), "
        f"{target['failed_count']} lượt không đạt (tỷ lệ không đạt {target['failure_rate']}%).",
        f"Số lượt chưa có điểm (pending): {target['pending_count']}.",
    ]

    comparative_findings: list[str] = []
    if comp["peer_count"] > 0 and comp["delta_vs_median_pp"] is not None:
        comparative_findings.append(
            f"So với trung vị {comp['peer_count']} học phần cùng kỳ ({comp['peer_median']}%), "
            f"tỷ lệ không đạt chênh lệch {comp['delta_vs_median_pp']:+.2f} điểm phần trăm."
        )
    if outlier["evaluated"] and outlier["is_high_outlier"]:
        comparative_findings.append(
            f"Phát hiện dấu hiệu bất thường (IQR upper fence = {outlier['upper_fence']}%): "
            f"học phần nằm trên ngưỡng ngoại lai của học kỳ."
        )

    class_res, class_rows = await _load_class_rows(session, auth, args)
    breakdown = analyze_class_breakdown(class_rows)
    observed_facts.extend(breakdown.observed_facts)
    comparative_findings.extend(breakdown.comparative_findings)

    associated_factors: list[str] = []
    possible_explanations: list[str] = []
    if target.get("grade_completion_rate") is not None and target["grade_completion_rate"] < 90.0:
        associated_factors.append(
            f"Tiến độ nhập điểm mới đạt {target['grade_completion_rate']}% (còn {target['pending_count']} lượt pending)."
        )
        possible_explanations.append(
            "Tỷ lệ không đạt hiện tại có thể bị lệch do chưa nhập đủ điểm cho toàn bộ lớp học phần."
        )
    associated_factors.extend(breakdown.associated_factors)
    possible_explanations.extend(breakdown.possible_explanations)

    missing_evidence: list[str] = []
    investigations = list(breakdown.recommended_investigations)
    if not breakdown.classes:
        missing_evidence.append(_CLASS_SPLIT_MISSING)
        investigations.append(
            "Kiểm tra chênh lệch kết quả giữa các lớp học phần (class_code) và giảng viên phụ trách."
        )
    if not breakdown.has_components:
        missing_evidence.append(_COMPONENT_MISSING)
        investigations.append("Rà soát phổ điểm thành phần (giữa kỳ vs cuối kỳ) và tỷ lệ vắng thi.")
    missing_evidence.extend(spec.missing_sources)
    if not associated_factors:
        associated_factors.append(
            "Tiến độ nhập điểm đã đầy đủ; chưa có số liệu theo lớp học phần và điểm thành phần "
            "để xác định yếu tố liên quan."
        )
        possible_explanations.append(
            "Sự khác biệt có thể liên quan đến độ khó học phần, phân bố điểm giữa kỳ/cuối kỳ hoặc sự chênh lệch giữa các lớp học phần (cần xác minh thêm)."
        )
    investigations.append(
        "Đối chiếu dữ liệu chuyên cần và kết quả học phần tiên quyết của sinh viên không đạt."
    )

    evidence = list(sem_res.evidence) + list(class_res.evidence if class_res else [])
    limitations = list(sem_res.limitations) + [
        note
        for note in (class_res.limitations if class_res else ())
        if note not in sem_res.limitations
    ]
    diag = DiagnosticResult(
        use_case_id=spec.use_case_id,
        domain=spec.domain,
        status="AVAILABLE",
        target_object={
            "course_code": target["course_code"],
            "course_name": target["course_name"],
            "academic_year": target["academic_year"],
            "semester_code": target["semester_code"],
        },
        observed_facts=observed_facts,
        comparative_findings=comparative_findings,
        associated_factors=associated_factors,
        possible_explanations=possible_explanations,
        missing_evidence=missing_evidence,
        recommended_investigations=list(dict.fromkeys(investigations)),
        recommended_actions=[
            "Phối hợp bộ môn rà soát đề cương, ma trận đề thi và tổ chức phụ đạo nếu cần thiết.",
        ],
        evidence_references=extract_evidence_ids(evidence),
        limitations=[
            *limitations,
            "Phân tích chẩn đoán chỉ nêu yếu tố liên quan từ dữ liệu Gold hiện có, "
            "KHÔNG khẳng định quan hệ nhân quả.",
        ],
        class_breakdown=breakdown.classes,
        component_scores=breakdown.component_scores,
    )
    result = GoldQueryResult(
        status=sem_res.status,
        rows=sem_res.rows,
        evidence=evidence,
        limitations=tuple(dict.fromkeys(limitations)),
        freshness_warning=sem_res.freshness_warning
        or bool(class_res and class_res.freshness_warning),
    )
    return result, [diag.model_dump()]


_CLASS_SPLIT_MISSING = "Phân tách theo lớp học phần (class_code) và giảng viên (class_lecturer)"
_COMPONENT_MISSING = "Phân phối điểm thành phần (midterm_score, final_score)"


async def _load_class_rows(
    session: AsyncSession,
    auth: AIAuthContext,
    args: DiagnoseCourseFailureArgs,
) -> tuple[GoldQueryResult | None, list[dict[str, Any]]]:
    """Số liệu theo lớp học phần; mart chưa sẵn sàng thì chẩn đoán vẫn chạy ở cấp học phần."""
    try:
        res = await query_course_class_performance(
            session,
            auth,
            academic_year=args.academic_year,
            semester_code=args.semester_code,
            course_code=args.course_code,
        )
    except AppException as exc:
        if exc.code != "SOURCE_UNAVAILABLE":
            raise
        logger.warning("Mart kết quả theo lớp học phần chưa sẵn sàng; chẩn đoán ở cấp học phần.")
        return None, []
    rows = [r for r in res.rows if str(r.get("course_code")) == args.course_code]
    return res, rows
