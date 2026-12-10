"""Operational statistics queries for ACADEMIC_STAFF (Nhân viên Đào tạo - PDT)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Date, and_, case, cast, func, literal, or_, select, text

from app.modules.manager.analytics_schemas import ManagerDashboardFilters
from app.modules.staff.stats_schemas import (
    CohortAdvisorAlertItem,
    OperationalClassAlertItem,
    StaffAcademicClassOperationsResponse,
    StaffAcademicGradeProgressResponse,
    StaffAcademicStatsFilters,
    StaffAcademicStudentReadinessResponse,
    UngradedClassActionItem,
)
from app.modules.users import models as m
from app.repositories import manager_teaching_repo as mgr_teaching
from app.repositories import staff_business_repo as business
from app.shared.stats_contracts import (
    StatChart,
    StatChartPoint,
    StatKpiCard,
    StatsEnvelope,
    pct,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


def _to_dash_filters(filters: StaffAcademicStatsFilters) -> ManagerDashboardFilters:
    return ManagerDashboardFilters(
        domain="academic",
        dataset_id=filters.dataset_id,
        academic_year=filters.academic_year,
        semester_code=filters.semester_code,
        faculty_code=filters.faculty_code,
        major_code=filters.major_code,
        year_label=filters.year_label,
    )


async def academic_staff_overview(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    filters: StaffAcademicStatsFilters,
) -> StatsEnvelope:
    """Operational overview for Academic Staff: backlog counts & quick charts."""
    dash_filters = _to_dash_filters(filters)

    stu_q, stu_tbl, _, _ = business.stats_query_for(
        "academic", "students", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    stu_q = business.apply_business_filters(
        stu_q, "academic", "students", departments, dash_filters, subset=False
    )
    stu_sync = business.last_sync(stu_tbl, departments, "academic")
    stu_sub = (
        stu_q.with_only_columns(
            m.Student.student_id.label("student_id"),
            m.Student.cohort_class_id.label("cohort_class_id"),
            m.Faculty.faculty_code.label("faculty_code"),
            m.Faculty.faculty_name.label("faculty_name"),
            (stu_sync if stu_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_acad_stu")
    )
    stu_agg = (
        await db.execute(
            select(
                func.count(stu_sub.c.student_id).label("total_students"),
                func.count(stu_sub.c.student_id)
                .filter(stu_sub.c.cohort_class_id.is_(None))
                .label("no_cohort"),
                func.max(stu_sub.c.last_sync).label("last_sync"),
            ).select_from(stu_sub)
        )
    ).mappings().one()

    class_q, _ = mgr_teaching.build_scoped_classes_query(departments, dash_filters, strict=True)
    has_lec = business.teaching_assignment()
    cls_sub = (
        class_q.with_only_columns(
            m.CourseClass.class_id.label("class_id"),
            func.upper(m.CourseClass.class_status).label("class_status"),
            m.CourseClass.room.label("room"),
            has_lec.label("has_lecturer"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_acad_cls")
    )
    cls_agg = (
        await db.execute(
            select(
                func.count(cls_sub.c.class_id).label("total_classes"),
                func.count(cls_sub.c.class_id)
                .filter(~cls_sub.c.has_lecturer, cls_sub.c.class_status != "CANCELLED")
                .label("missing_lecturer"),
                func.count(cls_sub.c.class_id)
                .filter(
                    or_(cls_sub.c.room.is_(None), func.trim(cls_sub.c.room) == ""),
                    cls_sub.c.class_status != "CANCELLED",
                )
                .label("missing_room"),
            ).select_from(cls_sub)
        )
    ).mappings().one()

    enr_q, _, _, _ = business.stats_query_for(
        "academic", "enrollments", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    enr_q = business.apply_business_filters(
        enr_q, "academic", "enrollments", departments, dash_filters, subset=False
    ).where(mgr_teaching.valid_enrollment_predicate())
    missing_grade_cnt = int(
        (
            await db.execute(
                select(func.count()).select_from(
                    enr_q.where(
                        business.grade_required(), ~business.total_grade()
                    ).with_only_columns(m.Enrollment.enrollment_id, maintain_column_froms=True).distinct().subquery()
                )
            )
        ).scalar_one()
        or 0
    )

    fac_rows = list(
        (
            await db.execute(
                select(
                    stu_sub.c.faculty_code,
                    stu_sub.c.faculty_name,
                    func.count(stu_sub.c.student_id).label("cnt"),
                )
                .where(stu_sub.c.faculty_code.is_not(None))
                .group_by(stu_sub.c.faculty_code, stu_sub.c.faculty_name)
                .order_by(func.count(stu_sub.c.student_id).desc())
            )
        ).mappings()
    )

    tot_stu = int(stu_agg["total_students"] or 0)
    tot_cls = int(cls_agg["total_classes"] or 0)
    miss_lec = int(cls_agg["missing_lecturer"] or 0)
    miss_room = int(cls_agg["missing_room"] or 0)
    no_cohort = int(stu_agg["no_cohort"] or 0)

    kpis = [
        StatKpiCard(
            key="total_students",
            label="Tổng sinh viên quản lý",
            value=tot_stu if tot_stu > 0 else None,
            unit="student",
            unit_label="sinh viên",
            availability_status="AVAILABLE" if tot_stu > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="total_classes",
            label="Lớp học phần đang theo dõi",
            value=tot_cls if tot_cls > 0 else None,
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE" if tot_cls > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="missing_grade_due",
            label="Lượt đăng ký đến hạn nhưng thiếu điểm",
            value=missing_grade_cnt,
            unit="enrollment",
            unit_label="lượt",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="classes_missing_lecturer",
            label="Lớp chưa phân công giảng viên",
            value=miss_lec,
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="classes_missing_room",
            label="Lớp chưa xếp phòng học",
            value=miss_room,
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="students_without_cohort",
            label="Sinh viên chưa xếp lớp sinh hoạt",
            value=no_cohort,
            unit="student",
            unit_label="sinh viên",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="academic_staff_action_backlog",
            title="Tổng hợp đầu việc tác nghiệp cần xử lý (PDT)",
            chart_type="bar",
            counting_unit="record",
            unit_label="hạng mục",
            data_source="app.class, app.enrollment, app.student",
            availability_status="AVAILABLE",
            items=[
                StatChartPoint(key="missing_grade", label="Thiếu điểm đến hạn", value=missing_grade_cnt),
                StatChartPoint(key="missing_lecturer", label="Lớp thiếu giảng viên", value=miss_lec),
                StatChartPoint(key="missing_room", label="Lớp thiếu phòng học", value=miss_room),
                StatChartPoint(key="missing_cohort", label="SV chưa có lớp SH", value=no_cohort),
            ],
        ),
        StatChart(
            chart_id="students_by_faculty",
            title="Phân bố sinh viên theo khoa",
            chart_type="bar",
            counting_unit="student",
            unit_label="sinh viên",
            data_source="app.student, app.faculty",
            availability_status="AVAILABLE" if fac_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["faculty_code"]),
                    label=str(r["faculty_name"] or r["faculty_code"]),
                    value=int(r["cnt"] or 0),
                )
                for r in fac_rows
            ],
        ),
    ]

    return StatsEnvelope(
        role_scope="ACADEMIC_STAFF",
        domain="academic",
        data_freshness=stu_agg.get("last_sync"),
        availability_status="AVAILABLE" if (tot_stu > 0 or tot_cls > 0) else "NO_DATA",
        kpis=kpis,
        charts=charts,
    )


async def academic_staff_grade_entry_progress(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    filters: StaffAcademicStatsFilters,
) -> StaffAcademicGradeProgressResponse:
    """Per-class grade entry completion tracking so Academic Staff can follow up on missing grades."""
    dash_filters = _to_dash_filters(filters)
    enr_q, enr_tbl, _, _ = business.stats_query_for(
        "academic", "enrollments", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    enr_q = (
        business.apply_business_filters(
            enr_q, "academic", "enrollments", departments, dash_filters, subset=False
        )
        .where(mgr_teaching.valid_enrollment_predicate())
        .outerjoin(m.EnrollmentGrade, m.EnrollmentGrade.enrollment_id == m.Enrollment.enrollment_id)
    )
    enr_sync = business.last_sync(enr_tbl, departments, "academic")

    lec_sub = (
        select(
            m.ClassLecturer.class_id.label("class_id"),
            func.string_agg(func.distinct(m.Employee.full_name), ", ").label("lecturer_names"),
        )
        .select_from(m.ClassLecturer)
        .join(m.Employee, m.Employee.employee_id == m.ClassLecturer.lecturer_id)
        .group_by(m.ClassLecturer.class_id)
        .subquery("staff_grade_lecs")
    )

    dedup = (
        enr_q.with_only_columns(
            m.Enrollment.enrollment_id.label("enrollment_id"),
            m.CourseClass.class_id.label("class_id"),
            m.CourseClass.class_code.label("class_code"),
            m.Course.course_code.label("course_code"),
            m.Course.course_name.label("course_name"),
            m.Semester.semester_code.label("semester_code"),
            m.CourseClass.class_status.label("class_status"),
            m.EnrollmentGrade.midterm_score.is_not(None).label("has_midterm"),
            m.EnrollmentGrade.final_score.is_not(None).label("has_final"),
            m.EnrollmentGrade.total_score.is_not(None).label("has_total"),
            (enr_sync if enr_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_grade_dedup")
    )

    cls_agg = (
        select(
            dedup.c.class_id,
            dedup.c.class_code,
            dedup.c.course_code,
            dedup.c.course_name,
            dedup.c.semester_code,
            dedup.c.class_status,
            func.count(dedup.c.enrollment_id).label("enrolled_count"),
            func.count(dedup.c.enrollment_id).filter(dedup.c.has_midterm).label("midterm_count"),
            func.count(dedup.c.enrollment_id).filter(dedup.c.has_final).label("final_count"),
            func.count(dedup.c.enrollment_id).filter(dedup.c.has_total).label("graded_count"),
            func.max(dedup.c.last_sync).label("last_sync"),
        )
        .group_by(
            dedup.c.class_id,
            dedup.c.class_code,
            dedup.c.course_code,
            dedup.c.course_name,
            dedup.c.semester_code,
            dedup.c.class_status,
        )
        .subquery("staff_cls_grade_agg")
    )

    bucket_expr = case(
        (cls_agg.c.graded_count == 0, "0_NONE"),
        (cls_agg.c.graded_count >= cls_agg.c.enrolled_count, "100_COMPLETE"),
        else_="1_99_PARTIAL",
    )
    bucket_rows = {
        str(r["bucket"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(bucket_expr.label("bucket"), func.count().label("cnt"))
                .select_from(cls_agg)
                .group_by(bucket_expr)
            )
        ).mappings()
    }

    overall = (
        await db.execute(
            select(
                func.coalesce(func.sum(cls_agg.c.enrolled_count), 0).label("enrolled"),
                func.coalesce(func.sum(cls_agg.c.midterm_count), 0).label("midterm"),
                func.coalesce(func.sum(cls_agg.c.final_count), 0).label("final"),
                func.coalesce(func.sum(cls_agg.c.graded_count), 0).label("graded"),
                func.max(cls_agg.c.last_sync).label("last_sync"),
            ).select_from(cls_agg)
        )
    ).mappings().one()

    ungraded_rows = list(
        (
            await db.execute(
                select(
                    cls_agg.c.class_id,
                    cls_agg.c.class_code,
                    cls_agg.c.course_code,
                    cls_agg.c.course_name,
                    cls_agg.c.semester_code,
                    cls_agg.c.class_status,
                    lec_sub.c.lecturer_names,
                    cls_agg.c.enrolled_count,
                    cls_agg.c.graded_count,
                    (cls_agg.c.enrolled_count - cls_agg.c.graded_count).label("ungraded_count"),
                )
                .select_from(cls_agg)
                .outerjoin(lec_sub, lec_sub.c.class_id == cls_agg.c.class_id)
                .where(cls_agg.c.graded_count < cls_agg.c.enrolled_count)
                .order_by(
                    case(
                        (func.upper(cls_agg.c.class_status).in_(("COMPLETED", "CLOSED")), 0),
                        else_=1,
                    ),
                    (cls_agg.c.enrolled_count - cls_agg.c.graded_count).desc(),
                )
                .limit(20)
            )
        ).mappings()
    )

    total_enr = int(overall["enrolled"] or 0)
    graded_enr = int(overall["graded"] or 0)
    mid_enr = int(overall["midterm"] or 0)
    fin_enr = int(overall["final"] or 0)

    kpis = [
        StatKpiCard(
            key="classes_fully_graded",
            label="Lớp đã nhập đủ 100% điểm",
            value=bucket_rows.get("100_COMPLETE", 0),
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE" if total_enr > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="classes_partial_or_ungraded",
            label="Lớp chưa hoàn tất nhập điểm",
            value=bucket_rows.get("1_99_PARTIAL", 0) + bucket_rows.get("0_NONE", 0),
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE" if total_enr > 0 else "NO_DATA",
            note=f"Chưa nhập gì (0%): {bucket_rows.get('0_NONE', 0)}; Đang dở: {bucket_rows.get('1_99_PARTIAL', 0)}.",
        ),
        StatKpiCard(
            key="missing_midterm_count",
            label="Lượt thiếu điểm giữa kỳ",
            value=max(0, total_enr - mid_enr) if total_enr > 0 else None,
            unit="enrollment",
            unit_label="lượt",
            availability_status="AVAILABLE" if total_enr > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="missing_final_count",
            label="Lượt thiếu điểm cuối kỳ",
            value=max(0, total_enr - fin_enr) if total_enr > 0 else None,
            unit="enrollment",
            unit_label="lượt",
            availability_status="AVAILABLE" if total_enr > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="grade_completion_rate",
            label="Tiến độ nhập điểm tổng kết",
            value=pct(graded_enr, total_enr),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total_enr > 0 else "NOT_EVALUATED",
        ),
    ]

    charts = [
        StatChart(
            chart_id="class_grade_entry_buckets",
            title="Phân loại lớp học phần theo tiến độ nhập điểm",
            chart_type="donut",
            counting_unit="class",
            unit_label="lớp",
            data_source="app.class, app.enrollment_grade",
            availability_status="AVAILABLE" if total_enr > 0 else "NO_DATA",
            items=[
                StatChartPoint(
                    key="100_COMPLETE",
                    label="Đã nhập đủ 100%",
                    value=bucket_rows.get("100_COMPLETE", 0),
                ),
                StatChartPoint(
                    key="1_99_PARTIAL",
                    label="Đang nhập dở (1-99%)",
                    value=bucket_rows.get("1_99_PARTIAL", 0),
                ),
                StatChartPoint(
                    key="0_NONE",
                    label="Chưa có điểm (0%)",
                    value=bucket_rows.get("0_NONE", 0),
                ),
            ],
        )
    ]

    return StaffAcademicGradeProgressResponse(
        role_scope="ACADEMIC_STAFF",
        domain="academic",
        data_freshness=overall.get("last_sync"),
        availability_status="AVAILABLE" if total_enr > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        classes_needing_grades=[
            UngradedClassActionItem(
                class_id=int(r["class_id"]),
                class_code=str(r["class_code"]),
                course_code=str(r["course_code"]),
                course_name=str(r["course_name"]),
                semester_code=str(r["semester_code"]),
                class_status=str(r["class_status"]),
                lecturer_names=r["lecturer_names"],
                enrolled_count=int(r["enrolled_count"] or 0),
                graded_count=int(r["graded_count"] or 0),
                ungraded_count=int(r["ungraded_count"] or 0),
            )
            for r in ungraded_rows
        ],
    )


async def academic_staff_class_operations(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    filters: StaffAcademicStatsFilters,
) -> StaffAcademicClassOperationsResponse:
    """Class operational anomalies (low enrollment, over capacity, missing room/lecturer) & enrollment velocity."""
    dash_filters = _to_dash_filters(filters)
    class_q, class_tbl = mgr_teaching.build_scoped_classes_query(departments, dash_filters, strict=True)
    class_sync = business.last_sync(class_tbl, departments, "academic")
    has_lec = business.teaching_assignment()

    enr_cnt_sub = (
        select(
            m.Enrollment.class_id.label("class_id"),
            func.count(func.distinct(m.Enrollment.enrollment_id)).label("enrolled_count"),
        )
        .where(mgr_teaching.valid_enrollment_predicate())
        .group_by(m.Enrollment.class_id)
        .subquery("staff_ops_enr_cnt")
    )

    cls_sub = (
        class_q.outerjoin(enr_cnt_sub, enr_cnt_sub.c.class_id == m.CourseClass.class_id)
        .with_only_columns(
            m.CourseClass.class_id.label("class_id"),
            m.CourseClass.class_code.label("class_code"),
            m.Course.course_code.label("course_code"),
            m.Course.course_name.label("course_name"),
            m.Semester.semester_code.label("semester_code"),
            m.CourseClass.class_status.label("class_status"),
            m.CourseClass.room.label("room"),
            m.CourseClass.max_capacity.label("max_capacity"),
            func.coalesce(enr_cnt_sub.c.enrolled_count, literal(0)).label("enrolled_count"),
            has_lec.label("has_lecturer"),
            (class_sync if class_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_ops_classes")
    )

    is_active_cls = func.upper(cls_sub.c.class_status) != "CANCELLED"
    missing_room_cond = or_(cls_sub.c.room.is_(None), func.trim(cls_sub.c.room) == "")
    low_enr_cond = and_(cls_sub.c.enrolled_count <= 10, is_active_cls)
    over_cap_cond = and_(
        cls_sub.c.max_capacity.is_not(None), cls_sub.c.enrolled_count > cls_sub.c.max_capacity
    )
    missing_lec_cond = and_(~cls_sub.c.has_lecturer, is_active_cls)

    alert_rows = list(
        (
            await db.execute(
                select(cls_sub)
                .where(or_(missing_room_cond, low_enr_cond, over_cap_cond, missing_lec_cond))
                .order_by(cls_sub.c.enrolled_count.asc(), cls_sub.c.class_code.asc())
                .limit(25)
            )
        ).mappings()
    )

    agg = (
        await db.execute(
            select(
                func.count(cls_sub.c.class_id).label("total"),
                func.count(cls_sub.c.class_id).filter(missing_lec_cond).label("missing_lec"),
                func.count(cls_sub.c.class_id).filter(missing_room_cond, is_active_cls).label("missing_room"),
                func.count(cls_sub.c.class_id).filter(low_enr_cond).label("low_enr"),
                func.count(cls_sub.c.class_id).filter(over_cap_cond).label("over_cap"),
                func.max(cls_sub.c.last_sync).label("last_sync"),
            ).select_from(cls_sub)
        )
    ).mappings().one()

    # Enrollment registration velocity by date/week
    enr_q, _, _, _ = business.stats_query_for(
        "academic", "enrollments", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    enr_q = business.apply_business_filters(
        enr_q, "academic", "enrollments", departments, dash_filters, subset=False
    )
    period_col = cast(func.date_trunc(filters.granularity, m.Enrollment.enrollment_date), Date)
    vel_rows = list(
        (
            await db.execute(
                enr_q.with_only_columns(
                    period_col.label("period"),
                    func.count(func.distinct(m.Enrollment.enrollment_id)).label("cnt"),
                    maintain_column_froms=True,
                )
                .where(m.Enrollment.enrollment_date.is_not(None))
                .group_by(period_col)
                .order_by(period_col.asc())
                .limit(24)
            )
        ).mappings()
    )

    alerts: list[OperationalClassAlertItem] = []
    for r in alert_rows:
        reasons: list[str] = []
        if not r["has_lecturer"]:
            reasons.append("MISSING_LECTURER")
        if not (r["room"] and str(r["room"]).strip()):
            reasons.append("MISSING_ROOM")
        if int(r["enrolled_count"] or 0) <= 10:
            reasons.append("LOW_ENROLLMENT")
        if r["max_capacity"] is not None and int(r["enrolled_count"] or 0) > int(r["max_capacity"]):
            reasons.append("OVER_CAPACITY")
        alerts.append(
            OperationalClassAlertItem(
                class_id=int(r["class_id"]),
                class_code=str(r["class_code"]),
                course_code=str(r["course_code"]),
                course_name=str(r["course_name"]),
                semester_code=str(r["semester_code"]),
                class_status=str(r["class_status"]),
                enrolled_count=int(r["enrolled_count"] or 0),
                max_capacity=r["max_capacity"],
                room=r["room"],
                has_lecturer=bool(r["has_lecturer"]),
                alert_reasons=reasons,
            )
        )

    total = int(agg["total"] or 0)
    kpis = [
        StatKpiCard(
            key="total_classes",
            label="Tổng lớp học phần",
            value=total if total > 0 else None,
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="classes_missing_lecturer",
            label="Lớp thiếu giảng viên",
            value=int(agg["missing_lec"] or 0),
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="classes_low_enrollment",
            label="Lớp ít sinh viên (≤10 SV)",
            value=int(agg["low_enr"] or 0),
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="classes_over_capacity",
            label="Lớp vượt sĩ số tối đa",
            value=int(agg["over_cap"] or 0),
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="enrollment_velocity",
            title="Lượt đăng ký học phần theo thời gian",
            chart_type="line",
            counting_unit="enrollment",
            unit_label="lượt",
            data_source="app.enrollment",
            availability_status="AVAILABLE" if vel_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=r["period"].isoformat(),
                    label=r["period"].isoformat(),
                    value=int(r["cnt"] or 0),
                )
                for r in vel_rows
            ],
        )
    ]

    return StaffAcademicClassOperationsResponse(
        role_scope="ACADEMIC_STAFF",
        domain="academic",
        data_freshness=agg.get("last_sync"),
        availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        classes_needing_attention=alerts,
    )


async def academic_staff_student_readiness(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    filters: StaffAcademicStatsFilters,
) -> StaffAcademicStudentReadinessResponse:
    """Student profile completeness, cohort class advisor gaps, and students with >=2 failed courses."""
    dash_filters = _to_dash_filters(filters)

    stu_q, stu_tbl, _, _ = business.stats_query_for(
        "academic", "students", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    stu_q = business.apply_business_filters(
        stu_q, "academic", "students", departments, dash_filters, subset=False
    )
    stu_sync = business.last_sync(stu_tbl, departments, "academic")

    stu_sub = (
        stu_q.with_only_columns(
            m.Student.student_id.label("student_id"),
            m.Student.date_of_birth.label("dob"),
            m.Student.gender.label("gender"),
            m.Student.cohort_class_id.label("cohort_class_id"),
            m.Student.applicant_id.label("applicant_id"),
            func.upper(m.Student.student_status).label("student_status"),
            (stu_sync if stu_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_stu_readiness")
    )

    agg = (
        await db.execute(
            select(
                func.count(stu_sub.c.student_id).label("total"),
                func.count(stu_sub.c.student_id).filter(stu_sub.c.dob.is_(None)).label("missing_dob"),
                func.count(stu_sub.c.student_id)
                .filter(or_(stu_sub.c.gender.is_(None), func.trim(stu_sub.c.gender) == ""))
                .label("missing_gender"),
                func.count(stu_sub.c.student_id)
                .filter(stu_sub.c.cohort_class_id.is_(None))
                .label("missing_cohort"),
                func.count(stu_sub.c.student_id)
                .filter(stu_sub.c.applicant_id.is_(None))
                .label("unlinked_applicant"),
                func.max(stu_sub.c.last_sync).label("last_sync"),
            ).select_from(stu_sub)
        )
    ).mappings().one()

    # Cohort classes without advisor
    coh_q, _, _, _ = business.stats_query_for(
        "academic", "cohorts", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    coh_q = business.apply_business_filters(
        coh_q, "academic", "cohorts", departments, dash_filters, subset=False
    )
    stu_cnt_sub = (
        select(
            m.Student.cohort_class_id.label("cohort_class_id"),
            func.count(func.distinct(m.Student.student_id)).label("student_count"),
        )
        .where(m.Student.cohort_class_id.is_not(None))
        .group_by(m.Student.cohort_class_id)
        .subquery("cohort_stu_cnt")
    )
    coh_rows = list(
        (
            await db.execute(
                coh_q.outerjoin(
                    stu_cnt_sub, stu_cnt_sub.c.cohort_class_id == m.CohortClass.cohort_class_id
                )
                .with_only_columns(
                    m.CohortClass.cohort_class_id.label("cohort_class_id"),
                    m.CohortClass.cohort_code.label("cohort_code"),
                    m.CohortClass.cohort_name.label("cohort_name"),
                    m.Program.program_code.label("program_code"),
                    m.AdmissionYear.year_label.label("year_label"),
                    m.CohortClass.advisor_lecturer_id.is_not(None).label("has_advisor"),
                    func.coalesce(stu_cnt_sub.c.student_count, literal(0)).label("student_count"),
                    maintain_column_froms=True,
                )
                .where(m.CohortClass.advisor_lecturer_id.is_(None))
                .distinct()
                .order_by(text("student_count DESC"))
                .limit(20)
            )
        ).mappings()
    )

    total = int(agg["total"] or 0)
    kpis = [
        StatKpiCard(
            key="total_students",
            label="Tổng hồ sơ sinh viên",
            value=total if total > 0 else None,
            unit="student",
            unit_label="sinh viên",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="students_missing_cohort",
            label="SV chưa xếp lớp sinh hoạt",
            value=int(agg["missing_cohort"] or 0),
            unit="student",
            unit_label="sinh viên",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="cohorts_missing_advisor",
            label="Lớp sinh hoạt chưa có cố vấn học tập",
            value=len(coh_rows),
            unit="cohort",
            unit_label="lớp SH",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="students_missing_dob",
            label="SV thiếu ngày sinh",
            value=int(agg["missing_dob"] or 0),
            unit="student",
            unit_label="sinh viên",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="student_missing_fields",
            title="Hồ sơ sinh viên thiếu thông tin bổ sung",
            chart_type="bar",
            counting_unit="student",
            unit_label="sinh viên",
            data_source="app.student",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
            items=[
                StatChartPoint(
                    key="cohort_class_id",
                    label="Chưa xếp lớp sinh hoạt",
                    value=int(agg["missing_cohort"] or 0),
                ),
                StatChartPoint(
                    key="date_of_birth",
                    label="Thiếu ngày sinh",
                    value=int(agg["missing_dob"] or 0),
                ),
                StatChartPoint(
                    key="gender",
                    label="Thiếu giới tính",
                    value=int(agg["missing_gender"] or 0),
                ),
                StatChartPoint(
                    key="applicant_id",
                    label="Chưa liên kết hồ sơ tuyển sinh (legacy)",
                    value=int(agg["unlinked_applicant"] or 0),
                ),
            ],
        )
    ]

    return StaffAcademicStudentReadinessResponse(
        role_scope="ACADEMIC_STAFF",
        domain="academic",
        data_freshness=agg.get("last_sync"),
        availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        cohorts_without_advisor=[
            CohortAdvisorAlertItem(
                cohort_class_id=int(r["cohort_class_id"]),
                cohort_code=str(r["cohort_code"]),
                cohort_name=str(r["cohort_name"]),
                program_code=str(r["program_code"]),
                year_label=str(r["year_label"]),
                student_count=int(r["student_count"] or 0),
                has_advisor=bool(r["has_advisor"]),
            )
            for r in coh_rows
        ],
    )
