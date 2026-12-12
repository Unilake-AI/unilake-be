"""Distribution charts of the business (gold) tables for the Data Admin workspace."""

from __future__ import annotations

from collections import defaultdict
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException

Domain = Literal["academic", "admissions", "hr"]
TOP = 8
OTHER = "Khác"
UNKNOWN = "Chưa ghi"

LABELS = {
    "ACCEPTED": "Trúng tuyển",
    "REJECTED": "Không trúng tuyển",
    "APPLIED": "Đang xét",
    "ACTIVE": "Đang làm việc",
    "RESIGNED": "Đã nghỉ việc",
    "Ph.D.": "Tiến sĩ",
    "M.Sc.": "Thạc sĩ",
    "B.Sc.": "Cử nhân",
    "M.A.": "Thạc sĩ",
    "B.A.": "Cử nhân",
    "Registered": "Đã đăng ký",
    "Dropped": "Đã hủy",
    "Withdrawn": "Đã rút",
    "Completed": "Đã hoàn thành",
}


class Series(BaseModel):
    key: str
    label: str


class Row(BaseModel):
    label: str
    values: dict[str, int]


class Chart(BaseModel):
    key: str
    title: str
    unit: str
    layout: Literal["horizontal", "vertical"]
    series: list[Series]
    rows: list[Row]
    total: int
    missing: int = 0
    warnings: list[str] = []


class Distribution(BaseModel):
    domain: str
    charts: list[Chart]


def label(value) -> str:
    if value is None or value == "":
        return UNKNOWN
    return LABELS.get(str(value), str(value))


def single(key, title, unit, layout, pairs, *, top: int | None = None) -> Chart:
    """One series; `top` keeps the largest groups and folds the rest into "Khác"."""
    merged: dict[str, int] = defaultdict(int)
    for name, count in pairs:
        merged[label(name)] += int(count)
    unknown = merged.pop(UNKNOWN, 0)
    rows = list(merged.items())
    if top is not None:
        rows.sort(key=lambda item: (-item[1], item[0]))
        if len(rows) > top:
            rows = [*rows[:top], (OTHER, sum(count for _, count in rows[top:]))]
    # "Chưa ghi" luôn đứng riêng ở cuối để không lẫn vào "Khác".
    if unknown:
        rows.append((UNKNOWN, unknown))
    return Chart(
        key=key,
        title=title,
        unit=unit,
        layout=layout,
        series=[Series(key="count", label=unit)],
        rows=[Row(label=name, values={"count": count}) for name, count in rows],
        total=sum(count for _, count in rows),
    )


def stacked(key, title, unit, layout, triples, order: list[str]) -> Chart:
    """`triples` are (row label, series value, count); rows keep their query order."""
    rows: dict[str, dict[str, int]] = {}
    seen: set[str] = set()
    for name, part, count in triples:
        part = str(part or UNKNOWN)
        seen.add(part)
        values = rows.setdefault(label(name), {})
        values[part] = values.get(part, 0) + int(count)
    keys = [item for item in order if item in seen] + sorted(seen - set(order))
    return Chart(
        key=key,
        title=title,
        unit=unit,
        layout=layout,
        series=[Series(key=item, label=label(item)) for item in keys],
        rows=[Row(label=name, values=values) for name, values in rows.items()],
        total=sum(sum(values.values()) for values in rows.values()),
    )


def score_bins(scores, top: int = 10) -> list[tuple[str | None, int]]:
    """Whole-point bins 0-1 ... 9-10 on a 10-point scale; 10 falls in the last bin.

    Scores that are missing come back as one `None` bin, shown as "Chưa ghi".
    """
    counts = [0] * top
    empty = 0
    for score in scores:
        if score is None:
            empty += 1
            continue
        counts[min(max(int(float(score)), 0), top - 1)] += 1
    bins: list[tuple[str | None, int]] = [
        (f"{index}-{index + 1}", counts[index]) for index in range(top)
    ]
    return [*bins, (None, empty)] if empty else bins


