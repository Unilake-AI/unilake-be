"""Phân tích kết quả theo lớp học phần và điểm thành phần cho chẩn đoán học phần.

Đầu vào là các dòng của `gold.course_class_performance` cho MỘT học phần trong một học kỳ.
Chỉ mô tả chênh lệch quan sát được; không khẳng định nguyên nhân (giảng viên, đề thi...).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

# Chênh lệch tỷ lệ không đạt giữa lớp cao nhất và thấp nhất được coi là đáng kể.
CLASS_SPREAD_THRESHOLD_PP = 15.0
# Chênh lệch điểm trung bình giữa kỳ và cuối kỳ (thang 10) được coi là đáng kể.
COMPONENT_GAP_THRESHOLD = 1.0
PASSING_SCORE = 4.0


def _num(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _fmt(value: float) -> str:
    return f"{round(value, 2):g}"


def _class_label(row: Mapping[str, Any]) -> str:
    lecturer = row.get("lecturer_code")
    return f"lớp {row['class_code']}" + (f" (giảng viên {lecturer})" if lecturer else "")


@dataclass
class ClassBreakdownAnalysis:
    classes: list[dict[str, Any]] = field(default_factory=list)
    component_scores: dict[str, Any] | None = None
    observed_facts: list[str] = field(default_factory=list)
    comparative_findings: list[str] = field(default_factory=list)
    associated_factors: list[str] = field(default_factory=list)
    possible_explanations: list[str] = field(default_factory=list)
    recommended_investigations: list[str] = field(default_factory=list)

    @property
    def has_class_comparison(self) -> bool:
        return sum(1 for c in self.classes if c["failure_rate"] is not None) >= 2

    @property
    def has_components(self) -> bool:
        return self.component_scores is not None


def _class_entry(row: Mapping[str, Any]) -> dict[str, Any]:
    rate = _num(row.get("failure_rate"))
    return {
        "class_code": str(row["class_code"]),
        "lecturer_code": row.get("primary_lecturer_code") or None,
        "total_enrollments": _int(row.get("total_enrollments")),
        "graded_count": _int(row.get("graded_count")),
        "failed_count": _int(row.get("failed_count")),
        "passed_count": _int(row.get("passed_count")),
        "pending_count": _int(row.get("pending_count")),
        "failure_rate": round(rate, 2) if rate is not None else None,
        "midterm_count": _int(row.get("midterm_count")),
        "avg_midterm_score": _num(row.get("avg_midterm_score")),
        "final_count": _int(row.get("final_count")),
        "avg_final_score": _num(row.get("avg_final_score")),
    }


def _weighted(classes: Sequence[Mapping[str, Any]], avg_key: str, count_key: str) -> float | None:
    total = sum(c[count_key] for c in classes if c[avg_key] is not None)
    if total <= 0:
        return None
    return round(
        sum(c[avg_key] * c[count_key] for c in classes if c[avg_key] is not None) / total, 2
    )


def _compare_classes(result: ClassBreakdownAnalysis) -> None:
    evaluated = [c for c in result.classes if c["failure_rate"] is not None]
    if len(result.classes) == 1:
        only = result.classes[0]
        result.observed_facts.append(
            f"Học phần chỉ có 1 lớp học phần ({_class_label(only)}) trong kỳ, "
            "nên không so sánh được giữa các lớp."
        )
        return
    for c in result.classes:
        rate = c["failure_rate"]
        result.observed_facts.append(
            f"{_class_label(c)[0].upper()}{_class_label(c)[1:]}: {c['total_enrollments']} sinh viên, "
            f"{c['failed_count']}/{c['passed_count'] + c['failed_count']} lượt không đạt"
            + (f" ({_fmt(rate)}%)." if rate is not None else " (chưa có điểm).")
        )
    if len(evaluated) < 2:
        return
    highest = max(evaluated, key=lambda c: (c["failure_rate"], c["failed_count"]))
    lowest = min(evaluated, key=lambda c: (c["failure_rate"], -c["failed_count"]))
    spread = round(highest["failure_rate"] - lowest["failure_rate"], 2)
    result.comparative_findings.append(
        f"Giữa {len(evaluated)} lớp học phần, tỷ lệ không đạt cao nhất ở {_class_label(highest)} "
        f"({_fmt(highest['failure_rate'])}%), thấp nhất ở {_class_label(lowest)} "
        f"({_fmt(lowest['failure_rate'])}%), chênh {_fmt(spread)} điểm phần trăm."
    )
    if spread >= CLASS_SPREAD_THRESHOLD_PP:
        result.associated_factors.append(
            f"Kết quả chênh lệch lớn giữa các lớp ({_fmt(spread)} điểm phần trăm): tỷ lệ không đạt "
            f"tập trung ở {_class_label(highest)}."
        )
        result.possible_explanations.append(
            "Khác biệt giữa các lớp có thể liên quan đến cách tổ chức giảng dạy, đánh giá hoặc đặc "
            "điểm sinh viên của từng lớp (cần xác minh, chưa đủ căn cứ kết luận)."
        )
        result.recommended_investigations.append(
            f"Đối chiếu cách giảng dạy và chấm điểm của {_class_label(highest)} với "
            f"{_class_label(lowest)}."
        )
    else:
        result.associated_factors.append(
            f"Tỷ lệ không đạt tương đối đồng đều giữa các lớp (chênh {_fmt(spread)} điểm phần trăm), "
            "nên vấn đề mang tính chung của học phần hơn là của riêng một lớp."
        )
        result.possible_explanations.append(
            "Do các lớp có kết quả tương tự, nguyên nhân nhiều khả năng nằm ở nội dung, độ khó hoặc "
            "cách đánh giá chung của học phần (cần xác minh)."
        )


def _compare_lecturers(result: ClassBreakdownAnalysis) -> None:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in result.classes:
        if c["lecturer_code"] and c["failure_rate"] is not None:
            grouped[str(c["lecturer_code"])].append(c)
    if len(grouped) < 2:
        return
    parts = []
    for lecturer, classes in sorted(grouped.items()):
        failed = sum(c["failed_count"] for c in classes)
        evaluated = sum(c["failed_count"] + c["passed_count"] for c in classes)
        rate = round(failed * 100 / evaluated, 2) if evaluated else None
        if rate is not None:
            parts.append(
                f"giảng viên {lecturer}: {_fmt(rate)}% ({failed}/{evaluated} lượt, {len(classes)} lớp)"
            )
    if len(parts) >= 2:
        result.comparative_findings.append(
            "Tỷ lệ không đạt theo giảng viên phụ trách: " + "; ".join(parts) + "."
        )


def _compare_components(result: ClassBreakdownAnalysis) -> None:
    midterm = _weighted(result.classes, "avg_midterm_score", "midterm_count")
    final = _weighted(result.classes, "avg_final_score", "final_count")
    if midterm is None and final is None:
        return
    midterm_n = sum(c["midterm_count"] for c in result.classes)
    final_n = sum(c["final_count"] for c in result.classes)
    gap = round(final - midterm, 2) if midterm is not None and final is not None else None
    result.component_scores = {
        "avg_midterm_score": midterm,
        "midterm_count": midterm_n,
        "avg_final_score": final,
        "final_count": final_n,
        "final_minus_midterm": gap,
    }
    if midterm is not None:
        result.observed_facts.append(
            f"Điểm giữa kỳ trung bình {_fmt(midterm)} (trên {midterm_n} lượt có điểm)."
        )
    if final is not None:
        result.observed_facts.append(
            f"Điểm cuối kỳ trung bình {_fmt(final)} (trên {final_n} lượt có điểm)."
        )
    if gap is None:
        return
    if gap <= -COMPONENT_GAP_THRESHOLD:
        result.comparative_findings.append(
            f"Điểm cuối kỳ trung bình thấp hơn giữa kỳ {_fmt(-gap)} điểm "
            f"({_fmt(final)} so với {_fmt(midterm)})."
        )
        result.associated_factors.append(
            "Kết quả giảm rõ ở bài thi cuối kỳ: sinh viên làm bài giữa kỳ khá hơn hẳn cuối kỳ."
        )
        result.possible_explanations.append(
            "Đề thi cuối kỳ có thể khó hơn hoặc lệch so với nội dung đã đánh giá giữa kỳ (cần xác minh)."
        )
        result.recommended_investigations.append(
            "Rà soát đề thi và đáp án cuối kỳ so với đề cương và mức độ của bài giữa kỳ."
        )
    elif gap >= COMPONENT_GAP_THRESHOLD:
        result.comparative_findings.append(
            f"Điểm cuối kỳ trung bình cao hơn giữa kỳ {_fmt(gap)} điểm "
            f"({_fmt(final)} so với {_fmt(midterm)})."
        )
    else:
        result.comparative_findings.append(
            f"Điểm giữa kỳ ({_fmt(midterm)}) và cuối kỳ ({_fmt(final)}) trung bình gần như nhau."
        )
    if midterm < PASSING_SCORE + 1 and gap > -COMPONENT_GAP_THRESHOLD:
        result.associated_factors.append(
            f"Điểm giữa kỳ trung bình đã thấp ({_fmt(midterm)}): sinh viên gặp khó ngay từ giữa kỳ."
        )
        result.possible_explanations.append(
            "Sinh viên có thể thiếu kiến thức nền từ đầu học phần (cần đối chiếu học phần tiên quyết)."
        )
        result.recommended_investigations.append(
            "Tổ chức phụ đạo sớm sau giữa kỳ cho sinh viên có điểm giữa kỳ dưới 5."
        )


def analyze_class_breakdown(rows: Sequence[Mapping[str, Any]]) -> ClassBreakdownAnalysis:
    """So sánh các lớp của cùng học phần, theo giảng viên, và điểm giữa kỳ so với cuối kỳ."""
    result = ClassBreakdownAnalysis()
    if not rows:
        return result
    result.classes = sorted(
        (_class_entry(r) for r in rows),
        key=lambda c: (
            -(c["failure_rate"] if c["failure_rate"] is not None else -1),
            c["class_code"],
        ),
    )
    _compare_classes(result)
    _compare_lecturers(result)
    _compare_components(result)
    return result
