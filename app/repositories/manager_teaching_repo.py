"""Academic Manager Teaching Organization analytics and read-only drill-downs.

Strictly scoped to ACADEMIC_MANAGER (`ManagerAccess.require_scope("academic")`),
reusing Staff business projections (`staff_business_repo`) without bypassing RBAC.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, case, func, literal, or_, select

from app.core.academic_thresholds import CLASS_FULL_FILL_PCT, CLASS_LOW_FILL_PCT
from app.modules.manager.analytics_schemas import (
    BreakdownItem,
    ManagerChart,
    TeachingBaseFilters,
    TeachingCourseItem,
    TeachingCoursesResponse,
    TeachingFillSummary,
    TeachingLecturerItem,
    TeachingLecturersResponse,
    TeachingSectionItem,
    TeachingSectionsFilters,
    TeachingSectionsResponse,
)
from app.modules.users import models as m
from app.repositories import staff_business_repo as business

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess


INVALID_ENROLLMENT_STATUSES = ("CANCELLED", "CANCELED", "DROPPED", "WITHDRAWN")


def valid_enrollment_predicate():
    return func.upper(m.Enrollment.enrollment_status).notin_(INVALID_ENROLLMENT_STATUSES)


def _departments(access: ManagerAccess) -> tuple[int, ...]:
    access.require_scope("academic")
    return tuple(dept_id for area, dept_id in access.scopes if area == "academic")


def course_faculty_subquery():
    """Map course_id -> (faculty_code, faculty_name) via CurriculumCourse -> Curriculum -> Program -> Major -> Faculty.

    Học phần dùng chung nhiều chương trình thì lấy khoa có mã nhỏ nhất, cùng một dòng khoa cho cả
    mã lẫn tên (lấy MIN riêng từng cột sẽ ghép mã khoa này với tên khoa khác).
    """
    return (
        select(
            m.CurriculumCourse.course_id.label("course_id"),
            m.Faculty.faculty_code.label("faculty_code"),
            m.Faculty.faculty_name.label("faculty_name"),
        )
        .select_from(m.CurriculumCourse)
        .join(m.Curriculum, m.Curriculum.curriculum_id == m.CurriculumCourse.curriculum_id)
        .join(m.Program, m.Program.program_id == m.Curriculum.program_id)
        .join(m.Major, m.Major.major_id == m.Program.major_id)
        .join(m.Faculty, m.Faculty.faculty_id == m.Major.faculty_id)
        .distinct(m.CurriculumCourse.course_id)
        .order_by(m.CurriculumCourse.course_id, m.Faculty.faculty_code)
        .subquery("course_faculty")
    )


def _apply_class_filters(query, filters, course_faculty):
    if getattr(filters, "academic_year", None):
        query = query.where(m.Semester.academic_year == filters.academic_year)
    if getattr(filters, "semester_code", None):
        query = query.where(m.Semester.semester_code == filters.semester_code)
    if getattr(filters, "course_code", None):
        query = query.where(m.Course.course_code == filters.course_code)
    if getattr(filters, "faculty_code", None):
        query = query.where(course_faculty.c.faculty_code == filters.faculty_code)
    return query


def build_scoped_classes_query(departments: tuple[int, ...], filters):
    """Build scoped classes query with consistent faculty_code filtering via course_faculty."""
    class_q, class_tbl, _, _ = business.query_for(
        "academic", "classes", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    class_q = business.apply_business_filters(
        class_q, "academic", "classes", departments, filters, subset=False
    )
    cf = course_faculty_subquery()
    class_q = class_q.outerjoin(cf, cf.c.course_id == m.CourseClass.course_id)
    if getattr(filters, "faculty_code", None):
        class_q = class_q.where(cf.c.faculty_code == filters.faculty_code)
    return class_q, class_tbl


async def teaching_dashboard_extras(
    db: AsyncSession,
    departments: tuple[int, ...],
    filters,
) -> tuple[int, int, list[ManagerChart]]:
    """Compute unassigned_sections, assigned_lecturers_count, and teaching charts for /manager/dashboard."""
    class_q, _ = build_scoped_classes_query(departments, filters)

    # 1. Unassigned sections count
    unassigned_sub = (
        class_q.where(~business.teaching_assignment())
        .with_only_columns(m.CourseClass.class_id.label("class_id"), maintain_column_froms=True)
        .distinct()
        .subquery()
    )
    unassigned_sections = int(
        (
            await db.execute(select(func.count(func.distinct(unassigned_sub.c.class_id))))
        ).scalar_one()
        or 0
    )

    # 2. Assigned lecturers count & classes_by_lecturer (top 20 for chart)
    lec_q = class_q.join(m.ClassLecturer, m.ClassLecturer.class_id == m.CourseClass.class_id).join(
        m.Employee, m.Employee.employee_id == m.ClassLecturer.lecturer_id
    )
    lec_sub = lec_q.with_only_columns(
        m.ClassLecturer.lecturer_id.label("lecturer_id"),
        maintain_column_froms=True,
    ).subquery("assigned_lecturers")
    assigned_lecturers_count = int(
        (
            await db.execute(
                select(func.count(func.distinct(lec_sub.c.lecturer_id))).select_from(lec_sub)
            )
        ).scalar_one()
        or 0
    )

    lec_rows = (
        await db.execute(
            lec_q.with_only_columns(
                m.Employee.employee_code.label("key"),
                m.Employee.full_name.label("label"),
                func.count(func.distinct(m.CourseClass.class_id)).label("value"),
                maintain_column_froms=True,
            )
            .group_by(m.Employee.employee_code, m.Employee.full_name)
            .order_by(
                func.count(func.distinct(m.CourseClass.class_id)).desc(),
                m.Employee.full_name,
            )
            .limit(20)
        )
    ).mappings()

    charts: list[ManagerChart] = []

    # 3. Sections, enrollments & avg class size by faculty
    enr_q, _, _, _ = business.query_for(
        "academic",
        "enrollments",
        departments,
        None,
        dataset_id=filters.dataset_id,
        staff_output=True,
    )
    enr_q = business.apply_business_filters(
        enr_q, "academic", "enrollments", departments, filters, subset=False
    ).where(valid_enrollment_predicate())

    fac_rows = list(
        (
            await db.execute(
                enr_q.with_only_columns(
                    m.Faculty.faculty_code.label("key"),
                    m.Faculty.faculty_name.label("label"),
                    func.count(func.distinct(m.Enrollment.class_id)).label("sections"),
                    func.count(func.distinct(m.Enrollment.enrollment_id)).label("enrollments"),
                    maintain_column_froms=True,
                )
                .where(m.Faculty.faculty_code.is_not(None), m.Faculty.faculty_code != "")
                .group_by(m.Faculty.faculty_code, m.Faculty.faculty_name)
                .order_by(
                    func.count(func.distinct(m.Enrollment.enrollment_id)).desc(),
                    m.Faculty.faculty_name,
                )
            )
        ).mappings()
    )
    charts.append(
        ManagerChart(
            chart_id="sections_by_faculty",
            label="Lớp học phần theo khoa",
            counting_unit="class",
            unit_label="lớp",
            data_source="app.class",
            items=[
                BreakdownItem(
                    key=r["key"],
                    label=r["label"] or str(r["key"]),
                    value=int(r["sections"]),
                )
                for r in fac_rows
            ],
        )
    )
    charts.append(
        ManagerChart(
            chart_id="enrollments_by_faculty",
            label="Lượt đăng ký theo khoa",
            counting_unit="enrollment",
            unit_label="lượt",
            data_source="app.enrollment",
            items=[
                BreakdownItem(
                    key=r["key"],
                    label=r["label"] or str(r["key"]),
                    value=int(r["enrollments"]),
                )
                for r in fac_rows
            ],
        )
    )
    charts.append(
        ManagerChart(
            chart_id="avg_class_size_by_faculty",
            label="Sĩ số trung bình lớp học phần theo khoa",
            counting_unit="student_per_class",
            unit_label="sv/lớp",
            data_source="app.enrollment",
            items=[
                BreakdownItem(
                    key=r["key"],
                    label=r["label"] or str(r["key"]),
                    value=int(r["sections"]),
                    extra={
                        "avg_class_size": float(
                            round(Decimal(r["enrollments"]) / Decimal(r["sections"]), 2)
                        )
                        if r["sections"]
                        else None,
                        "enrollments": int(r["enrollments"]),
                    },
                )
                for r in fac_rows
            ],
        )
    )

    # 4. Enrollments by course (top 20 for chart; enr_q already joins m.Course)
    course_rows = (
        await db.execute(
            enr_q.with_only_columns(
                m.Course.course_code.label("key"),
                m.Course.course_name.label("label"),
                func.count(func.distinct(m.Enrollment.class_id)).label("section_count"),
                func.count(func.distinct(m.Enrollment.enrollment_id)).label("enrollment_count"),
                func.count(func.distinct(m.Enrollment.student_id)).label("unique_students"),
                maintain_column_froms=True,
            )
            .group_by(m.Course.course_code, m.Course.course_name)
            .order_by(
                func.count(func.distinct(m.Enrollment.enrollment_id)).desc(),
                m.Course.course_name,
            )
            .limit(20)
        )
    ).mappings()
    charts.append(
        ManagerChart(
            chart_id="enrollments_by_course",
            label="Lượt đăng ký theo học phần",
            counting_unit="enrollment",
            unit_label="lượt",
            data_source="app.enrollment",
            items=[
                BreakdownItem(
                    key=r["key"],
                    label=r["label"] or str(r["key"]),
                    value=int(r["enrollment_count"]),
                    extra={
                        "section_count": int(r["section_count"]),
                        "unique_students": int(r["unique_students"]),
                    },
                )
                for r in course_rows
            ],
        )
    )

    # 5. Classes by lecturer
    charts.append(
        ManagerChart(
            chart_id="classes_by_lecturer",
            label="Số lớp học phần theo giảng viên",
            counting_unit="class",
            unit_label="lớp",
            data_source="app.class_lecturer",
            items=[
                BreakdownItem(
                    key=r["key"],
                    label=r["label"] or str(r["key"]),
                    value=int(r["value"]),
                )
                for r in lec_rows
            ],
        )
    )

    # 6. Class size distribution (1-10, 11-20, 21-30, >30)
    size_sub = (
        class_q.outerjoin(
            m.Enrollment,
            and_(
                m.Enrollment.class_id == m.CourseClass.class_id,
                valid_enrollment_predicate(),
            ),
        )
        .with_only_columns(
            m.CourseClass.class_id.label("class_id"),
            func.count(func.distinct(m.Enrollment.enrollment_id)).label("enrolled_count"),
            maintain_column_froms=True,
        )
        .group_by(m.CourseClass.class_id)
        .subquery("class_sizes")
    )
    bucket_expr = case(
        (size_sub.c.enrolled_count == 0, "0"),
        (size_sub.c.enrolled_count <= 10, "1-10"),
        (size_sub.c.enrolled_count <= 20, "11-20"),
        (size_sub.c.enrolled_count <= 30, "21-30"),
        else_=">30",
    )
    dist_rows = {
        r["bucket"]: int(r["cnt"])
        for r in (
            await db.execute(
                select(bucket_expr.label("bucket"), func.count().label("cnt"))
                .select_from(size_sub)
                .group_by(bucket_expr)
            )
        ).mappings()
    }
    charts.append(
        ManagerChart(
            chart_id="class_size_distribution",
            label="Phân bố sĩ số lớp học phần",
            counting_unit="class",
            unit_label="lớp",
            data_source="app.class",
            items=[
                BreakdownItem(key=b, label=label, value=dist_rows.get(b, 0))
                for b, label in (
                    ("1-10", "1–10 sinh viên"),
                    ("11-20", "11–20 sinh viên"),
                    ("21-30", "21–30 sinh viên"),
                    (">30", ">30 sinh viên"),
                )
            ],
        )
    )

    return unassigned_sections, assigned_lecturers_count, charts


async def list_teaching_courses(
    db: AsyncSession,
    access: ManagerAccess,
    filters: TeachingBaseFilters,
) -> TeachingCoursesResponse:
    departments = _departments(access)
    enr_q, _, _, _ = business.query_for(
        "academic",
        "enrollments",
        departments,
        None,
        dataset_id=filters.dataset_id,
        staff_output=True,
    )
    enr_q = business.apply_business_filters(
        enr_q, "academic", "enrollments", departments, filters, subset=False
    ).where(valid_enrollment_predicate())
    if filters.course_code:
        enr_q = enr_q.where(m.Course.course_code == filters.course_code)
    if filters.search:
        enr_q = enr_q.where(
            or_(
                m.Course.course_code.icontains(filters.search, autoescape=True),
                m.Course.course_name.icontains(filters.search, autoescape=True),
            )
        )
    grouped = enr_q.with_only_columns(
        m.Course.course_code.label("course_code"),
        m.Course.course_name.label("course_name"),
        func.count(func.distinct(m.Enrollment.class_id)).label("section_count"),
        func.count(func.distinct(m.Enrollment.enrollment_id)).label("enrollment_count"),
        func.count(func.distinct(m.Enrollment.student_id)).label("unique_students"),
        maintain_column_froms=True,
    ).group_by(m.Course.course_code, m.Course.course_name)
    total = int(
        (await db.execute(select(func.count()).select_from(grouped.subquery()))).scalar_one() or 0
    )
    rows = (
        await db.execute(
            grouped.order_by(
                func.count(func.distinct(m.Enrollment.enrollment_id)).desc(),
                m.Course.course_name,
            )
            .offset(filters.offset)
            .limit(filters.limit)
        )
    ).mappings()
    return TeachingCoursesResponse(
        items=[TeachingCourseItem(**dict(r)) for r in rows],
        total=total,
        limit=filters.limit,
        offset=filters.offset,
    )


async def list_teaching_lecturers(
    db: AsyncSession,
    access: ManagerAccess,
    filters: TeachingBaseFilters,
) -> TeachingLecturersResponse:
    departments = _departments(access)
    class_q, _, _, _ = business.query_for(
        "academic", "classes", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    cf = course_faculty_subquery()
    class_q = class_q.outerjoin(cf, cf.c.course_id == m.CourseClass.course_id)
    class_q = _apply_class_filters(class_q, filters, cf)

    lec_q = (
        class_q.join(m.ClassLecturer, m.ClassLecturer.class_id == m.CourseClass.class_id)
        .join(m.Employee, m.Employee.employee_id == m.ClassLecturer.lecturer_id)
        .outerjoin(
            m.Enrollment,
            and_(
                m.Enrollment.class_id == m.CourseClass.class_id,
                valid_enrollment_predicate(),
            ),
        )
    )
    if filters.search:
        lec_q = lec_q.where(
            or_(
                m.Employee.full_name.icontains(filters.search, autoescape=True),
                m.Employee.employee_code.icontains(filters.search, autoescape=True),
            )
        )
    grouped = lec_q.with_only_columns(
        m.ClassLecturer.lecturer_id.label("lecturer_id"),
        m.Employee.employee_code.label("employee_code"),
        m.Employee.full_name.label("lecturer_name"),
        func.count(func.distinct(m.CourseClass.class_id)).label("classes_count"),
        func.count(func.distinct(m.Enrollment.enrollment_id)).label("assigned_enrollments_count"),
        maintain_column_froms=True,
    ).group_by(m.ClassLecturer.lecturer_id, m.Employee.employee_code, m.Employee.full_name)
    total = int(
        (await db.execute(select(func.count()).select_from(grouped.subquery()))).scalar_one() or 0
    )
    rows = (
        await db.execute(
            grouped.order_by(
                func.count(func.distinct(m.CourseClass.class_id)).desc(),
                m.Employee.full_name,
            )
            .offset(filters.offset)
            .limit(filters.limit)
        )
    ).mappings()
    return TeachingLecturersResponse(
        assigned_lecturers_count=total,
        items=[TeachingLecturerItem(**dict(r)) for r in rows],
        total=total,
        limit=filters.limit,
        offset=filters.offset,
    )


async def list_teaching_sections(
    db: AsyncSession,
    access: ManagerAccess,
    filters: TeachingSectionsFilters,
) -> TeachingSectionsResponse:
    departments = _departments(access)
    class_q, _, _, _ = business.query_for(
        "academic", "classes", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    cf = course_faculty_subquery()
    class_q = class_q.outerjoin(cf, cf.c.course_id == m.CourseClass.course_id)
    class_q = _apply_class_filters(class_q, filters, cf)

    if filters.class_status:
        class_q = class_q.where(
            func.upper(m.CourseClass.class_status) == filters.class_status.upper()
        )
    if filters.unassigned_only:
        class_q = class_q.where(~business.teaching_assignment())
    if filters.search:
        class_q = class_q.where(
            or_(
                m.CourseClass.class_code.icontains(filters.search, autoescape=True),
                m.Course.course_code.icontains(filters.search, autoescape=True),
                m.Course.course_name.icontains(filters.search, autoescape=True),
            )
        )

    lec_sub = (
        select(
            m.ClassLecturer.class_id.label("class_id"),
            func.string_agg(func.distinct(m.Employee.full_name), ", ").label("lecturer_name"),
        )
        .select_from(m.ClassLecturer)
        .join(m.Employee, m.Employee.employee_id == m.ClassLecturer.lecturer_id)
        .group_by(m.ClassLecturer.class_id)
        .subquery("section_lecturers")
    )
    enr_sub = (
        select(
            m.Enrollment.class_id.label("class_id"),
            func.count(func.distinct(m.Enrollment.enrollment_id)).label("enrolled_count"),
        )
        .where(valid_enrollment_predicate())
        .group_by(m.Enrollment.class_id)
        .subquery("section_enrollments")
    )

    base = (
        class_q.outerjoin(lec_sub, lec_sub.c.class_id == m.CourseClass.class_id)
        .outerjoin(enr_sub, enr_sub.c.class_id == m.CourseClass.class_id)
        .with_only_columns(
            m.CourseClass.class_id.label("class_id"),
            m.CourseClass.class_code.label("class_code"),
            m.Course.course_code.label("course_code"),
            m.Course.course_name.label("course_name"),
            cf.c.faculty_code.label("faculty_code"),
            cf.c.faculty_name.label("faculty_name"),
            lec_sub.c.lecturer_name.label("lecturer_name"),
            func.coalesce(enr_sub.c.enrolled_count, literal(0)).label("enrolled_count"),
            m.CourseClass.max_capacity.label("max_capacity"),
            m.Semester.semester_code.label("semester_label"),
            m.Semester.academic_year.label("academic_year"),
            m.CourseClass.class_status.label("class_status"),
            maintain_column_froms=True,
        )
        .distinct()
    )
    raw = base.subquery("teaching_sections")
    fill_expr = case(
        (raw.c.max_capacity > 0, raw.c.enrolled_count * 100.0 / raw.c.max_capacity),
        else_=None,
    )
    sub = select(raw, fill_expr.label("fill_rate")).subquery("teaching_sections_fill")

    # Tổng hợp lấp đầy trên toàn phạm vi (trước khi lọc theo mức lấp đầy và phân trang).
    scoped_rows = [dict(r) for r in (await db.execute(select(sub))).mappings()]
    fill_summary = summarize_fill(scoped_rows)

    filtered = select(sub)
    band_cond = _fill_band_condition(sub.c.fill_rate, filters.fill_band)
    if band_cond is not None:
        filtered = filtered.where(band_cond)
    fsub = filtered.subquery("teaching_sections_filtered")
    total = int((await db.execute(select(func.count()).select_from(fsub))).scalar_one() or 0)

    sort_col = {
        "class_code": fsub.c.class_code,
        "course_name": fsub.c.course_name,
        "enrolled_count": fsub.c.enrolled_count,
        "max_capacity": fsub.c.max_capacity,
        "semester_label": fsub.c.semester_label,
        "fill_rate": fsub.c.fill_rate,
    }[filters.sort_by]
    order = (
        sort_col.desc().nulls_last() if filters.sort_dir == "desc" else sort_col.asc().nulls_last()
    )

    rows = (
        await db.execute(
            select(fsub)
            .order_by(order, fsub.c.class_id)
            .offset(filters.offset)
            .limit(filters.limit)
        )
    ).mappings()
    return TeachingSectionsResponse(
        items=[_section_item(dict(r)) for r in rows],
        total=total,
        limit=filters.limit,
        offset=filters.offset,
        fill_summary=fill_summary,
    )


ATTENTION_LIMIT = 10


def _round_fill(value: Any) -> float | None:
    return None if value is None else round(float(value), 1)


def _section_item(row: dict[str, Any]) -> TeachingSectionItem:
    row["fill_rate"] = _round_fill(row.get("fill_rate"))
    return TeachingSectionItem(**row)


def fill_band(fill_rate: float | None) -> str:
    if fill_rate is None:
        return "no_capacity"
    if fill_rate > 100:
        return "over"
    if fill_rate >= CLASS_FULL_FILL_PCT:
        return "full"
    if fill_rate >= CLASS_LOW_FILL_PCT:
        return "mid"
    return "low"


def _fill_band_condition(col: Any, band: str | None) -> Any:
    if band is None:
        return None
    return {
        "no_capacity": col.is_(None),
        "over": col > 100,
        "full": and_(col >= CLASS_FULL_FILL_PCT, col <= 100),
        "mid": and_(col >= CLASS_LOW_FILL_PCT, col < CLASS_FULL_FILL_PCT),
        "low": col < CLASS_LOW_FILL_PCT,
    }[band]


def summarize_fill(rows: list[dict[str, Any]]) -> TeachingFillSummary:
    """Đếm lớp theo mức lấp đầy và chọn lớp cần chú ý: vượt sức chứa trước, rồi lớp vắng nhất."""
    items = [_section_item(dict(r)) for r in rows]
    bands: dict[str, list[TeachingSectionItem]] = {
        k: [] for k in ("low", "mid", "full", "over", "no_capacity")
    }
    for item in items:
        bands[fill_band(item.fill_rate)].append(item)
    with_capacity = [i for i in items if i.fill_rate is not None]
    enrolled = sum(i.enrolled_count for i in with_capacity)
    capacity = sum(i.max_capacity or 0 for i in with_capacity)
    over = sorted(bands["over"], key=lambda i: (-(i.fill_rate or 0), i.class_code))
    low = sorted(bands["low"], key=lambda i: (i.fill_rate or 0, i.class_code))
    attention = over + low
    return TeachingFillSummary(
        low_threshold=CLASS_LOW_FILL_PCT,
        full_threshold=CLASS_FULL_FILL_PCT,
        class_count=len(items),
        no_capacity_count=len(bands["no_capacity"]),
        enrolled_total=enrolled,
        capacity_total=capacity,
        avg_fill_rate=round(enrolled * 100 / capacity, 1) if capacity else None,
        low_count=len(bands["low"]),
        mid_count=len(bands["mid"]),
        full_count=len(bands["full"]),
        over_count=len(bands["over"]),
        attention=attention[:ATTENTION_LIMIT],
        attention_total=len(attention),
    )
