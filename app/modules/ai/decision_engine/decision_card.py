"""Thẻ quyết định (`DecisionCard`): bản tóm tắt gọn cho người ra quyết định.

Thẻ do code dựng từ kết quả công cụ, không do LLM viết. LLM chỉ diễn đạt lại kết luận của thẻ,
nên câu trả lời và thẻ hiển thị trên giao diện luôn nói cùng một điều.

Thẻ trả lời năm câu hỏi của người quản lý:
1. Kết luận là gì? (`verdict`, `headline`)
2. Căn cứ nào? (`key_facts`)
3. Có những cách xử lý nào, nên chọn cách nào? (`options`)
4. Tin được đến đâu? (`confidence`)
5. Làm gì tiếp theo, theo dõi chỉ số nào? (`next_steps`, `watch_metric`, `follow_up_questions`)
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.ai.decision_engine.registry import ACAD_FAILURE_RATE_ALERT_PCT
from app.modules.ai.decision_engine.schemas import (
    DecisionStatus,
    DecisionSupportResult,
    EvidenceStrength,
    FeasibilityStatus,
    PriorityLevel,
)
from app.modules.ai.diagnostic_engine.class_breakdown import (
    CLASS_SPREAD_THRESHOLD_PP,
    COMPONENT_GAP_THRESHOLD,
)


class DecisionVerdict(StrEnum):
    ACT_NOW = "ACT_NOW"  # Có vấn đề vượt ngưỡng cảnh báo, cần xử lý
    MONITOR = "MONITOR"  # Có dấu hiệu nhưng chưa vượt ngưỡng, nên theo dõi
    NO_ACTION = "NO_ACTION"  # Đã xét đủ dữ liệu, không có gì cần xử lý
    NEED_DATA = "NEED_DATA"  # Chưa đủ dữ liệu để kết luận


VERDICT_LABELS: dict[DecisionVerdict, str] = {
    DecisionVerdict.ACT_NOW: "Cần xử lý",
    DecisionVerdict.MONITOR: "Nên theo dõi",
    DecisionVerdict.NO_ACTION: "Chưa cần hành động",
    DecisionVerdict.NEED_DATA: "Cần bổ sung dữ liệu",
}


class KeyFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    value: str
    compare: str | None = None  # Mốc so sánh, vd "chung các học phần: 9%"
    source: str | None = None


class DecisionOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option_id: str
    title: str
    description: str = ""
    benefits: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    needs: list[str] = Field(default_factory=list)  # Điều kiện / dữ liệu cần có trước khi làm
    feasibility: str  # Nhãn tiếng Việt: "Làm được ngay", "Cần phê duyệt", ...
    owner: str | None = None
    recommended: bool = False
    why: str | None = None


class DecisionConfidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str  # Cao | Trung bình | Thấp
    reasons: list[str] = Field(default_factory=list)


class NextStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    owner: str | None = None
    timing: str | None = None
    requires_approval: bool = False
    is_suggestion: bool = True


class ChartBar(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    value: float
    display: str  # Giá trị viết sẵn, vd "41,7%"
    note: str | None = None  # vd "20/48 lượt"
    tone: str = "normal"  # danger | warning | normal | focus


class ChartReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    value: float
    tone: str = "danger"  # danger: ngưỡng cảnh báo; neutral: mức chung


class DecisionChart(BaseModel):
    """Một biểu đồ trả lời đúng câu hỏi quyết định: tiêu đề nói đo gì, takeaway nói thấy gì."""

    model_config = ConfigDict(extra="forbid")

    title: str
    takeaway: str
    unit: str = "%"
    bars: list[ChartBar]
    references: list[ChartReference] = Field(default_factory=list)
    legend: dict[str, str] = Field(default_factory=dict)  # tone -> ý nghĩa


class DecisionCard(BaseModel):
    """Phần hỗ trợ quyết định hiển thị mặc định trên giao diện."""

    model_config = ConfigDict(extra="forbid")

    use_case_id: str
    decision_question: str
    verdict: DecisionVerdict
    verdict_label: str
    headline: str
    key_facts: list[KeyFact] = Field(default_factory=list)
    chart: DecisionChart | None = None
    options: list[DecisionOption] = Field(default_factory=list)
    confidence: DecisionConfidence
    next_steps: list[NextStep] = Field(default_factory=list)
    watch_metric: str | None = None
    follow_up_questions: list[str] = Field(default_factory=list)
    requires_human_review: bool = True


_OWNER_LABELS: dict[str, str] = {
    "academic": "Trưởng phòng Đào tạo",
    "admissions": "Trưởng phòng Tuyển sinh",
    "hr": "Trưởng phòng Nhân sự",
    "executive": "Ban Giám hiệu",
    "governance": "Cán bộ quản trị dữ liệu",
    "system": "Quản trị hệ thống",
}

_FEASIBILITY_LABELS: dict[FeasibilityStatus, str] = {
    FeasibilityStatus.FEASIBLE: "Làm được ngay",
    FeasibilityStatus.REQUIRES_APPROVAL: "Cần phê duyệt trước",
    FeasibilityStatus.CONDITIONAL: "Cần thêm điều kiện",
    FeasibilityStatus.INSUFFICIENT_EVIDENCE: "Chưa đủ dữ liệu để đánh giá",
    FeasibilityStatus.INFEASIBLE: "Chưa khả thi",
}

_RECOMMENDABLE = (FeasibilityStatus.FEASIBLE, FeasibilityStatus.REQUIRES_APPROVAL)

# Mã dữ liệu trong catalog phương án -> tên nghiệp vụ hiển thị cho người dùng.
_EVIDENCE_LABELS: dict[str, str] = {
    "class_level_breakdown": "Kết quả học tập theo từng lớp học phần",
    "gold.course_performance": "Kết quả học phần đã công bố",
    "gold.admissions_summary": "Số liệu tuyển sinh đã công bố",
    "gold.hr_summary": "Số liệu nhân sự đã công bố",
}
_TECHNICAL_MARKERS = ("gold", "silver", "bronze", "dataset", "snapshot", "_")


def _business_text(text: str) -> str | None:
    """Trả về câu hiển thị được cho người dùng; câu lộ thuật ngữ kỹ thuật thì đổi tên hoặc bỏ."""
    if text in _EVIDENCE_LABELS:
        return _EVIDENCE_LABELS[text]
    lowered = text.lower()
    if any(marker in lowered for marker in _TECHNICAL_MARKERS):
        return None
    return text


def _business_list(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(t for item in items if (t := _business_text(item)) is not None))


_NEED_DATA_STATUSES = frozenset(
    {"NO_PUBLISHED_DATA", "NO_MATCHING_DATA", "SOURCE_UNAVAILABLE", "INSUFFICIENT_DATA"}
)


# --- Định dạng số -----------------------------------------------------------------------


def _pct(value: float | None) -> str:
    """Tỷ lệ phần trăm theo cách viết Việt Nam: 38,5%."""
    if value is None:
        return "chưa xác định"
    return f"{round(float(value), 1):g}".replace(".", ",") + "%"


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


# --- Dùng chung -------------------------------------------------------------------------


def _owner(domain: str) -> str:
    return _OWNER_LABELS.get(domain, "Quản lý phụ trách")


def _options_from(ds: DecisionSupportResult | None) -> list[DecisionOption]:
    if ds is None:
        return []
    options: list[DecisionOption] = []
    recommended_set = False
    for alt in ds.alternative_solutions:
        recommend = not recommended_set and alt.feasibility_status in _RECOMMENDABLE
        recommended_set = recommended_set or recommend
        needs = _business_list([*alt.preconditions, *alt.missing_evidence])
        why = None
        if recommend:
            why = (
                "Làm được ngay với dữ liệu hiện có."
                if alt.feasibility_status == FeasibilityStatus.FEASIBLE
                else "Có đủ căn cứ dữ liệu; cần cấp có thẩm quyền phê duyệt trước khi làm."
            )
        options.append(
            DecisionOption(
                option_id=alt.alternative_id,
                title=alt.title,
                description=alt.description,
                benefits=_business_list(alt.pros),
                risks=_business_list(alt.potential_risks),
                needs=needs,
                feasibility=_FEASIBILITY_LABELS.get(alt.feasibility_status, "Cần thêm điều kiện"),
                owner=_owner(ds.metadata.domain),
                recommended=recommend,
                why=why,
            )
        )
    return options


def _next_steps_from(ds: DecisionSupportResult | None, timing: str) -> list[NextStep]:
    if ds is None:
        return []
    return [
        NextStep(
            action=item.action_description,
            owner=_owner(ds.metadata.domain),
            timing=timing,
            requires_approval=item.requires_approval,
        )
        for item in ds.action_plan[:3]
    ]


def _has_sensitivity_warning(limitations: Sequence[str]) -> bool:
    return any("thay đổi nhẹ trọng số" in note for note in limitations)


# --- Use case: học phần cần ưu tiên rà soát ----------------------------------------------


def _course_label(row: Mapping[str, Any]) -> str:
    name = row.get("course_name")
    return f"{name} ({row['course_code']})" if name else str(row["course_code"])


def _period_label(rows: Sequence[Mapping[str, Any]]) -> str | None:
    periods = sorted({(str(r.get("semester_code")), str(r.get("academic_year"))) for r in rows})
    if len(periods) != 1:
        return None
    semester, year = periods[0]
    if year and year in semester:
        return f"học kỳ {semester}"
    return f"học kỳ {semester} năm học {year}"


_RULE_TIMING = {"HIGH": "Trong tuần này", "MEDIUM": "Trước khi chốt điểm cuối kỳ"}


def _course_next_steps(
    recommendations: Sequence[Mapping[str, Any]],
    row_by_code: Mapping[str, Mapping[str, Any]],
    owner: str,
) -> list[NextStep]:
    """Bước tiếp theo theo từng học phần: vượt ngưỡng thì xử lý, chỉ có lượt trượt thì theo dõi."""
    steps: list[NextStep] = []
    watch_names: list[str] = []
    for rec in recommendations:
        code = str((rec.get("target_object") or {}).get("course_code"))
        row = row_by_code.get(code)
        name = _course_label(row) if row else code
        rules = [r for r in rec.get("triggered_rules") or [] if isinstance(r, Mapping)]
        if not rules:
            watch_names.append(name)
            continue
        for rule in rules:
            action = str(rule.get("recommended_action") or "").rstrip(".")
            if not action:
                continue
            steps.append(
                NextStep(
                    action=f"{name}: {action[0].lower()}{action[1:]}.",
                    owner=owner,
                    timing=_RULE_TIMING.get(
                        str(rule.get("severity", "")).upper(), "Trong học kỳ này"
                    ),
                    requires_approval=True,
                )
            )
    if watch_names:
        steps.append(
            NextStep(
                action="Theo dõi " + ", ".join(watch_names) + " ở đợt công bố điểm tiếp theo.",
                owner=owner,
                timing="Đợt công bố điểm tiếp theo",
            )
        )
    return steps[:4]


_CHART_MAX_BARS = 12


def _course_failure_chart(
    rows: Sequence[Mapping[str, Any]],
    *,
    flagged_codes: set[str],
    overall: float | None,
    period: str | None,
) -> DecisionChart | None:
    """Tỷ lệ không đạt từng học phần, xếp từ cao xuống, so với ngưỡng cảnh báo."""
    rated = [r for r in rows if _float(r.get("failure_rate")) is not None]
    if len(rated) < 2:
        return None
    rated.sort(key=lambda r: (-(_float(r.get("failure_rate")) or 0.0), str(r.get("course_code"))))
    shown = rated[:_CHART_MAX_BARS]
    bars: list[ChartBar] = []
    for r in shown:
        rate = _float(r.get("failure_rate")) or 0.0
        code = str(r.get("course_code"))
        tone = (
            "danger"
            if rate >= ACAD_FAILURE_RATE_ALERT_PCT
            else ("warning" if code in flagged_codes else "normal")
        )
        bars.append(
            ChartBar(
                label=code,
                value=rate,
                display=_pct(rate),
                note=f"{r.get('course_name') or code}: "
                f"{_int(r.get('failed_count'))}/{_int(r.get('graded_count'))} lượt không đạt",
                tone=tone,
            )
        )
    above = sum(1 for b in bars if b.tone == "danger")
    threshold = _pct(ACAD_FAILURE_RATE_ALERT_PCT)
    if above:
        takeaway = f"{above} học phần vượt ngưỡng cảnh báo {threshold} (cột đỏ) — đây là các học phần cần rà soát trước."
    elif any(b.tone == "warning" for b in bars):
        takeaway = f"Chưa học phần nào chạm ngưỡng cảnh báo {threshold}; các cột vàng có sinh viên không đạt, nên theo dõi."
    else:
        takeaway = f"Tất cả học phần đều thấp hơn ngưỡng cảnh báo {threshold}."
    if len(rated) > len(shown):
        takeaway += f" Hiển thị {len(shown)}/{len(rated)} học phần có tỷ lệ cao nhất."
    references = [
        ChartReference(label=f"Ngưỡng cảnh báo {threshold}", value=ACAD_FAILURE_RATE_ALERT_PCT)
    ]
    if overall is not None:
        references.append(
            ChartReference(
                label=f"Chung các học phần {_pct(overall)}", value=overall, tone="neutral"
            )
        )
    return DecisionChart(
        title="Tỷ lệ sinh viên không đạt theo học phần" + (f" ({period})" if period else ""),
        takeaway=takeaway,
        bars=bars,
        references=references,
        legend={
            "danger": "Vượt ngưỡng cảnh báo",
            "warning": "Có sinh viên không đạt, nên theo dõi",
            "normal": "Bình thường",
        },
    )


def _class_failure_chart(
    classes: Sequence[Mapping[str, Any]],
    *,
    course_rate: float | None,
    course_name: str,
) -> DecisionChart | None:
    """Tỷ lệ không đạt của từng lớp trong cùng học phần."""
    rated = [c for c in classes if _float(c.get("failure_rate")) is not None]
    if len(rated) < 2:
        return None
    rated.sort(key=lambda c: -(_float(c.get("failure_rate")) or 0.0))
    hi = _float(rated[0].get("failure_rate")) or 0.0
    lo = _float(rated[-1].get("failure_rate")) or 0.0
    spread = hi - lo >= CLASS_SPREAD_THRESHOLD_PP
    bars = [
        ChartBar(
            label=f"Lớp {c['class_code']}",
            value=_float(c.get("failure_rate")) or 0.0,
            display=_pct(_float(c.get("failure_rate"))),
            note=(f"Giảng viên {c['lecturer_code']}: " if c.get("lecturer_code") else "")
            + f"{_int(c.get('failed_count'))}/{_int(c.get('graded_count'))} lượt không đạt",
            tone="danger" if spread and i == 0 else "normal",
        )
        for i, c in enumerate(rated[:_CHART_MAX_BARS])
    ]
    takeaway = (
        f"Lớp {rated[0]['class_code']} cao hơn hẳn các lớp còn lại ({_pct(hi)} so với thấp nhất {_pct(lo)}): "
        "nên xem cách dạy, cách chấm của lớp này trước."
        if spread
        else f"Các lớp chênh nhau không nhiều (từ {_pct(lo)} đến {_pct(hi)}): vấn đề nằm ở chính học phần, "
        "không riêng lớp nào."
    )
    references = []
    if course_rate is not None:
        references.append(
            ChartReference(
                label=f"Cả học phần {_pct(course_rate)}", value=course_rate, tone="neutral"
            )
        )
    return DecisionChart(
        title=f"Tỷ lệ không đạt theo lớp — {course_name}",
        takeaway=takeaway,
        bars=bars,
        references=references,
        legend={"danger": "Lớp cao bất thường", "normal": "Lớp khác"} if spread else {},
    )


def _course_review_card(
    *,
    source_status: str,
    rows: Sequence[Mapping[str, Any]],
    recommendations: Sequence[Mapping[str, Any]],
    limitations: Sequence[str],
    ds: DecisionSupportResult | None,
    question: str,
) -> DecisionCard:
    period = _period_label(rows)
    in_period = f" trong {period}" if period else ""
    source = f"Kết quả học phần{in_period}" if rows else None

    graded = sum(_int(r.get("graded_count")) for r in rows)
    failed = sum(_int(r.get("failed_count")) for r in rows)
    enrolled = sum(_int(r.get("total_enrollments")) for r in rows)
    pending = sum(_int(r.get("pending_count")) for r in rows)
    overall_failure = round(failed * 100.0 / graded, 1) if graded else None
    completion = round(graded * 100.0 / enrolled, 1) if enrolled else None

    # --- Kết luận
    severities = {
        str(rule.get("severity", "")).upper()
        for rec in recommendations
        for rule in rec.get("triggered_rules") or []
    }
    if source_status in _NEED_DATA_STATUSES or not rows:
        verdict = DecisionVerdict.NEED_DATA
    elif not recommendations:
        verdict = DecisionVerdict.NO_ACTION
    elif "HIGH" in severities:
        verdict = DecisionVerdict.ACT_NOW
    else:
        verdict = DecisionVerdict.MONITOR

    row_by_code = {str(r.get("course_code")): r for r in rows}
    flagged_rows = [
        row_by_code[code]
        for rec in recommendations
        if (code := str((rec.get("target_object") or {}).get("course_code"))) in row_by_code
    ]
    high_codes = {
        str((rec.get("target_object") or {}).get("course_code"))
        for rec in recommendations
        if any(
            str(r.get("severity", "")).upper() == "HIGH" for r in rec.get("triggered_rules") or []
        )
    }

    if verdict == DecisionVerdict.NEED_DATA:
        headline = f"Chưa đủ dữ liệu kết quả học phần{in_period} để kết luận."
    elif verdict == DecisionVerdict.NO_ACTION:
        headline = (
            f"Chưa cần ưu tiên rà soát học phần nào{in_period}: "
            f"{len(rows)} học phần đã xét không có lượt không đạt và không vượt ngưỡng cảnh báo."
        )
    elif verdict == DecisionVerdict.ACT_NOW:
        top = flagged_rows[0] if flagged_rows else None
        top_text = (
            f", đứng đầu là {_course_label(top)} với tỷ lệ không đạt "
            f"{_pct(_float(top.get('failure_rate')))}"
            if top
            else ""
        )
        watch_count = len(flagged_rows) - len(high_codes)
        watch_text = f"; {watch_count} học phần khác nên theo dõi" if watch_count > 0 else ""
        headline = f"{len(high_codes)} học phần cần rà soát{in_period}{top_text}{watch_text}."
    else:
        headline = (
            f"{len(flagged_rows)} học phần có lượt không đạt nhưng chưa vượt ngưỡng cảnh báo; "
            "nên theo dõi thêm."
        )

    # --- Căn cứ
    key_facts: list[KeyFact] = []
    if rows:
        key_facts.append(KeyFact(label="Số học phần đã xét", value=str(len(rows)), source=source))
        key_facts.append(
            KeyFact(
                label="Tỷ lệ không đạt chung",
                value=_pct(overall_failure),
                compare=f"{failed}/{graded} lượt đã có điểm",
                source=source,
            )
        )
        if completion is not None:
            key_facts.append(
                KeyFact(
                    label="Tiến độ nhập điểm",
                    value=_pct(completion),
                    compare=f"{pending} lượt chưa có điểm" if pending else None,
                    source=source,
                )
            )
    for row in flagged_rows[:2]:
        key_facts.append(
            KeyFact(
                label=f"Tỷ lệ không đạt {_course_label(row)}",
                value=_pct(_float(row.get("failure_rate"))),
                compare=(
                    f"{_int(row.get('failed_count'))}/{_int(row.get('graded_count'))} lượt; "
                    f"chung các học phần: {_pct(overall_failure)}"
                ),
                source=source,
            )
        )

    # --- Độ tin cậy
    reasons: list[str] = []
    level = "Cao"
    if source_status == "STALE_DATA":
        level = "Thấp"
        reasons.append("Dữ liệu đã quá thời hạn cập nhật.")
    if completion is not None and completion < 100:
        level = "Thấp" if completion < 80 else ("Trung bình" if level == "Cao" else level)
        reasons.append(
            f"Mới nhập {_pct(completion)} điểm ({pending} lượt chưa có điểm); "
            "kết luận có thể thay đổi khi nhập đủ."
        )
    elif completion is not None:
        reasons.append(f"Đã nhập đủ điểm của {len(rows)} học phần.")
    if _has_sensitivity_warning(limitations):
        level = "Trung bình" if level == "Cao" else level
        reasons.append("Thứ tự ưu tiên giữa các học phần chưa ổn định khi đổi nhẹ trọng số.")
    if verdict in (DecisionVerdict.ACT_NOW, DecisionVerdict.MONITOR):
        reasons.append("Ngưỡng cảnh báo (không đạt từ 25%) đang ở mức thử nghiệm.")
    if period:
        reasons.append("Mới có dữ liệu một học kỳ nên chưa so sánh được xu hướng.")
    if verdict == DecisionVerdict.NEED_DATA:
        level = "Thấp"

    # --- Phương án, bước tiếp theo
    options: list[DecisionOption] = []
    next_steps: list[NextStep] = []
    follow_ups: list[str] = []
    watch: str | None = None
    owner = _owner("academic")
    if verdict in (DecisionVerdict.ACT_NOW, DecisionVerdict.MONITOR):
        options = _options_from(ds)
        next_steps = _course_next_steps(recommendations, row_by_code, owner)
        watch = "Tỷ lệ không đạt của các học phần được rà soát ở đợt công bố điểm tiếp theo."
        if flagged_rows:
            top_name = _course_label(flagged_rows[0])
            follow_ups = [
                f"Vì sao học phần {top_name} có tỷ lệ không đạt cao?",
                "Xem tỷ lệ đạt của tất cả học phần",
            ]
    elif verdict == DecisionVerdict.NO_ACTION:
        next_steps = [
            NextStep(
                action="Kiểm tra lại sau khi công bố điểm thi lại hoặc khi có điểm học kỳ tiếp theo.",
                owner=owner,
                timing="Đợt công bố điểm tiếp theo",
            )
        ]
        watch = "Tỷ lệ không đạt và tiến độ nhập điểm ở học kỳ tiếp theo."
        follow_ups = ["Xem tỷ lệ đạt của từng học phần", "Học phần nào có nhiều sinh viên nhất?"]
    else:
        next_steps = [
            NextStep(
                action="Nhập và công bố điểm học phần cho học kỳ cần xem xét.",
                owner=owner,
                timing="Trước khi đánh giá",
            )
        ]
        follow_ups = ["Học kỳ nào đã có dữ liệu kết quả học phần?"]

    return DecisionCard(
        use_case_id="academic_course_review",
        decision_question=question,
        verdict=verdict,
        verdict_label=VERDICT_LABELS[verdict],
        headline=headline,
        key_facts=key_facts,
        chart=_course_failure_chart(
            rows,
            flagged_codes={str(r.get("course_code")) for r in flagged_rows},
            overall=overall_failure,
            period=period,
        ),
        options=options,
        confidence=DecisionConfidence(level=level, reasons=reasons),
        next_steps=next_steps,
        watch_metric=watch,
        follow_up_questions=follow_ups,
        requires_human_review=verdict in (DecisionVerdict.ACT_NOW, DecisionVerdict.MONITOR),
    )


# --- Use case: vì sao học phần có tỷ lệ không đạt cao ------------------------------------

_TECH_PAREN = re.compile(r"\s*\([a-z0-9_.,\s]+\)")


def _clean(text: str) -> str | None:
    """Bỏ tên cột kỹ thuật trong ngoặc; câu nhắc tới tầng dữ liệu nội bộ thì bỏ hẳn."""
    cleaned = _TECH_PAREN.sub("", text).strip()
    return _business_text(cleaned)


def _class_label(c: Mapping[str, Any]) -> str:
    lecturer = c.get("lecturer_code")
    return f"lớp {c['class_code']}" + (f" (giảng viên {lecturer})" if lecturer else "")


def _join_vi(items: Sequence[str]) -> str:
    """Nối danh sách theo cách viết tiếng Việt: "a, b và c"."""
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " và " + items[-1]


def _score(value: float) -> str:
    return f"{round(float(value), 1):g}".replace(".", ",")


def _class_comparison(
    classes: Sequence[Mapping[str, Any]],
) -> tuple[KeyFact | None, str | None]:
    """Lớp không đạt cao nhất so với thấp nhất của cùng học phần."""
    evaluated = [c for c in classes if _float(c.get("failure_rate")) is not None]
    if len(evaluated) < 2:
        return None, None
    highest = max(evaluated, key=lambda c: (_float(c["failure_rate"]), _int(c.get("failed_count"))))
    lowest = min(evaluated, key=lambda c: (_float(c["failure_rate"]), -_int(c.get("failed_count"))))
    hi, lo = _float(highest["failure_rate"]) or 0.0, _float(lowest["failure_rate"]) or 0.0
    fact = KeyFact(
        label=f"Lớp không đạt cao nhất trong {len(evaluated)} lớp",
        value=f"{_class_label(highest)}: {_pct(hi)}",
        compare=f"thấp nhất {_class_label(lowest)}: {_pct(lo)}",
    )
    if hi - lo >= CLASS_SPREAD_THRESHOLD_PP:
        detail = (
            f"tỷ lệ không đạt tập trung ở {_class_label(highest)} với {_pct(hi)}, "
            f"trong khi {_class_label(lowest)} chỉ {_pct(lo)}"
        )
    else:
        detail = (
            f"các lớp học phần có tỷ lệ không đạt tương tự nhau (từ {_pct(lo)} đến {_pct(hi)}), "
            "nên vấn đề mang tính chung của học phần"
        )
    return fact, detail


def _component_comparison(
    scores: Mapping[str, Any] | None,
) -> tuple[KeyFact | None, str | None]:
    """Điểm giữa kỳ so với cuối kỳ trung bình của học phần."""
    if not scores:
        return None, None
    midterm = _float(scores.get("avg_midterm_score"))
    final = _float(scores.get("avg_final_score"))
    if midterm is None or final is None:
        return None, None
    gap = final - midterm
    if gap <= -COMPONENT_GAP_THRESHOLD:
        change, detail = (
            f"giảm {_score(-gap)} điểm",
            f"điểm cuối kỳ trung bình ({_score(final)}) thấp hơn giữa kỳ ({_score(midterm)}) "
            f"{_score(-gap)} điểm",
        )
    elif gap >= COMPONENT_GAP_THRESHOLD:
        change, detail = (
            f"tăng {_score(gap)} điểm",
            f"điểm cuối kỳ trung bình ({_score(final)}) cao hơn giữa kỳ ({_score(midterm)})",
        )
    else:
        change, detail = (
            "gần như không đổi",
            f"điểm giữa kỳ ({_score(midterm)}) và cuối kỳ ({_score(final)}) trung bình gần như nhau",
        )
    fact = KeyFact(
        label="Điểm trung bình giữa kỳ → cuối kỳ",
        value=f"{_score(midterm)} → {_score(final)}",
        compare=change,
    )
    return fact, detail


def _diagnosis_card(
    *,
    rows: Sequence[Mapping[str, Any]],
    data: Sequence[Mapping[str, Any]],
    question: str,
) -> DecisionCard:
    diag = data[0] if data else {}
    code = str((diag.get("target_object") or {}).get("course_code") or "")
    target = next((r for r in rows if str(r.get("course_code")) == code), None)
    owner = _owner("academic")
    missing = [t for m in diag.get("missing_evidence") or [] if (t := _clean(str(m)))]
    investigations = [
        t
        for item in [
            *(diag.get("recommended_investigations") or []),
            *(diag.get("recommended_actions") or []),
        ]
        if (t := _clean(str(item)))
    ]

    if target is None or target.get("failure_rate") is None or diag.get("status") != "AVAILABLE":
        return DecisionCard(
            use_case_id="academic_course_failure_diagnosis",
            decision_question=question,
            verdict=DecisionVerdict.NEED_DATA,
            verdict_label=VERDICT_LABELS[DecisionVerdict.NEED_DATA],
            headline=f"Chưa có kết quả đã công bố của học phần {code} để phân tích nguyên nhân.",
            confidence=DecisionConfidence(
                level="Thấp", reasons=["Không có số liệu của học phần này."]
            ),
            next_steps=[
                NextStep(
                    action="Nhập và công bố điểm của học phần trong học kỳ cần xem xét.",
                    owner=owner,
                    timing="Trước khi phân tích",
                )
            ],
            follow_up_questions=["Học kỳ nào đã có dữ liệu kết quả học phần?"],
            requires_human_review=False,
        )

    name = _course_label(target)
    rate = _float(target.get("failure_rate"))
    peers = [
        v
        for r in rows
        if str(r.get("course_code")) != code and (v := _float(r.get("failure_rate"))) is not None
    ]
    median = statistics.median(peers) if peers else None
    unusual = any("ngoại lai" in str(f) for f in diag.get("comparative_findings") or [])
    higher = rate is not None and median is not None and rate > median

    class_fact, class_detail = _class_comparison(diag.get("class_breakdown") or [])
    component_fact, component_detail = _component_comparison(diag.get("component_scores"))
    details = [d for d in (class_detail, component_detail) if d]

    if higher and details:
        headline = (
            f"{name} có tỷ lệ không đạt {_pct(rate)}, cao hơn hẳn mức thường gặp của các học phần "
            f"cùng kỳ ({_pct(median)}); " + "; ".join(details) + "."
        )
        verdict = DecisionVerdict.MONITOR
    elif higher:
        headline = (
            f"{name} có tỷ lệ không đạt {_pct(rate)}, cao hơn hẳn mức thường gặp của các học phần "
            f"cùng kỳ ({_pct(median)}); dữ liệu hiện có chưa đủ để xác định nguyên nhân."
        )
        verdict = DecisionVerdict.NEED_DATA if missing else DecisionVerdict.MONITOR
    else:
        headline = f"{name} có tỷ lệ không đạt {_pct(rate)}, không cao hơn các học phần cùng kỳ" + (
            f" ({_pct(median)})." if median is not None else "."
        )
        verdict = DecisionVerdict.NO_ACTION

    key_facts = [
        KeyFact(
            label=f"Tỷ lệ không đạt {name}",
            value=_pct(rate),
            compare=f"{_int(target.get('failed_count'))}/{_int(target.get('graded_count'))} lượt",
        ),
    ]
    if median is not None:
        key_facts.append(
            KeyFact(
                label="Mức thường gặp của các học phần cùng kỳ",
                value=_pct(median),
                compare=f"trung vị của {len(peers)} học phần",
            )
        )
    key_facts.extend(f for f in (class_fact, component_fact) if f is not None)
    key_facts.append(
        KeyFact(
            label="Tiến độ nhập điểm của học phần",
            value=_pct(_float(target.get("grade_completion_rate"))),
            compare=(
                "tỷ lệ cao không do thiếu điểm"
                if _float(target.get("grade_completion_rate")) == 100
                else f"{_int(target.get('pending_count'))} lượt chưa có điểm"
            ),
        )
    )
    if unusual:
        key_facts.append(KeyFact(label="Mức độ bất thường", value="Cao bất thường so với cùng kỳ"))

    reasons = ["Số liệu không đạt của học phần là số liệu thực tế đã công bố."]
    if details:
        reasons.append(
            "So sánh giữa các lớp học phần và giữa điểm giữa kỳ, cuối kỳ lấy từ kết quả đã công bố."
        )
    if missing:
        reasons.append(
            "Chưa có "
            + _join_vi([m[0].lower() + m[1:] for m in missing])
            + (
                ", nên chưa thể khẳng định nguyên nhân."
                if details
                else ", nên các nguyên nhân mới là giả thuyết."
            )
        )
    acting = verdict != DecisionVerdict.NO_ACTION
    return DecisionCard(
        use_case_id="academic_course_failure_diagnosis",
        decision_question=question,
        verdict=verdict,
        verdict_label=VERDICT_LABELS[verdict],
        headline=headline,
        key_facts=key_facts,
        chart=_class_failure_chart(
            diag.get("class_breakdown") or [], course_rate=rate, course_name=name
        )
        or _course_failure_chart(
            rows, flagged_codes={code}, overall=median, period=_period_label(rows)
        ),
        confidence=DecisionConfidence(level="Trung bình" if missing else "Cao", reasons=reasons),
        next_steps=[
            NextStep(action=item, owner=owner, timing="Trước khi kết luận nguyên nhân")
            for item in investigations[:3]
        ]
        if acting
        else [],
        watch_metric=f"Tỷ lệ không đạt của {name} ở đợt công bố điểm tiếp theo."
        if acting
        else None,
        follow_up_questions=[
            "Học phần nào cần ưu tiên rà soát?",
            "Xem tỷ lệ đạt của tất cả học phần",
        ],
        requires_human_review=acting,
    )


# --- Use case chung (dựa trên DecisionSupportResult) --------------------------------------


_EVIDENCE_LEVEL: dict[EvidenceStrength, str] = {
    EvidenceStrength.STRONG: "Cao",
    EvidenceStrength.MODERATE: "Trung bình",
    EvidenceStrength.WEAK: "Thấp",
    EvidenceStrength.INSUFFICIENT: "Thấp",
}


def _generic_card(
    *,
    source_status: str,
    data: Sequence[Mapping[str, Any]],
    limitations: Sequence[str],
    ds: DecisionSupportResult,
) -> DecisionCard:
    findings = [str(item["finding"]) for item in data if item.get("finding")]
    if (
        ds.status
        in (
            DecisionStatus.INSUFFICIENT_DATA,
            DecisionStatus.SOURCE_UNAVAILABLE,
        )
        and source_status in _NEED_DATA_STATUSES
    ):
        verdict = DecisionVerdict.NEED_DATA
    elif not findings:
        verdict = DecisionVerdict.NO_ACTION
    elif ds.problem_identification.problem_priority == PriorityLevel.HIGH:
        verdict = DecisionVerdict.ACT_NOW
    else:
        verdict = DecisionVerdict.MONITOR

    if verdict == DecisionVerdict.NEED_DATA:
        headline = "Chưa đủ dữ liệu đã công bố để kết luận."
    elif verdict == DecisionVerdict.NO_ACTION:
        headline = "Chưa phát hiện vấn đề nào cần xử lý."
    else:
        headline = findings[0]

    reasons = [ds.uncertainty.missing_data_notes[0]] if ds.uncertainty.missing_data_notes else []
    level = _EVIDENCE_LEVEL.get(ds.evidence_strength, "Thấp")
    if _has_sensitivity_warning(limitations):
        level = "Trung bình" if level == "Cao" else level
        reasons.append("Thứ tự ưu tiên chưa ổn định khi đổi nhẹ trọng số.")
    if source_status == "STALE_DATA":
        level = "Thấp"
        reasons.append("Dữ liệu đã quá thời hạn cập nhật.")

    acting = verdict in (DecisionVerdict.ACT_NOW, DecisionVerdict.MONITOR)
    return DecisionCard(
        use_case_id=ds.metadata.use_case_id,
        decision_question=ds.decision_question,
        verdict=verdict,
        verdict_label=VERDICT_LABELS[verdict],
        headline=headline,
        key_facts=[KeyFact(label="Phát hiện", value=f) for f in findings[1:4]],
        options=_options_from(ds) if acting else [],
        confidence=DecisionConfidence(level=level, reasons=reasons),
        next_steps=_next_steps_from(
            ds,
            "Trong tuần này" if verdict == DecisionVerdict.ACT_NOW else "Trong chu kỳ rà soát tới",
        )
        if acting
        else [],
        watch_metric=ds.success_metrics[0].metric_name if acting and ds.success_metrics else None,
        requires_human_review=acting,
    )


def build_decision_card(
    *,
    tool_name: str,
    source_status: str,
    rows: Sequence[Mapping[str, Any]],
    data: Sequence[Mapping[str, Any]],
    limitations: Sequence[str],
    decision_support: DecisionSupportResult | None,
) -> DecisionCard | None:
    """Dựng thẻ quyết định cho công cụ hỗ trợ quyết định; công cụ thống kê thường trả None."""
    if decision_support is None:
        return None
    if tool_name == "diagnose_course_failure":
        return _diagnosis_card(
            rows=rows,
            data=[d for d in data if isinstance(d, Mapping)],
            question=decision_support.decision_question,
        )
    if tool_name == "recommend_course_review":
        return _course_review_card(
            source_status=source_status,
            rows=rows,
            recommendations=[d for d in data if isinstance(d, Mapping)],
            limitations=limitations,
            ds=decision_support,
            question=decision_support.decision_question,
        )
    return _generic_card(
        source_status=source_status,
        data=[d for d in data if isinstance(d, Mapping)],
        limitations=limitations,
        ds=decision_support,
    )


def render_card_answer(card: DecisionCard) -> str:
    """Câu trả lời xác định từ thẻ (khi không dùng được LLM hoặc LLM trả lời lệch thẻ)."""
    parts = [card.headline]
    facts = [f"{fact.label} {fact.value}" for fact in card.key_facts[:3]]
    if facts:
        parts.append("Căn cứ: " + "; ".join(facts) + ".")
    recommended = next((o for o in card.options if o.recommended), None)
    if recommended:
        parts.append(f"Phương án nên cân nhắc trước: {recommended.title.lower()}.")
    if card.next_steps:
        step = card.next_steps[0].action
        parts.append(f"Bước tiếp theo: {step[0].lower()}{step[1:]}")
    return "\n\n".join(parts)


# Cụm từ thể hiện kết luận trái ngược; dùng để phát hiện câu trả lời LLM lệch thẻ.
_NO_ACTION_PHRASES = (
    "không có học phần nào cần",
    "chưa có học phần nào cần",
    "chưa cần rà soát học phần nào",
    "không cần rà soát học phần nào",
    "chưa cần ưu tiên rà soát học phần nào",
    "chưa phát hiện vấn đề nào",
    "không cần hành động",
)
_ACT_PHRASES = ("cần xử lý ngay", "cần rà soát ngay", "cần can thiệp ngay", "khẩn cấp")
_NEED_DATA_PHRASES = ("chưa đủ dữ liệu để kết luận", "không đủ dữ liệu để kết luận")


def answer_contradicts_card(answer: str, card: DecisionCard) -> bool:
    """Câu trả lời có đưa ra kết luận khác với thẻ không (kiểm tra thô theo cụm từ)."""
    text = answer.lower()
    if card.use_case_id.endswith("_diagnosis"):
        # Thẻ chẩn đoán nói "vì sao"; việc học phần vẫn cần rà soát không mâu thuẫn với nó.
        if card.verdict == DecisionVerdict.NO_ACTION:
            return any(p in text for p in _ACT_PHRASES)
        return any(p in text for p in _NO_ACTION_PHRASES)
    if card.verdict in (DecisionVerdict.ACT_NOW, DecisionVerdict.MONITOR):
        return any(p in text for p in _NO_ACTION_PHRASES + _NEED_DATA_PHRASES)
    if card.verdict == DecisionVerdict.NO_ACTION:
        return any(p in text for p in _ACT_PHRASES + _NEED_DATA_PHRASES)
    return any(p in text for p in _ACT_PHRASES)
