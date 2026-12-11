"""Báo cáo "Kết quả học tập học kỳ" cho Phòng Đào tạo.

Dựng từ đúng số liệu của trang Tổng quan đào tạo (kết quả học tập đã công bố) để báo cáo và
dashboard luôn khớp nhau. Mọi câu kết luận do code tạo, không do mô hình ngôn ngữ viết.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

# Khung báo cáo và bộ in PDF dùng chung; giữ các tên cũ để code đang gọi không phải đổi.
from app.modules.manager.report_document import (
    TOP_N,
    PeriodicReport,
    ReportBand,
    ReportKpi,
    ReportSection,
    ReportTable,
    render_pdf,
)
from app.modules.manager.report_document import fmt_num as _num
from app.modules.manager.report_document import fmt_pct as _pct
from app.modules.manager.report_document import more_text as _more

SemesterReport = PeriodicReport

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.modules.manager.analytics_schemas import (
        ClassResultItem,
        CourseResultItem,
        CourseResultsResponse,
        DataCheckItem,
    )


# Phép kiểm tra dữ liệu làm sai hoặc thiếu số liệu trong báo cáo này.
RELEVANT_CHECKS = (
    "course_without_curriculum",
    "enrollment_without_grade",
    "grade_out_of_range",
    "grade_on_cancelled_enrollment",
)


def _pass(graded: int, failed: int) -> float | None:
    return None if not graded else round((graded - failed) * 100 / graded, 1)


def _course_name(c: CourseResultItem) -> str:
    return f"{c.course_name} ({c.course_code})" if c.course_name else c.course_code


def build_semester_report(
    results: CourseResultsResponse,
    checks: Sequence[DataCheckItem],
    *,
    department: str,
    faculty_code: str | None = None,
    now: datetime | None = None,
) -> PeriodicReport:
    period = results.period
    summary = results.summary
    threshold = results.alert_failure_rate
    pass_line = 100 - threshold
    target = results.completion_target
    faculty_name = next(
        (f.faculty_name for f in results.faculties if f.faculty_code == faculty_code), None
    )
    courses = [c for c in results.courses if not faculty_code or c.faculty_code == faculty_code]
    codes = {c.course_code for c in courses}
    classes = [k for k in results.classes if k.course_code in codes]

    graded = sum(c.graded_count for c in courses)
    failed = sum(c.failed_count for c in courses)
    pending = sum(c.pending_count for c in courses)
    enrollments = sum(c.total_enrollments for c in courses)
    overall_pass = _pass(graded, failed)
    completion = round(graded * 100 / (graded + pending), 1) if graded + pending else None
    rated = [(c, _pass(c.graded_count, c.failed_count)) for c in courses]
    rated = [(c, r) for c, r in rated if r is not None]
    below = sorted([(c, r) for c, r in rated if r < pass_line], key=lambda x: x[1])
    with_failures = sorted([(c, r) for c, r in rated if c.failed_count > 0], key=lambda x: x[1])
    lagging = sorted(
        [
            c
            for c in courses
            if c.grade_completion_rate is not None and c.grade_completion_rate < target
        ],
        key=lambda c: c.grade_completion_rate or 0,
    )

    # --- Kết luận đầu báo cáo -----------------------------------------------------------------
    conclusion: list[str] = []
    if not courses:
        conclusion.append("Chưa có kết quả học tập đã công bố cho phạm vi này.")
    else:
        change = ""
        prev = results.previous_summary
        if (
            not faculty_code
            and results.previous_period
            and prev
            and prev.failure_rate is not None
            and summary
            and summary.failure_rate is not None
        ):
            diff = round(prev.failure_rate - summary.failure_rate, 1)  # dương: tỷ lệ đạt tăng
            change = (
                f", không đổi so với {results.previous_period.label}"
                if diff == 0
                else f", {'tăng' if diff > 0 else 'giảm'} {_pct(abs(diff)).rstrip('%')} điểm "
                f"so với {results.previous_period.label}"
            )
        conclusion.append(
            f"Tỷ lệ đạt chung {_pct(overall_pass)} "
            f"({_num(graded - failed)}/{_num(graded)} lượt có điểm){change}."
        )
        if below:
            conclusion.append(
                f"{len(below)}/{len(rated)} học phần có tỷ lệ đạt dưới {_pct(pass_line)} cần rà soát, "
                f"thấp nhất là {_course_name(below[0][0])} ({_pct(below[0][1])})."
            )
        elif with_failures:
            conclusion.append(
                f"Không học phần nào dưới mức cảnh báo {_pct(pass_line)}; "
                f"{len(with_failures)} học phần có sinh viên không đạt."
            )
        else:
            conclusion.append(
                f"Cả {len(rated)} học phần đều đạt 100%; không có học phần cần rà soát."
            )
        conclusion.append(
            (
                f"Điểm đã nhập {_pct(completion)}, đạt mục tiêu {_pct(target)}; "
                f"còn {_num(pending)} lượt chưa có điểm."
                if pending
                else f"Điểm đã nhập đủ 100%, đạt mục tiêu {_pct(target)}."
            )
            if completion is not None and completion >= target
            else f"Điểm mới nhập {_pct(completion)}, dưới mục tiêu {_pct(target)}; "
            f"còn {_num(pending)} lượt chưa có điểm ở {len(lagging)} học phần."
        )

    kpis = [
        ReportKpi(
            label="Học phần trong kỳ",
            value=_num(len(courses)),
            context=f"{_num(enrollments)} lượt đăng ký",
        ),
        ReportKpi(
            label="Tỷ lệ đạt",
            value=_pct(overall_pass),
            context=f"{_num(graded - failed)}/{_num(graded)} lượt có điểm",
        ),
        ReportKpi(
            label="Học phần cần rà soát",
            value=_num(len(below)),
            context=f"trên {_num(len(rated))} học phần · đạt dưới {_pct(pass_line)}",
        ),
        ReportKpi(
            label="Tiến độ nhập điểm",
            value=_pct(completion),
            context=f"mục tiêu {_pct(target)}"
            + (f" · còn {_num(pending)} lượt chưa có điểm" if pending else ""),
        ),
    ]

    # --- Các mục ------------------------------------------------------------------------------
    bands = [
        ReportBand(label="Đạt 100%", count=sum(1 for _, r in rated if r >= 100)),
        ReportBand(label="90 đến dưới 100%", count=sum(1 for _, r in rated if 90 <= r < 100)),
        ReportBand(
            label=f"{_pct(pass_line)} đến dưới 90%",
            count=sum(1 for _, r in rated if pass_line <= r < 90),
        ),
        ReportBand(label=f"Dưới {_pct(pass_line)}", count=len(below), tone="bad"),
    ]
    sections = [
        ReportSection(
            key="courses",
            title="Học phần nào cần rà soát?",
            takeaway=conclusion[1] if len(conclusion) > 1 else "",
            bands=bands,
            table=ReportTable(
                title="Học phần có sinh viên không đạt",
                columns=["Học phần", "Tỷ lệ đạt", "Không đạt", "Số lớp"],
                rows=[
                    [
                        _course_name(c),
                        _pct(r),
                        f"{_num(c.failed_count)}/{_num(c.graded_count)}",
                        str(c.class_count),
                    ]
                    for c, r in with_failures[:TOP_N]
                ],
                note=_more(len(with_failures) - TOP_N, "học phần"),
                empty_text="Không học phần nào có sinh viên không đạt.",
            ),
        )
    ]

    faculty_rows = [
        f for f in results.faculties if not faculty_code or f.faculty_code == faculty_code
    ]
    unmapped = sum(1 for c in courses if not c.faculty_code)
    if faculty_rows:
        worst = min(faculty_rows, key=lambda f: _pass(f.graded_count, f.failed_count) or 100)
        faculty_takeaway = f"{worst.faculty_name} thấp nhất với {_pct(_pass(worst.graded_count, worst.failed_count))}."
    else:
        faculty_takeaway = (
            "Chưa xem được theo khoa vì học phần chưa được gắn với chương trình đào tạo."
        )
    sections.append(
        ReportSection(
            key="faculties",
            title="Khoa nào có tỷ lệ đạt thấp?",
            takeaway=faculty_takeaway,
            table=ReportTable(
                title="Tỷ lệ đạt theo khoa",
                columns=["Khoa", "Số học phần", "Tỷ lệ đạt", "Học phần cần rà soát"],
                rows=[
                    [
                        f.faculty_name,
                        str(f.course_count),
                        _pct(_pass(f.graded_count, f.failed_count)),
                        str(f.courses_above_alert),
                    ]
                    for f in faculty_rows
                ],
                note=f"{unmapped} học phần chưa gắn khoa không được tính."
                if faculty_rows and unmapped
                else None,
                empty_text="Chưa có số liệu theo khoa.",
            ),
        )
    )

    focus = [c for c, _ in (below or with_failures)][:3]
    class_rows: list[list[str]] = []
    for course in focus:
        own: list[ClassResultItem] = sorted(
            (k for k in classes if k.course_code == course.course_code),
            key=lambda k: _pass(k.graded_count, k.failed_count) or 100,
        )
        class_rows.extend(
            [
                course.course_code,
                k.class_code,
                k.lecturer_code or "—",
                _pct(_pass(k.graded_count, k.failed_count)),
                f"{_num(k.failed_count)}/{_num(k.graded_count)}",
            ]
            for k in own[:TOP_N]
        )
    sections.append(
        ReportSection(
            key="classes",
            title="Lớp nào có tỷ lệ đạt thấp?",
            takeaway=(
                f"So sánh các lớp của {len(focus)} học phần có tỷ lệ đạt thấp nhất."
                if focus
                else "Không có học phần nào cần xem theo lớp."
            ),
            table=ReportTable(
                title="Tỷ lệ đạt theo lớp",
                columns=["Học phần", "Lớp", "Giảng viên", "Tỷ lệ đạt", "Không đạt"],
                rows=class_rows,
                empty_text="Không có lớp nào cần chú ý."
                if not focus
                else "Chưa có số liệu theo lớp.",
            ),
        )
    )
    sections.append(
        ReportSection(
            key="completion",
            title="Giảng viên đã nhập đủ điểm chưa?",
            takeaway=conclusion[2] if len(conclusion) > 2 else "",
            table=ReportTable(
                title=f"Học phần nhập điểm chưa đủ {_pct(target)}",
                columns=["Học phần", "Đã nhập", "Còn thiếu"],
                rows=[
                    [
                        _course_name(c),
                        _pct(c.grade_completion_rate),
                        f"{_num(c.pending_count)} lượt",
                    ]
                    for c in lagging[:TOP_N]
                ],
                note=_more(len(lagging) - TOP_N, "học phần"),
                empty_text=f"Cả {len(courses)} học phần đã nhập đủ điểm.",
            ),
        )
    )

    warnings = [
        f"{_num(c.affected or 0)}/{_num(c.total or 0)} {c.problem_label}: ảnh hưởng tới {'; '.join(c.impact)}."
        for c in checks
        if c.check_id in RELEVANT_CHECKS and (c.affected or 0) > 0
    ]
    return PeriodicReport(
        kind="results",
        title="Báo cáo kết quả học tập học kỳ",
        department=department,
        period_label=period.label if period else "—",
        faculty_label=faculty_name,
        published_at=results.published_at,
        generated_at=now or datetime.now(UTC),
        conclusion=conclusion,
        kpis=kpis,
        sections=sections,
        data_warnings=warnings,
        thresholds_note=(
            f"Học phần cần rà soát khi tỷ lệ đạt dưới {_pct(pass_line)}; mục tiêu nhập điểm "
            f"{_pct(target)}. Các mốc đang ở mức thử nghiệm."
        ),
    )


__all__ = ["RELEVANT_CHECKS", "SemesterReport", "build_semester_report", "render_pdf"]