def number(value: int) -> str:
    return f"{value:,}".replace(",", ".")


CONCENTRATED = 0.95
MIN_ROWS_FOR_SHAPE = 20


def assess(
    chart: Chart,
    dimension: str,
    *,
    base: int | None = None,
    subject: str | None = None,
    varied: bool = False,
) -> Chart:
    """Ghi các dấu hiệu dữ liệu cần Data Admin kiểm tra lên biểu đồ.

    - thiếu: bản ghi chưa ghi `dimension`;
    - phủ: chỉ một phần trong `base` bản ghi gốc có mặt trong biểu đồ;
    - dồn: với phân bố lẽ ra phải trải rộng (`varied`), gần như mọi bản ghi rơi vào một nhóm.
    """
    missing = sum(sum(row.values.values()) for row in chart.rows if row.label == UNKNOWN)
    warnings: list[str] = []
    if missing:
        warnings.append(f"{number(missing)} {chart.unit} chưa có {dimension}")
    if base is not None and chart.total < base:
        who = subject or chart.unit
        warnings.append(f"Chỉ {number(chart.total)}/{number(base)} {who} có {dimension}")
    known = [row for row in chart.rows if row.label not in (UNKNOWN, OTHER)]
    if varied and known and chart.total - missing >= MIN_ROWS_FOR_SHAPE:
        top = max(known, key=lambda row: sum(row.values.values()))
        share = sum(top.values.values()) / (chart.total - missing)
        if share >= CONCENTRATED:
            warnings.append(
                f"{round(share * 100)}% {chart.unit} dồn vào nhóm “{top.label}”, "
                "kiểm tra lại cột nguồn"
            )
    return chart.model_copy(update={"missing": missing, "warnings": warnings})


async def rows(db: AsyncSession, sql: str):
    return (await db.execute(text(sql))).all()


async def academic(db: AsyncSession) -> list[Chart]:
    by_faculty = await rows(
        db,
        """
        select f.faculty_name, count(*)
        from app.student s
        join app.program p on p.program_id = s.program_id
        join app.major m on m.major_id = p.major_id
        left join app.faculty f on f.faculty_id = m.faculty_id
        group by 1
        """,
    )
    by_program = await rows(
        db,
        """
        select p.program_name, count(*)
        from app.student s join app.program p on p.program_id = s.program_id
        group by 1
        """,
    )
    by_semester = await rows(
        db,
        """
        select se.semester_code, e.enrollment_status, count(*)
        from app.enrollment e
        join app.class c on c.class_id = e.class_id
        join app.semester se on se.semester_id = c.semester_id
        group by se.semester_code, se.start_date, e.enrollment_status
        order by se.start_date, se.semester_code
        """,
    )
    scores = await rows(db, "select total_score from app.enrollment_grade")
    enrollments = await db.scalar(text("select count(*) from app.enrollment"))
    return [
        assess(
            single(
                "students-by-faculty", "Sinh viên theo khoa", "sinh viên", "horizontal", by_faculty
            ),
            "khoa",
        ),
        assess(
            single(
                "students-by-program",
                "Sinh viên theo chương trình đào tạo",
                "sinh viên",
                "horizontal",
                by_program,
                top=TOP,
            ),
            "chương trình",
        ),
        assess(
            stacked(
                "enrollments-by-semester",
                "Đăng ký học phần theo học kỳ",
                "lượt đăng ký",
                "vertical",
                by_semester,
                [],
            ),
            "học kỳ",
        ),
        assess(
            single(
                "score-distribution",
                "Phổ điểm tổng kết học phần",
                "lượt",
                "vertical",
                score_bins(score for (score,) in scores),
            ),
            "điểm tổng kết",
            base=enrollments,
            subject="lượt đăng ký",
            varied=True,
        ),
    ]


