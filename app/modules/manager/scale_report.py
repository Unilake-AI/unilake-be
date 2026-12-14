"""Báo cáo "Quy mô đào tạo" cho Phòng Đào tạo.

Trả lời bốn câu hỏi:
1. Khoa nào đông sinh viên nhất? (tỷ trọng từng khoa)
2. Ngành nào đông sinh viên nhất?
3. Khóa mới tuyển nhiều hay ít hơn khóa trước?
4. Chương trình nào chưa có sinh viên?

Số liệu lấy từ cùng nguồn với trang "Quy mô đào tạo" (dashboard Đào tạo) và trang "Chương trình
đào tạo", nên báo cáo và trang luôn khớp nhau. Hàm ở đây chỉ dựng nội dung, không đọc cơ sở dữ liệu.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.modules.manager.report_document import (
    TOP_N,
    PeriodicReport,
    ReportKpi,
    ReportSection,
    ReportTable,
    fmt_num,
    fmt_pct,
    more_text,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.modules.manager.analytics_schemas import (
        BreakdownItem,
        CurriculumProgramItem,
        DataCheckItem,
        ManagerDashboardResponse,
    )

RELEVANT_CHECKS = (
    "student_without_cohort",
    "major_without_faculty",
    "student_program_mismatch",
    "inactive_student_enrolled",
)


def _metric(dashboard: ManagerDashboardResponse, key: str) -> int | None:
    """Giá trị chỉ số nếu đã tính được; None khi chưa có (không đoán là 0)."""
    metric = next((m for m in dashboard.metrics if m.metric_key == key), None)
    if metric is None or metric.availability_status != "AVAILABLE" or metric.value is None:
        return None
    return int(metric.value)


def _chart(dashboard: ManagerDashboardResponse, chart_id: str) -> list[BreakdownItem]:
    chart = next((c for c in dashboard.charts if c.chart_id == chart_id), None)
    return [i for i in (chart.items if chart else []) if i.value > 0]


def _share(part: int, whole: int) -> float | None:
    return round(part * 100 / whole, 1) if whole else None


def _ranked_table(
    items: Sequence[BreakdownItem], total: int, *, column: str, noun: str
) -> ReportTable:
    """Bảng "tên · số sinh viên · tỷ trọng", đông nhất trước, tối đa TOP_N dòng."""
    rows = sorted(items, key=lambda i: (-i.value, i.label))
    return ReportTable(
        title=f"Sinh viên theo {noun}",
        columns=[column, "Sinh viên", "Tỷ trọng"],
        rows=[[i.label, fmt_num(i.value), fmt_pct(_share(i.value, total))] for i in rows[:TOP_N]],
        note=more_text(len(rows) - TOP_N, noun),
        empty_text=f"Chưa có số liệu theo {noun}.",
    )


def cohort_trend(cohorts: Sequence[BreakdownItem]) -> str:
    """Câu so sánh khóa mới nhất với khóa liền trước (sắp theo nhãn khóa, ví dụ "2025", "2026")."""
    rows = sorted(cohorts, key=lambda i: i.label)
    if not rows:
        return "Chưa có số liệu khóa tuyển sinh."
    last = rows[-1]
    if len(rows) == 1:
        return (
            f"Mới có 1 khóa ({last.label}, {fmt_num(last.value)} sinh viên) nên chưa so sánh "
            "được giữa các khóa."
        )
    prev = rows[-2]
    diff = last.value - prev.value
    if diff == 0:
        return f"Khóa {last.label} bằng khóa {prev.label}: {fmt_num(last.value)} sinh viên."
    return (
        f"Khóa {last.label} có {fmt_num(last.value)} sinh viên, "
        f"{'tăng' if diff > 0 else 'giảm'} {fmt_num(abs(diff))} "
        f"({fmt_pct(_share(abs(diff), prev.value))}) so với khóa {prev.label}."
    )


def build_scale_report(
    *,
    dashboard: ManagerDashboardResponse,
    programs: Sequence[CurriculumProgramItem],
    checks: Sequence[DataCheckItem],
    department: str,
    period_label: str,
    faculty_label: str | None = None,
    now: datetime | None = None,
) -> PeriodicReport:
    students = _metric(dashboard, "unique_students")
    active = _metric(dashboard, "active_students")
    enrolled = _metric(dashboard, "enrolled_students_in_period")
    faculties = _chart(dashboard, "students_by_faculty")
    majors = _chart(dashboard, "students_by_major")
    cohorts = _chart(dashboard, "students_by_cohort")
    total = students or sum(i.value for i in faculties)
    idle_programs = [p for p in programs if p.student_count == 0]

    # --- Kết luận ---------------------------------------------------------------------------------
    conclusion: list[str] = []
    if students is not None:
        line = f"Phòng đang quản lý {fmt_num(students)} sinh viên"
        if active is not None:
            line += f", {fmt_num(active)} đang học ({fmt_pct(_share(active, students))})"
        conclusion.append(line + ".")
    top_faculty = max(faculties, key=lambda i: i.value, default=None)
    if top_faculty and total:
        conclusion.append(
            f"{top_faculty.label} đông nhất với {fmt_num(top_faculty.value)} sinh viên "
            f"({fmt_pct(_share(top_faculty.value, total))}); {len(faculties)} khoa có sinh viên."
        )
    conclusion.append(cohort_trend(cohorts))
    if idle_programs:
        conclusion.append(
            f"{fmt_num(len(idle_programs))}/{fmt_num(len(programs))} chương trình đào tạo "
            "chưa có sinh viên nào."
        )

    kpis = [
        ReportKpi(
            label="Sinh viên",
            value=fmt_num(students) if students is not None else "—",
            context=(f"{fmt_num(active)} đang học" if active is not None else "chưa tính được"),
        ),
        ReportKpi(
            label="Đăng ký học trong kỳ",
            value=fmt_num(enrolled) if enrolled is not None else "—",
            context=(
                f"{fmt_pct(_share(enrolled, active))} sinh viên đang học"
                if enrolled is not None and active
                else "sinh viên có đăng ký học phần"
            ),
        ),
        ReportKpi(
            label="Khoa · Ngành",
            value=f"{fmt_num(len(faculties))} · {fmt_num(len(majors))}",
            context="đang có sinh viên",
        ),
        ReportKpi(
            label="Chương trình có sinh viên",
            value=f"{fmt_num(len(programs) - len(idle_programs))}/{fmt_num(len(programs))}",
            context=(
                f"{fmt_num(len(idle_programs))} chương trình chưa có ai"
                if idle_programs
                else "tất cả đều có sinh viên"
            ),
        ),
    ]

    sections = [
        ReportSection(
            key="faculties",
            title="Khoa nào đông sinh viên nhất?",
            takeaway=conclusion[1] if top_faculty and total else "Chưa có số liệu theo khoa.",
            table=_ranked_table(faculties, total, column="Khoa", noun="khoa"),
        ),
        ReportSection(
            key="majors",
            title="Ngành nào đông sinh viên nhất?",
            takeaway=(
                f"{len(majors)} ngành có sinh viên; đông nhất là "
                f"{max(majors, key=lambda i: i.value).label}."
                if majors
                else "Chưa có số liệu theo ngành."
            ),
            table=_ranked_table(majors, total, column="Ngành", noun="ngành"),
        ),
        ReportSection(
            key="cohorts",
            title="Khóa mới tuyển nhiều hay ít hơn?",
            takeaway=cohort_trend(cohorts),
            table=ReportTable(
                title="Sinh viên theo khóa tuyển sinh",
                columns=["Khóa", "Sinh viên"],
                rows=[
                    [i.label, fmt_num(i.value)]
                    for i in sorted(cohorts, key=lambda i: i.label)[-TOP_N:]
                ],
                empty_text="Chưa có số liệu khóa tuyển sinh.",
            ),
        ),
        ReportSection(
            key="idle_programs",
            title="Chương trình nào chưa có sinh viên?",
            takeaway=(
                f"{fmt_num(len(idle_programs))}/{fmt_num(len(programs))} chương trình chưa có "
                "sinh viên: cần xem còn tuyển sinh hay nên tạm dừng."
                if idle_programs
                else "Chương trình nào cũng đang có sinh viên."
            ),
            table=ReportTable(
                title="Chương trình chưa có sinh viên",
                columns=["Chương trình", "Khoa", "Khung áp dụng"],
                rows=[
                    [
                        f"{p.program_name} ({p.program_code})",
                        p.faculty_name or "—",
                        p.current_curriculum or "Chưa có",
                    ]
                    for p in idle_programs[:TOP_N]
                ],
                note=more_text(len(idle_programs) - TOP_N, "chương trình"),
                empty_text="Không có chương trình nào chưa có sinh viên.",
            ),
        ),
    ]

    warnings = [
        f"{fmt_num(c.affected or 0)}/{fmt_num(c.total or 0)} {c.problem_label}: "
        f"ảnh hưởng tới {'; '.join(c.impact)}."
        for c in checks
        if c.check_id in RELEVANT_CHECKS and (c.affected or 0) > 0
    ]
    return PeriodicReport(
        kind="scale",
        title="Báo cáo quy mô đào tạo",
        department=department,
        period_label=period_label,
        faculty_label=faculty_label,
        published_at=dashboard.data_freshness,
        generated_at=now or datetime.now(UTC),
        conclusion=conclusion,
        kpis=kpis,
        sections=sections,
        data_warnings=warnings,
        thresholds_note=(
            "Sinh viên đếm theo người (không trùng); tỷ trọng tính trên tổng sinh viên trong "
            "phạm vi báo cáo."
        ),
    )
