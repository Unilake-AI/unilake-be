"""Báo cáo "Tổ chức giảng dạy" theo học kỳ cho Phòng Đào tạo.

Trả lời bốn câu hỏi, theo thứ tự trưởng phòng hay hỏi:
1. Lớp học phần có đủ sinh viên không? (sĩ số so với sức chứa)
2. Lớp nào chưa có giảng viên?
3. Giảng viên nào đang dạy nhiều lớp nhất? (phân bổ có đều không)
4. Học phần nào đông sinh viên nhất?

Số liệu lấy từ cùng các hàm của trang "Tổ chức giảng dạy" (`manager_teaching_repo`), nên báo cáo
và trang luôn khớp nhau. Hàm ở đây chỉ dựng nội dung, không đọc cơ sở dữ liệu, để dễ kiểm thử.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.modules.manager.report_document import (
    TOP_N,
    PeriodicReport,
    ReportBand,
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
        DataCheckItem,
        TeachingCourseItem,
        TeachingFillSummary,
        TeachingLecturerItem,
        TeachingSectionItem,
    )

# Kiểm tra dữ liệu làm sai hoặc thiếu số liệu của báo cáo này (xem manager_data_checks_repo).
RELEVANT_CHECKS = ("class_without_capacity", "class_without_lecturer", "class_over_capacity")

# Một giảng viên dạy từ chừng này lần mức trung bình trở lên thì nêu tên trong kết luận.
LECTURER_OVERLOAD_RATIO = 1.5


def _class_label(c: TeachingSectionItem) -> str:
    return f"{c.course_name} ({c.class_code})"


def build_teaching_report(
    *,
    fill: TeachingFillSummary,
    unassigned: Sequence[TeachingSectionItem],
    unassigned_total: int,
    lecturers: Sequence[TeachingLecturerItem],
    lecturer_total: int,
    courses: Sequence[TeachingCourseItem],
    course_total: int,
    checks: Sequence[DataCheckItem],
    department: str,
    period_label: str,
    faculty_label: str | None = None,
    now: datetime | None = None,
) -> PeriodicReport:
    """Dựng báo cáo từ số liệu đã đọc sẵn.

    - `unassigned`: tối đa TOP_N lớp chưa phân công giảng viên; `unassigned_total` là tổng số.
    - `lecturers`: giảng viên xếp theo số lớp giảm dần (đủ để tính trung bình nếu ≤ 100 người).
    - `courses`: học phần xếp theo lượt đăng ký giảm dần.
    """
    classes = fill.class_count
    rated = classes - fill.no_capacity_count  # lớp có khai báo sức chứa mới tính được lấp đầy

    # --- Kết luận: tối đa 3 câu, cái cần làm trước nói trước ------------------------------------
    conclusion: list[str] = []
    if rated:
        problems = []
        if fill.over_count:
            problems.append(f"{fmt_num(fill.over_count)} lớp vượt sức chứa")
        if fill.low_count:
            problems.append(
                f"{fmt_num(fill.low_count)}/{fmt_num(rated)} lớp lấp dưới "
                f"{fmt_pct(fill.low_threshold)}"
            )
        line = (
            f"Trung bình lớp lấp {fmt_pct(fill.avg_fill_rate)} sức chứa "
            f"({fmt_num(fill.enrolled_total)}/{fmt_num(fill.capacity_total)} chỗ)"
            + (f"; {', '.join(problems)}." if problems else "; không lớp nào vắng hay vượt.")
        )
        # Quá nửa số lớp vắng: gợi ý việc cụ thể thay vì chỉ nêu số.
        if fill.low_count * 2 > rated:
            line += " Nên xem có gộp lớp hoặc giảm sức chứa khai báo được không."
        conclusion.append(line)
    else:
        conclusion.append("Chưa lớp nào khai báo sức chứa nên chưa đánh giá được mức lấp đầy.")
    conclusion.append(
        f"{fmt_num(unassigned_total)}/{fmt_num(classes)} lớp chưa có giảng viên."
        if unassigned_total
        else f"Cả {fmt_num(classes)} lớp đều đã có giảng viên."
    )
    avg_load = sum(lec.classes_count for lec in lecturers) / len(lecturers) if lecturers else None
    busiest = lecturers[0] if lecturers else None
    if busiest and avg_load and busiest.classes_count >= avg_load * LECTURER_OVERLOAD_RATIO:
        conclusion.append(
            f"{busiest.lecturer_name} dạy {fmt_num(busiest.classes_count)} lớp, gấp "
            f"{busiest.classes_count / avg_load:.1f}".replace(".", ",")
            + f" lần trung bình ({avg_load:.1f}".replace(".", ",")
            + " lớp/giảng viên): nên xem lại phân công."
        )
    elif avg_load:
        conclusion.append(
            f"{fmt_num(lecturer_total)} giảng viên, trung bình {avg_load:.1f}".replace(".", ",")
            + " lớp mỗi người; phân công khá đều."
        )

    kpis = [
        ReportKpi(
            label="Lớp học phần",
            value=fmt_num(classes),
            context=f"{fmt_num(course_total)} học phần",
        ),
        ReportKpi(
            label="Lấp đầy trung bình",
            value=fmt_pct(fill.avg_fill_rate),
            context=f"{fmt_num(fill.low_count)} lớp vắng · {fmt_num(fill.over_count)} lớp vượt",
        ),
        ReportKpi(
            label="Chưa có giảng viên",
            value=fmt_num(unassigned_total),
            context=f"trên {fmt_num(classes)} lớp",
        ),
        ReportKpi(
            label="Giảng viên đứng lớp",
            value=fmt_num(lecturer_total),
            context=(f"trung bình {avg_load:.1f} lớp/người".replace(".", ",") if avg_load else "—"),
        ),
    ]

    # Cột "Khoa" của giảng viên chỉ in khi có dữ liệu (giảng viên chưa gắn khoa thì bỏ cột).
    show_faculty = any(lec.faculties for lec in lecturers)

    sections = [
        ReportSection(
            key="fill",
            title="Lớp học phần có đủ sinh viên không?",
            takeaway=conclusion[0],
            bands=[
                ReportBand(
                    label=f"Vắng (dưới {fmt_pct(fill.low_threshold)})",
                    count=fill.low_count,
                    unit="lớp",
                    tone="bad",
                ),
                ReportBand(
                    label=f"{fmt_pct(fill.low_threshold)} đến dưới {fmt_pct(fill.full_threshold)}",
                    count=fill.mid_count,
                    unit="lớp",
                ),
                ReportBand(
                    label=f"Vừa đủ ({fmt_pct(fill.full_threshold)}-100%)",
                    count=fill.full_count,
                    unit="lớp",
                ),
                ReportBand(label="Vượt sức chứa", count=fill.over_count, unit="lớp", tone="bad"),
            ],
            table=ReportTable(
                title="Lớp cần chú ý (vượt sức chứa trước, rồi lớp vắng nhất)",
                columns=["Lớp học phần", "Giảng viên", "Sĩ số / sức chứa", "Lấp đầy"],
                rows=[
                    [
                        _class_label(c),
                        c.lecturer_name or "Chưa phân công",
                        f"{fmt_num(c.enrolled_count)}/{fmt_num(c.max_capacity or 0)}",
                        fmt_pct(c.fill_rate),
                    ]
                    for c in fill.attention[:TOP_N]
                ],
                note=more_text(fill.attention_total - min(TOP_N, len(fill.attention)), "lớp"),
                empty_text="Không lớp nào vắng hay vượt sức chứa.",
            ),
        ),
        ReportSection(
            key="unassigned",
            title="Lớp nào chưa có giảng viên?",
            takeaway=conclusion[1],
            table=ReportTable(
                title="Lớp chưa phân công giảng viên",
                columns=["Lớp học phần", "Khoa", "Sĩ số"],
                rows=[
                    [_class_label(c), c.faculty_name or "—", fmt_num(c.enrolled_count)]
                    for c in unassigned[:TOP_N]
                ],
                note=more_text(unassigned_total - min(TOP_N, len(unassigned)), "lớp"),
                empty_text="Tất cả lớp đã có giảng viên.",
            ),
        ),
        ReportSection(
            key="lecturers",
            title="Giảng viên nào đang dạy nhiều lớp nhất?",
            takeaway=conclusion[2] if len(conclusion) > 2 else "",
            table=ReportTable(
                title="Giảng viên dạy nhiều lớp nhất",
                columns=["Giảng viên", "Số lớp", "Lượt sinh viên"]
                + (["Khoa"] if show_faculty else []),
                rows=[
                    [
                        lec.lecturer_name,
                        fmt_num(lec.classes_count),
                        fmt_num(lec.assigned_enrollments_count),
                    ]
                    + ([", ".join(lec.faculties) or "—"] if show_faculty else [])
                    for lec in lecturers[:TOP_N]
                ],
                note=more_text(lecturer_total - min(TOP_N, len(lecturers)), "giảng viên"),
                empty_text="Chưa có giảng viên nào được phân công.",
            ),
        ),
        ReportSection(
            key="courses",
            title="Học phần nào đông sinh viên nhất?",
            takeaway=(
                f"Đông nhất là {courses[0].course_name} với "
                f"{fmt_num(courses[0].enrollment_count)} lượt đăng ký "
                f"trong {fmt_num(courses[0].section_count)} lớp."
                if courses
                else "Chưa có lượt đăng ký nào."
            ),
            table=ReportTable(
                title="Học phần theo lượt đăng ký",
                columns=["Học phần", "Số lớp", "Lượt đăng ký", "TB mỗi lớp"],
                rows=[
                    [
                        f"{c.course_name} ({c.course_code})",
                        fmt_num(c.section_count),
                        fmt_num(c.enrollment_count),
                        f"{c.enrollment_count / c.section_count:.1f}".replace(".", ",")
                        if c.section_count
                        else "—",
                    ]
                    for c in courses[:TOP_N]
                ],
                note=more_text(course_total - min(TOP_N, len(courses)), "học phần"),
            ),
        ),
    ]

    warnings = [
        f"{fmt_num(c.affected or 0)}/{fmt_num(c.total or 0)} {c.problem_label}: "
        f"ảnh hưởng tới {'; '.join(c.impact)}."
        for c in checks
        if c.check_id in RELEVANT_CHECKS and (c.affected or 0) > 0
    ]
    if fill.no_capacity_count:
        warnings.append(
            f"{fmt_num(fill.no_capacity_count)} lớp chưa khai báo sức chứa nên không tính vào "
            "mức lấp đầy."
        )
    return PeriodicReport(
        kind="teaching",
        title="Báo cáo tổ chức giảng dạy",
        department=department,
        period_label=period_label,
        faculty_label=faculty_label,
        published_at=None,
        generated_at=now or datetime.now(UTC),
        conclusion=conclusion,
        kpis=kpis,
        sections=sections,
        data_warnings=warnings,
        thresholds_note=(
            f"Lớp vắng khi lấp dưới {fmt_pct(fill.low_threshold)}, vừa đủ từ "
            f"{fmt_pct(fill.full_threshold)} sức chứa; giảng viên được nêu tên khi dạy từ "
            f"{LECTURER_OVERLOAD_RATIO:g}".replace(".", ",")
            + " lần số lớp trung bình. Các mốc đang ở mức thử nghiệm."
        ),
    )