async def admissions(db: AsyncSession) -> list[Chart]:
    by_year = await rows(
        db,
        """
        select y.year_label, a.admission_status, count(*)
        from app.admission a join app.admission_year y on y.admission_year_id = a.admission_year_id
        group by y.year_label, y.start_date, a.admission_status
        order by y.start_date, y.year_label
        """,
    )
    by_method = await rows(
        db,
        """
        select am.method_name, a.admission_status, count(*)
        from app.admission a
        join app.admission_method am on am.admission_method_id = a.admission_method_id
        group by 1, 2
        order by 1
        """,
    )
    by_province = await rows(db, "select province, count(*) from app.applicant group by 1")
    by_program = await rows(
        db,
        """
        select p.program_name, count(*)
        from app.admission a join app.program p on p.program_id = a.program_id
        group by 1
        """,
    )
    status = ["ACCEPTED", "APPLIED", "REJECTED"]
    return [
        assess(
            stacked(
                "applications-by-year",
                "Hồ sơ xét tuyển theo năm",
                "hồ sơ",
                "vertical",
                by_year,
                status,
            ),
            "năm tuyển sinh",
        ),
        assess(
            stacked(
                "applications-by-method",
                "Hồ sơ theo phương thức xét tuyển",
                "hồ sơ",
                "horizontal",
                by_method,
                status,
            ),
            "phương thức",
        ),
        assess(
            single(
                "applicants-by-province",
                "Thí sinh theo tỉnh, thành",
                "thí sinh",
                "horizontal",
                by_province,
                top=TOP,
            ),
            "tỉnh, thành",
        ),
        assess(
            single(
                "applications-by-program",
                "Hồ sơ theo chương trình đăng ký",
                "hồ sơ",
                "horizontal",
                by_program,
                top=TOP,
            ),
            "chương trình",
        ),
    ]


async def hr(db: AsyncSession) -> list[Chart]:
    by_status = await rows(db, "select employee_status, count(*) from app.employee group by 1")
    by_degree = await rows(db, "select academic_degree, count(*) from app.lecturer group by 1")
    by_hire_year = await rows(
        db,
        """
        select extract(year from hire_date)::int, count(*)
        from app.employee group by 1 order by 1 nulls last
        """,
    )
    by_department = await rows(
        db,
        """
        select d.department_name, count(distinct a.employee_id)
        from app.assignment a join app.department d on d.department_id = a.department_id
        where a.assignment_status = 'ACTIVE'
        group by 1
        """,
    )
    active = await db.scalar(
        text("select count(*) from app.employee where employee_status = 'ACTIVE'")
    )
    return [
        assess(
            single(
                "employees-by-status", "Nhân sự theo trạng thái", "người", "horizontal", by_status
            ),
            "trạng thái",
        ),
        assess(
            single(
                "lecturers-by-degree",
                "Giảng viên theo học vị",
                "giảng viên",
                "horizontal",
                by_degree,
            ),
            "học vị",
        ),
        assess(
            single(
                "employees-by-hire-year",
                "Nhân sự theo năm vào làm",
                "người",
                "vertical",
                [(None if year is None else str(year), count) for year, count in by_hire_year],
            ),
            "ngày vào làm",
        ),
        assess(
            single(
                "employees-by-department",
                "Nhân sự đang làm việc theo đơn vị",
                "người",
                "horizontal",
                by_department,
                top=TOP,
            ),
            "phân công đơn vị",
            base=active,
            subject="nhân sự đang làm việc",
        ),
    ]


BUILDERS = {"academic": academic, "admissions": admissions, "hr": hr}


async def distribution(db: AsyncSession, domain: str) -> Distribution:
    builder = BUILDERS.get(domain)
    if builder is None:
        raise AppException("Lĩnh vực dữ liệu không hợp lệ.", code="UNKNOWN_DOMAIN", status_code=404)
    return Distribution(domain=domain, charts=await builder(db))
