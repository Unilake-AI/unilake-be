"""Production statistics queries for ACADEMIC_MANAGER (Phòng Đào tạo - PDT)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import case, func, literal, or_, select

from app.modules.manager.analytics_schemas import ManagerDashboardFilters
from app.modules.manager.stats_schemas import (
    AcademicCurriculumHealthResponse,
    AcademicExamsGradesResponse,
    AcademicRiskFacultyItem,
    AcademicStatsFilters,
    AcademicStudentsRetentionResponse,
    AcademicTeachingCapacityResponse,
    CohortRetentionItem,
    HighFailCourseItem,
    LecturerWorkloadSummaryItem,
    ProgramCurriculumCoverageItem,
)
from app.modules.users import models as m
from app.repositories import manager_analytics_repo as mgr_analytics
from app.repositories import manager_teaching_repo as mgr_teaching
from app.repositories import staff_business_repo as business
from app.shared.stats_contracts import (
    StatChart,
    StatChartPoint,
    StatChartSeries,
    StatKpiCard,
    StatsEnvelope,
    UnsupportedNotice,
    pct,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess


def _academic_depts(access: ManagerAccess) -> tuple[int, ...]:
    access.require_scope("academic")
    return tuple(dept_id for area, dept_id in access.scopes if area == "academic")


def _to_dash_filters(filters: AcademicStatsFilters) -> ManagerDashboardFilters:
    return ManagerDashboardFilters(
        domain="academic",
        dataset_id=filters.dataset_id,
        academic_year=filters.academic_year,
        semester_code=filters.semester_code,
        faculty_code=filters.faculty_code,
        major_code=filters.major_code,
        year_label=filters.year_label,
    )


async def academic_overview(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AcademicStatsFilters,
) -> StatsEnvelope:
    """Executive Academic Overview: KPIs, degree donut, 6-term trend, faculty pass rates."""
    departments = _academic_depts(access)
    dash_filters = _to_dash_filters(filters)
    dash = await mgr_analytics.read_domain_dashboard(db, access, dash_filters)
    metric_map = {item.metric_key: item for item in dash.metrics}

    # Student status & degree level breakdown from scoped student query
    student_q, _, _, _ = business.stats_query_for(
        "academic", "students", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    student_q = business.apply_business_filters(
        student_q, "academic", "students", departments, dash_filters, subset=False
    )

    deg_rows = list(
        (
            await db.execute(
                student_q.with_only_columns(
                    m.Program.degree_level.label("degree_level"),
                    func.count(func.distinct(m.Student.student_id)).label("cnt"),
                    maintain_column_froms=True,
                )
                .group_by(m.Program.degree_level)
                .order_by(func.count(func.distinct(m.Student.student_id)).desc())
            )
        ).mappings()
    )
    status_rows = list(
        (
            await db.execute(
                student_q.with_only_columns(
                    func.upper(m.Student.student_status).label("st"),
                    func.count(func.distinct(m.Student.student_id)).label("cnt"),
                    maintain_column_froms=True,
                ).group_by(func.upper(m.Student.student_status))
            )
        ).mappings()
    )
    status_counts = {str(r["st"]): int(r["cnt"] or 0) for r in status_rows}
    graduated = status_counts.get("GRADUATED", 0)
    suspended_dropped = status_counts.get("SUSPENDED", 0) + status_counts.get("DROPPED", 0)

    kpis: list[StatKpiCard] = []
    for key in (
        "unique_students",
        "active_students",
        "total_programs",
        "total_classes",
        "lecturer_assignment_rate",
        "pass_rate",
        "grade_completion_rate",
    ):
        m_val = metric_map.get(key)
        if m_val is not None:
            kpis.append(
                StatKpiCard(
                    key=m_val.metric_key,
                    label=m_val.business_label,
                    value=m_val.value,
                    unit=m_val.counting_unit,
                    unit_label=m_val.unit_label,
                    availability_status=m_val.availability_status,
                    note=m_val.note,
                )
            )
    total_stu = int(metric_map["unique_students"].value or 0) if metric_map.get("unique_students") else 0
    kpis.extend(
        [
            StatKpiCard(
                key="graduated_students",
                label="Sinh viên đã tốt nghiệp",
                value=graduated if total_stu > 0 else None,
                unit="student",
                unit_label="sinh viên",
                availability_status="AVAILABLE" if total_stu > 0 else "NO_DATA",
            ),
            StatKpiCard(
                key="suspended_or_dropped_students",
                label="Sinh viên bảo lưu / thôi học",
                value=suspended_dropped if total_stu > 0 else None,
                unit="student",
                unit_label="sinh viên",
                availability_status="AVAILABLE" if total_stu > 0 else "NO_DATA",
            ),
        ]
    )

    degree_labels = {"BACHELOR": "Đại học", "ENGINEER": "Kỹ sư", "MASTER": "Thạc sĩ", "DOCTOR": "Tiến sĩ"}
    charts: list[StatChart] = [
        StatChart(
            chart_id="students_by_degree_level",
            title="Quy mô người học theo bậc đào tạo",
            chart_type="donut",
            counting_unit="student",
            unit_label="sinh viên",
            data_source="app.student, app.program",
            availability_status="AVAILABLE" if deg_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["degree_level"]),
                    label=degree_labels.get(str(r["degree_level"]).upper(), str(r["degree_level"])),
                    value=int(r["cnt"] or 0),
                    extra={"share_pct": pct(int(r["cnt"] or 0), total_stu)},
                )
                for r in deg_rows
            ],
        )
    ]

    if dash.student_enrollment_trend is not None:
        charts.append(
            StatChart(
                chart_id="student_enrollment_trend",
                title="Xu hướng sinh viên đăng ký 6 học kỳ gần nhất",
                chart_type="line",
                counting_unit="student",
                unit_label="sinh viên",
                data_source="app.enrollment, app.semester",
                availability_status=dash.student_enrollment_trend.availability_status,
                items=[
                    StatChartPoint(
                        key=it.semester_code,
                        label=it.semester_name,
                        value=it.student_count,
                        extra={"academic_year": it.academic_year, "period_order": it.period_order},
                    )
                    for it in dash.student_enrollment_trend.items
                ],
                note=dash.student_enrollment_trend.note,
            )
        )

    if dash.faculty_performance is not None:
        charts.append(
            StatChart(
                chart_id="faculty_pass_rate",
                title="Tỷ lệ qua học phần theo khoa",
                chart_type="bar",
                counting_unit="percentage",
                unit_label="%",
                data_source="app.enrollment, app.enrollment_grade, app.faculty",
                availability_status="AVAILABLE" if dash.faculty_performance else "NO_DATA",
                items=[
                    StatChartPoint(
                        key=fp.department_code,
                        label=fp.department_name,
                        value=fp.pass_rate if fp.pass_rate is not None else 0,
                        extra={
                            "student_count": fp.student_count,
                            "total_enrollments": fp.total_enrollments,
                            "graded_count": fp.graded_count,
                            "grade_completion_rate": fp.grade_completion_rate,
                            "previous_pass_rate": fp.previous_pass_rate,
                            "change_pp": fp.change_pp,
                            "availability_status": fp.availability_status,
                        },
                    )
                    for fp in dash.faculty_performance
                ],
            )
        )

    return StatsEnvelope(
        role_scope="ACADEMIC_MANAGER",
        domain="academic",
        data_freshness=dash.data_freshness,
        availability_status="AVAILABLE" if total_stu > 0 or dash.charts else "NO_DATA",
        kpis=kpis,
        charts=charts,
        unsupported=[
            UnsupportedNotice(
                feature_key="gpa",
                label="Điểm trung bình tích lũy (GPA) toàn khóa",
                reason="Chưa có bảng/quy chế tính GPA tích lũy chính thức trong cơ sở dữ liệu.",
            ),
            UnsupportedNotice(
                feature_key="on_time_graduation_rate",
                label="Tỷ lệ tốt nghiệp đúng hạn & hồ sơ xét tốt nghiệp",
                reason="Chưa có bảng dữ liệu xét tốt nghiệp và văn bằng trong schema hiện tại.",
            ),
        ],
        note=dash.note,
    )


async def academic_students_retention(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AcademicStatsFilters,
) -> AcademicStudentsRetentionResponse:
    """Student structure, cohort retention/attrition, cohort_class coverage & academic risk."""
    departments = _academic_depts(access)
    dash_filters = _to_dash_filters(filters)

    student_q, student_tbl, _, _ = business.stats_query_for(
        "academic", "students", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    student_q = business.apply_business_filters(
        student_q, "academic", "students", departments, dash_filters, subset=False
    )
    stu_sync = business.last_sync(student_tbl, departments, "academic")
    st_upper = func.upper(m.Student.student_status)

    dedup_stu = (
        student_q.with_only_columns(
            m.Student.student_id.label("student_id"),
            m.AdmissionYear.year_label.label("year_label"),
            m.Faculty.faculty_code.label("faculty_code"),
            m.Faculty.faculty_name.label("faculty_name"),
            m.Student.cohort_class_id.label("cohort_class_id"),
            m.Student.gender.label("gender"),
            st_upper.label("student_status"),
            (stu_sync if stu_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("scoped_students")
    )

    cohort_rows = list(
        (
            await db.execute(
                select(
                    dedup_stu.c.year_label,
                    func.count(func.distinct(dedup_stu.c.student_id)).label("total"),
                    func.count(func.distinct(dedup_stu.c.student_id))
                    .filter(dedup_stu.c.student_status.in_(("ACTIVE", "STUDYING", "ENROLLED")))
                    .label("active_count"),
                    func.count(func.distinct(dedup_stu.c.student_id))
                    .filter(dedup_stu.c.student_status == "GRADUATED")
                    .label("graduated_count"),
                    func.count(func.distinct(dedup_stu.c.student_id))
                    .filter(dedup_stu.c.student_status == "SUSPENDED")
                    .label("suspended_count"),
                    func.count(func.distinct(dedup_stu.c.student_id))
                    .filter(dedup_stu.c.student_status == "DROPPED")
                    .label("dropped_count"),
                    func.max(dedup_stu.c.last_sync).label("last_sync"),
                )
                .group_by(dedup_stu.c.year_label)
                .order_by(dedup_stu.c.year_label.asc())
            )
        ).mappings()
    )

    cohorts: list[CohortRetentionItem] = []
    total_students = 0
    total_active = 0
    total_graduated = 0
    total_suspended = 0
    total_dropped = 0
    freshness = None
    for r in cohort_rows:
        tot = int(r["total"] or 0)
        act = int(r["active_count"] or 0)
        grad = int(r["graduated_count"] or 0)
        susp = int(r["suspended_count"] or 0)
        drop = int(r["dropped_count"] or 0)
        other = max(0, tot - act - grad - susp - drop)
        total_students += tot
        total_active += act
        total_graduated += grad
        total_suspended += susp
        total_dropped += drop
        if r.get("last_sync") and (freshness is None or r["last_sync"] > freshness):
            freshness = r["last_sync"]
        cohorts.append(
            CohortRetentionItem(
                year_label=str(r["year_label"] or "Chưa xác định"),
                total_students=tot,
                active_count=act,
                graduated_count=grad,
                suspended_count=susp,
                dropped_count=drop,
                other_count=other,
                retention_rate_pct=pct(act + grad, tot),
                attrition_rate_pct=pct(susp + drop, tot),
            )
        )

    # Students with at least one failed grade (academic risk indicator)
    enr_q, _, _, _ = business.stats_query_for(
        "academic", "enrollments", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    enr_q = business.apply_business_filters(
        enr_q, "academic", "enrollments", departments, dash_filters, subset=False
    ).outerjoin(m.EnrollmentGrade, m.EnrollmentGrade.enrollment_id == m.Enrollment.enrollment_id)

    failed_stu_sub = (
        enr_q.where(mgr_analytics._failing_grade_predicate())
        .with_only_columns(
            m.Enrollment.student_id.label("student_id"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("failed_students")
    )

    # Incomplete student profile condition (same contract fields as manager_analytics)
    incomplete_cond = or_(
        mgr_analytics._is_blank_text(m.Student.student_code),
        mgr_analytics._is_blank_text(m.Student.full_name),
        m.Student.program_id.is_(None),
        m.Student.admission_year_id.is_(None),
        mgr_analytics._is_blank_text(m.Student.student_status),
    )
    fac_sub = (
        student_q.outerjoin(failed_stu_sub, failed_stu_sub.c.student_id == m.Student.student_id)
        .with_only_columns(
            m.Student.student_id.label("student_id"),
            m.Faculty.faculty_code.label("faculty_code"),
            m.Faculty.faculty_name.label("faculty_name"),
            m.Student.cohort_class_id.label("cohort_class_id"),
            st_upper.label("student_status"),
            failed_stu_sub.c.student_id.is_not(None).label("has_failed_grade"),
            incomplete_cond.label("is_incomplete"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("faculty_risk_stu")
    )
    fac_rows = list(
        (
            await db.execute(
                select(
                    fac_sub.c.faculty_code,
                    fac_sub.c.faculty_name,
                    func.count(func.distinct(fac_sub.c.student_id)).label("total_students"),
                    func.count(func.distinct(fac_sub.c.student_id))
                    .filter(fac_sub.c.cohort_class_id.is_not(None))
                    .label("cohort_assigned"),
                    func.count(func.distinct(fac_sub.c.student_id))
                    .filter(fac_sub.c.student_status.in_(("SUSPENDED", "DROPPED")))
                    .label("suspended_or_dropped"),
                    func.count(func.distinct(fac_sub.c.student_id))
                    .filter(fac_sub.c.has_failed_grade)
                    .label("with_failed"),
                    func.count(func.distinct(fac_sub.c.student_id))
                    .filter(fac_sub.c.is_incomplete)
                    .label("incomplete"),
                )
                .where(fac_sub.c.faculty_code.is_not(None))
                .group_by(fac_sub.c.faculty_code, fac_sub.c.faculty_name)
                .order_by(func.count(func.distinct(fac_sub.c.student_id)).desc())
            )
        ).mappings()
    )
    by_faculty = [
        AcademicRiskFacultyItem(
            faculty_code=str(r["faculty_code"]),
            faculty_name=str(r["faculty_name"] or r["faculty_code"]),
            total_students=int(r["total_students"] or 0),
            cohort_assigned_students=int(r["cohort_assigned"] or 0),
            suspended_or_dropped=int(r["suspended_or_dropped"] or 0),
            students_with_failed_grades=int(r["with_failed"] or 0),
            incomplete_profiles=int(r["incomplete"] or 0),
        )
        for r in fac_rows
    ]
    total_cohort_assigned = sum(f.cohort_assigned_students for f in by_faculty)
    total_failed_students = sum(f.students_with_failed_grades for f in by_faculty)

    retention_rate = pct(total_active + total_graduated, total_students)
    cohort_coverage = pct(total_cohort_assigned, total_students)

    kpis = [
        StatKpiCard(
            key="total_students",
            label="Tổng sinh viên duy nhất",
            value=total_students if total_students > 0 else None,
            unit="student",
            unit_label="sinh viên",
            availability_status="AVAILABLE" if total_students > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="cohort_retention_rate",
            label="Tỷ trọng hồ sơ đang học hoặc đã tốt nghiệp hiện tại",
            note="Không phải retention theo thời gian; thiếu lịch sử trạng thái.",
            value=retention_rate,
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if retention_rate is not None else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="suspended_students",
            label="Sinh viên đang bảo lưu / tạm ngừng",
            value=total_suspended if total_students > 0 else None,
            unit="student",
            unit_label="sinh viên",
            availability_status="AVAILABLE" if total_students > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="dropped_students",
            label="Sinh viên thôi học",
            value=total_dropped if total_students > 0 else None,
            unit="student",
            unit_label="sinh viên",
            availability_status="AVAILABLE" if total_students > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="cohort_class_coverage_rate",
            label="Tỷ lệ đã xếp lớp sinh hoạt",
            value=cohort_coverage,
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if cohort_coverage is not None else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="students_with_failed_grades",
            label="Sinh viên có học phần điểm F",
            value=total_failed_students if total_students > 0 else None,
            unit="student",
            unit_label="sinh viên",
            availability_status="AVAILABLE" if total_students > 0 else "NO_DATA",
        ),
    ]

    charts = [
        StatChart(
            chart_id="cohort_retention_breakdown",
            title="Cơ cấu trạng thái hiện tại theo khóa tuyển sinh",
            chart_type="stacked_bar",
            counting_unit="student",
            unit_label="sinh viên",
            data_source="app.student, app.admission_year",
            availability_status="AVAILABLE" if cohorts else "NO_DATA",
            series=[
                StatChartSeries(
                    series_key="active",
                    label="Đang học",
                    unit="sinh viên",
                    points=[
                        StatChartPoint(key=c.year_label, label=c.year_label, value=c.active_count)
                        for c in cohorts
                    ],
                ),
                StatChartSeries(
                    series_key="graduated",
                    label="Đã tốt nghiệp",
                    unit="sinh viên",
                    points=[
                        StatChartPoint(key=c.year_label, label=c.year_label, value=c.graduated_count)
                        for c in cohorts
                    ],
                ),
                StatChartSeries(
                    series_key="suspended",
                    label="Bảo lưu / Tạm ngừng",
                    unit="sinh viên",
                    points=[
                        StatChartPoint(key=c.year_label, label=c.year_label, value=c.suspended_count)
                        for c in cohorts
                    ],
                ),
                StatChartSeries(
                    series_key="dropped",
                    label="Thôi học",
                    unit="sinh viên",
                    points=[
                        StatChartPoint(key=c.year_label, label=c.year_label, value=c.dropped_count)
                        for c in cohorts
                    ],
                ),
            ],
            items=[
                StatChartPoint(
                    key=c.year_label,
                    label=c.year_label,
                    value=c.retention_rate_pct or 0,
                    extra={
                        "total_students": c.total_students,
                        "retention_rate_pct": c.retention_rate_pct,
                        "attrition_rate_pct": c.attrition_rate_pct,
                    },
                )
                for c in cohorts
            ],
        )
    ]

    return AcademicStudentsRetentionResponse(
        role_scope="ACADEMIC_MANAGER",
        domain="academic",
        data_freshness=freshness,
        availability_status="AVAILABLE" if total_students > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        cohorts=cohorts,
        by_faculty=by_faculty,
        note="Phân tích dựa trên app.student và app.enrollment_grade. Chưa bao gồm lý do bảo lưu/chuyển ngành do không có bảng quyết định học vụ chi tiết.",
    )


async def academic_teaching_capacity(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AcademicStatsFilters,
) -> AcademicTeachingCapacityResponse:
    """Teaching organization, room & capacity utilization, and DB-backed lecturer workload."""
    departments = _academic_depts(access)
    dash_filters = _to_dash_filters(filters)
    class_q, class_tbl = mgr_teaching.build_scoped_classes_query(departments, dash_filters, strict=True)
    class_sync = business.last_sync(class_tbl, departments, "academic")

    enr_cnt_sub = (
        select(
            m.Enrollment.class_id.label("class_id"),
            func.count(func.distinct(m.Enrollment.enrollment_id)).label("enrolled_count"),
        )
        .where(mgr_teaching.valid_enrollment_predicate())
        .group_by(m.Enrollment.class_id)
        .subquery("class_enr_counts")
    )
    has_lec = business.teaching_assignment()

    cls_sub = (
        class_q.outerjoin(enr_cnt_sub, enr_cnt_sub.c.class_id == m.CourseClass.class_id)
        .with_only_columns(
            m.CourseClass.class_id.label("class_id"),
            m.CourseClass.max_capacity.label("max_capacity"),
            m.CourseClass.room.label("room"),
            func.upper(m.CourseClass.class_status).label("class_status"),
            func.coalesce(enr_cnt_sub.c.enrolled_count, literal(0)).label("enrolled_count"),
            has_lec.label("has_lecturer"),
            (class_sync if class_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("scoped_classes_cap")
    )

    summary = (
        await db.execute(
            select(
                func.count(cls_sub.c.class_id).label("total_classes"),
                func.count(cls_sub.c.class_id).filter(cls_sub.c.has_lecturer).label("assigned_classes"),
                func.count(cls_sub.c.class_id).filter(~cls_sub.c.has_lecturer).label("unassigned_classes"),
                func.count(cls_sub.c.class_id)
                .filter(or_(cls_sub.c.room.is_(None), func.trim(cls_sub.c.room) == ""))
                .label("missing_room_classes"),
                func.count(cls_sub.c.class_id)
                .filter(cls_sub.c.enrolled_count <= 10, cls_sub.c.class_status != "CANCELLED")
                .label("low_enrollment_classes"),
                func.count(cls_sub.c.class_id)
                .filter(
                    cls_sub.c.max_capacity.is_not(None),
                    cls_sub.c.enrolled_count > cls_sub.c.max_capacity,
                )
                .label("over_capacity_classes"),
                func.coalesce(
                    func.sum(cls_sub.c.enrolled_count).filter(cls_sub.c.max_capacity > 0), 0
                ).label("bounded_enrolled"),
                func.coalesce(
                    func.sum(cls_sub.c.max_capacity).filter(cls_sub.c.max_capacity > 0), 0
                ).label("bounded_capacity"),
                func.max(cls_sub.c.last_sync).label("last_sync"),
            ).select_from(cls_sub)
        )
    ).mappings().one()

    total_classes = int(summary["total_classes"] or 0)
    assigned_classes = int(summary["assigned_classes"] or 0)
    unassigned_classes = int(summary["unassigned_classes"] or 0)
    missing_room = int(summary["missing_room_classes"] or 0)
    low_enr = int(summary["low_enrollment_classes"] or 0)
    over_cap = int(summary["over_capacity_classes"] or 0)
    bounded_enrolled = int(summary["bounded_enrolled"] or 0)
    bounded_capacity = int(summary["bounded_capacity"] or 0)

    fill_rate = pct(bounded_enrolled, bounded_capacity)
    assign_rate = pct(assigned_classes, total_classes)

    # Class status breakdown
    status_rows = list(
        (
            await db.execute(
                select(cls_sub.c.class_status, func.count().label("cnt"))
                .select_from(cls_sub)
                .group_by(cls_sub.c.class_status)
                .order_by(func.count().desc())
            )
        ).mappings()
    )

    # Capacity utilization buckets
    cap_bucket = case(
        (cls_sub.c.max_capacity.is_(None), "UNLIMITED"),
        (cls_sub.c.max_capacity <= 0, "UNLIMITED"),
        (cls_sub.c.enrolled_count > cls_sub.c.max_capacity, "OVER_CAPACITY"),
        (cls_sub.c.enrolled_count * 10 >= cls_sub.c.max_capacity * 9, "NEAR_FULL_90_100"),
        (cls_sub.c.enrolled_count * 2 >= cls_sub.c.max_capacity, "OPTIMAL_50_89"),
        else_="UNDER_50",
    )
    cap_rows = {
        str(r["bucket"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(cap_bucket.label("bucket"), func.count().label("cnt"))
                .select_from(cls_sub)
                .group_by(cap_bucket)
            )
        ).mappings()
    }

    # Lecturer workload (distinct classes, credit_hours sum across distinct classes, enrolled sum)
    lec_cls_sub = (
        class_q.join(m.ClassLecturer, m.ClassLecturer.class_id == m.CourseClass.class_id)
        .join(m.Employee, m.Employee.employee_id == m.ClassLecturer.lecturer_id)
        .outerjoin(enr_cnt_sub, enr_cnt_sub.c.class_id == m.CourseClass.class_id)
        .with_only_columns(
            m.ClassLecturer.lecturer_id.label("lecturer_id"),
            m.Employee.employee_code.label("employee_code"),
            m.Employee.full_name.label("lecturer_name"),
            m.CourseClass.class_id.label("class_id"),
            m.Course.credit_hours.label("credit_hours"),
            func.coalesce(enr_cnt_sub.c.enrolled_count, literal(0)).label("enrolled_count"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("lec_class_workload")
    )
    lec_rows = list(
        (
            await db.execute(
                select(
                    lec_cls_sub.c.lecturer_id,
                    lec_cls_sub.c.employee_code,
                    lec_cls_sub.c.lecturer_name,
                    func.count(func.distinct(lec_cls_sub.c.class_id)).label("classes_count"),
                    func.coalesce(func.sum(lec_cls_sub.c.credit_hours), 0).label("total_credits"),
                    func.coalesce(func.sum(lec_cls_sub.c.enrolled_count), 0).label(
                        "assigned_enrollments"
                    ),
                )
                .group_by(
                    lec_cls_sub.c.lecturer_id,
                    lec_cls_sub.c.employee_code,
                    lec_cls_sub.c.lecturer_name,
                )
                .order_by(
                    func.coalesce(func.sum(lec_cls_sub.c.credit_hours), 0).desc(),
                    func.count(func.distinct(lec_cls_sub.c.class_id)).desc(),
                    lec_cls_sub.c.lecturer_name,
                )
                .limit(15)
            )
        ).mappings()
    )
    top_lecturers = [
        LecturerWorkloadSummaryItem(
            lecturer_id=int(r["lecturer_id"]),
            employee_code=r["employee_code"],
            lecturer_name=str(r["lecturer_name"]),
            classes_count=int(r["classes_count"] or 0),
            total_credits=int(r["total_credits"] or 0),
            assigned_enrollments=int(r["assigned_enrollments"] or 0),
        )
        for r in lec_rows
    ]

    kpis = [
        StatKpiCard(
            key="total_classes",
            label="Tổng lớp học phần",
            value=total_classes if total_classes > 0 else None,
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE" if total_classes > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="lecturer_assignment_rate",
            label="Tỷ lệ đã phân công giảng viên",
            value=assign_rate,
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if assign_rate is not None else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="unassigned_classes",
            label="Lớp chưa phân công giảng viên",
            value=unassigned_classes if total_classes > 0 else None,
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE" if total_classes > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="capacity_utilization_rate",
            label="Tỷ lệ lấp đầy sĩ số",
            value=fill_rate,
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if fill_rate is not None else "NOT_EVALUATED",
            note="Tính trên các lớp có cấu hình max_capacity > 0.",
        ),
        StatKpiCard(
            key="missing_room_classes",
            label="Lớp chưa xếp phòng học",
            value=missing_room if total_classes > 0 else None,
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE" if total_classes > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="low_or_over_capacity_classes",
            label="Lớp ít sĩ số (≤10) / Vượt trần",
            value=low_enr + over_cap if total_classes > 0 else None,
            unit="class",
            unit_label="lớp",
            availability_status="AVAILABLE" if total_classes > 0 else "NO_DATA",
            note=f"Ít sĩ số: {low_enr} lớp; Vượt trần max_capacity: {over_cap} lớp.",
        ),
    ]

    cap_labels = (
        ("UNDER_50", "Dưới 50% sức chứa"),
        ("OPTIMAL_50_89", "50% - 89% sức chứa"),
        ("NEAR_FULL_90_100", "90% - 100% sức chứa"),
        ("OVER_CAPACITY", "Vượt trần sức chứa"),
        ("UNLIMITED", "Chưa giới hạn sĩ số"),
    )
    charts = [
        StatChart(
            chart_id="classes_by_status",
            title="Cơ cấu lớp học phần theo trạng thái",
            chart_type="donut",
            counting_unit="class",
            unit_label="lớp",
            data_source="app.class",
            availability_status="AVAILABLE" if status_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["class_status"]),
                    label=str(r["class_status"]),
                    value=int(r["cnt"] or 0),
                )
                for r in status_rows
            ],
        ),
        StatChart(
            chart_id="class_capacity_utilization",
            title="Phân bố mức độ lấp đầy sĩ số lớp học phần",
            chart_type="bar",
            counting_unit="class",
            unit_label="lớp",
            data_source="app.class, app.enrollment",
            availability_status="AVAILABLE" if total_classes > 0 else "NO_DATA",
            items=[
                StatChartPoint(key=k, label=lbl, value=cap_rows.get(k, 0))
                for k, lbl in cap_labels
            ],
        ),
        StatChart(
            chart_id="lecturer_workload_credits",
            title="Top giảng viên theo số tín chỉ và lớp phụ trách",
            chart_type="bar",
            counting_unit="credit",
            unit_label="tín chỉ",
            data_source="app.class_lecturer, app.course, app.enrollment",
            availability_status="AVAILABLE" if top_lecturers else "NO_DATA",
            items=[
                StatChartPoint(
                    key=it.employee_code or str(it.lecturer_id),
                    label=it.lecturer_name,
                    value=it.total_credits,
                    extra={
                        "classes_count": it.classes_count,
                        "assigned_enrollments": it.assigned_enrollments,
                    },
                )
                for it in top_lecturers
            ],
        ),
    ]

    return AcademicTeachingCapacityResponse(
        role_scope="ACADEMIC_MANAGER",
        domain="academic",
        data_freshness=summary.get("last_sync"),
        availability_status="AVAILABLE" if total_classes > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        top_lecturers=top_lecturers,
        unsupported=[
            UnsupportedNotice(
                feature_key="timetable_hours_and_conflicts",
                label="Khối lượng giờ TKB theo ngày/tuần & Xung đột lịch giảng",
                reason="CSDL hiện tại lưu lớp học phần (app.class) và phân công giảng viên (app.class_lecturer), chưa có bảng chi tiết ca học/khung giờ/lịch TKB.",
            )
        ],
        note="Khối lượng giảng viên được tính theo số lớp, tổng tín chỉ học phần và lượt sinh viên đăng ký hợp lệ từ DB thực tế.",
    )


async def academic_exams_grades(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AcademicStatsFilters,
) -> AcademicExamsGradesResponse:
    """Grade completion progress, letter grade & score distributions, high-fail courses."""
    departments = _academic_depts(access)
    dash_filters = _to_dash_filters(filters)

    enr_q, enr_tbl, _, _ = business.stats_query_for(
        "academic", "enrollments", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    enr_q = business.apply_business_filters(
        enr_q, "academic", "enrollments", departments, dash_filters, subset=False
    ).where(mgr_teaching.valid_enrollment_predicate())
    enr_sync = business.last_sync(enr_tbl, departments, "academic")
    enr_graded_q = enr_q.outerjoin(
        m.EnrollmentGrade, m.EnrollmentGrade.enrollment_id == m.Enrollment.enrollment_id
    )

    dedup = (
        enr_graded_q.with_only_columns(
            m.Enrollment.enrollment_id.label("enrollment_id"),
            m.Course.course_code.label("course_code"),
            m.Course.course_name.label("course_name"),
            m.Course.credit_hours.label("credit_hours"),
            m.Faculty.faculty_code.label("faculty_code"),
            m.Faculty.faculty_name.label("faculty_name"),
            m.EnrollmentGrade.midterm_score.label("midterm_score"),
            m.EnrollmentGrade.final_score.label("final_score"),
            m.EnrollmentGrade.total_score.label("total_score"),
            m.EnrollmentGrade.grade_value.label("grade_value"),
            func.upper(func.trim(m.EnrollmentGrade.letter_grade)).label("letter_grade"),
            case((mgr_analytics._passing_grade_predicate(), 1), else_=0).label("is_passed"),
            case((mgr_analytics._failing_grade_predicate(), 1), else_=0).label("is_failed"),
            (enr_sync if enr_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("dedup_grades")
    )

    agg = (
        await db.execute(
            select(
                func.count(dedup.c.enrollment_id).label("total"),
                func.count(dedup.c.enrollment_id)
                .filter(dedup.c.midterm_score.is_not(None))
                .label("has_midterm"),
                func.count(dedup.c.enrollment_id)
                .filter(dedup.c.final_score.is_not(None))
                .label("has_final"),
                func.count(dedup.c.enrollment_id)
                .filter(dedup.c.total_score.is_not(None))
                .label("graded"),
                func.coalesce(func.sum(dedup.c.is_passed), 0).label("passed"),
                func.coalesce(func.sum(dedup.c.is_failed), 0).label("failed"),
                func.avg(dedup.c.total_score).label("avg_total_score"),
                func.avg(dedup.c.grade_value).label("avg_grade_value"),
                func.max(dedup.c.last_sync).label("last_sync"),
            ).select_from(dedup)
        )
    ).mappings().one()

    total = int(agg["total"] or 0)
    graded = int(agg["graded"] or 0)
    passed = int(agg["passed"] or 0)
    failed = int(agg["failed"] or 0)
    has_midterm = int(agg["has_midterm"] or 0)
    has_final = int(agg["has_final"] or 0)

    # Letter grade distribution
    letter_rows = {
        str(r["lg"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(dedup.c.letter_grade.label("lg"), func.count().label("cnt"))
                .select_from(dedup)
                .where(dedup.c.letter_grade.is_not(None), dedup.c.letter_grade != "")
                .group_by(dedup.c.letter_grade)
            )
        ).mappings()
    }
    ordered_letters = ("A", "B+", "B", "C+", "C", "D+", "D", "F")

    # 10-point score bands
    band_expr = case(
        (dedup.c.total_score.is_(None), "UNGRADED"),
        (dedup.c.total_score < 4.0, "<4.0"),
        (dedup.c.total_score < 5.5, "4.0-5.4"),
        (dedup.c.total_score < 7.0, "5.5-6.9"),
        (dedup.c.total_score < 8.5, "7.0-8.4"),
        else_="8.5-10.0",
    )
    band_rows = {
        str(r["band"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(band_expr.label("band"), func.count().label("cnt"))
                .select_from(dedup)
                .group_by(band_expr)
            )
        ).mappings()
    }

    # Top high-fail courses (at least 10 graded enrollments or top by failed_count)
    course_rows = list(
        (
            await db.execute(
                select(
                    dedup.c.course_code,
                    dedup.c.course_name,
                    dedup.c.credit_hours,
                    func.count(dedup.c.enrollment_id).label("total_enrollments"),
                    func.count(dedup.c.enrollment_id)
                    .filter(dedup.c.total_score.is_not(None))
                    .label("graded_count"),
                    func.coalesce(func.sum(dedup.c.is_failed), 0).label("failed_count"),
                    func.avg(dedup.c.total_score).label("avg_total_score"),
                )
                .group_by(dedup.c.course_code, dedup.c.course_name, dedup.c.credit_hours)
                .having(func.count(dedup.c.enrollment_id).filter(dedup.c.total_score.is_not(None)) > 0)
                .order_by(
                    (
                        func.coalesce(func.sum(dedup.c.is_failed), 0)
                        * 1.0
                        / func.count(dedup.c.enrollment_id).filter(dedup.c.total_score.is_not(None))
                    ).desc(),
                    func.coalesce(func.sum(dedup.c.is_failed), 0).desc(),
                )
                .limit(10)
            )
        ).mappings()
    )
    high_fail_courses = [
        HighFailCourseItem(
            course_code=str(r["course_code"]),
            course_name=str(r["course_name"]),
            credit_hours=int(r["credit_hours"] or 0),
            total_enrollments=int(r["total_enrollments"] or 0),
            graded_count=int(r["graded_count"] or 0),
            failed_count=int(r["failed_count"] or 0),
            fail_rate_pct=pct(int(r["failed_count"] or 0), int(r["graded_count"] or 0)),
            avg_total_score=round(float(r["avg_total_score"]), 2)
            if r["avg_total_score"] is not None
            else None,
        )
        for r in course_rows
    ]

    # Faculty grade completion progress
    fac_rows = list(
        (
            await db.execute(
                select(
                    dedup.c.faculty_code,
                    dedup.c.faculty_name,
                    func.count(dedup.c.enrollment_id).label("total"),
                    func.count(dedup.c.enrollment_id)
                    .filter(dedup.c.total_score.is_not(None))
                    .label("graded"),
                )
                .where(dedup.c.faculty_code.is_not(None))
                .group_by(dedup.c.faculty_code, dedup.c.faculty_name)
                .order_by(func.count(dedup.c.enrollment_id).desc())
            )
        ).mappings()
    )

    kpis = [
        StatKpiCard(
            key="total_enrollments",
            label="Tổng lượt đăng ký hợp lệ",
            value=total if total > 0 else None,
            unit="enrollment",
            unit_label="lượt",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="grade_completion_rate",
            label="Tỷ lệ hoàn tất nhập điểm tổng kết",
            value=pct(graded, total),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total > 0 else "NOT_EVALUATED",
            note=f"Giữa kỳ: {has_midterm}/{total}; Cuối kỳ: {has_final}/{total}.",
        ),
        StatKpiCard(
            key="pass_rate",
            label="Tỷ lệ qua học phần",
            value=pct(passed, graded),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if graded > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="avg_course_score_10",
            label="Điểm tổng kết trung bình (hệ 10)",
            value=round(float(agg["avg_total_score"]), 2)
            if agg["avg_total_score"] is not None
            else None,
            unit="score",
            unit_label="điểm",
            availability_status="AVAILABLE" if agg["avg_total_score"] is not None else "NOT_EVALUATED",
            note="Trung bình cộng trên các lượt đăng ký đã có total_score (không thay NULL bằng 0).",
        ),
        StatKpiCard(
            key="avg_course_grade_4",
            label="Điểm trung bình lượt học (hệ 4)",
            value=round(float(agg["avg_grade_value"]), 2)
            if agg["avg_grade_value"] is not None
            else None,
            unit="score",
            unit_label="điểm",
            availability_status="AVAILABLE" if agg["avg_grade_value"] is not None else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="failed_enrollments",
            label="Lượt không đạt (F / < 4.0)",
            value=failed if graded > 0 else None,
            unit="enrollment",
            unit_label="lượt",
            availability_status="AVAILABLE" if graded > 0 else "NOT_EVALUATED",
        ),
    ]

    charts = [
        StatChart(
            chart_id="letter_grade_distribution",
            title="Phân bố phổ điểm chữ (A → F)",
            chart_type="bar",
            counting_unit="enrollment",
            unit_label="lượt",
            data_source="app.enrollment_grade",
            availability_status="AVAILABLE" if sum(letter_rows.values()) > 0 else "NO_DATA",
            items=[
                StatChartPoint(
                    key=lg,
                    label=lg,
                    value=letter_rows.get(lg, 0),
                    extra={"share_pct": pct(letter_rows.get(lg, 0), sum(letter_rows.values()))},
                )
                for lg in ordered_letters
            ],
        ),
        StatChart(
            chart_id="score_band_histogram",
            title="Phân bố phổ điểm tổng kết hệ 10",
            chart_type="histogram",
            counting_unit="enrollment",
            unit_label="lượt",
            data_source="app.enrollment_grade",
            availability_status="AVAILABLE" if graded > 0 else "NO_DATA",
            items=[
                StatChartPoint(key=b, label=lbl, value=band_rows.get(b, 0))
                for b, lbl in (
                    ("<4.0", "< 4,0 (Không đạt)"),
                    ("4.0-5.4", "4,0 - 5,4"),
                    ("5.5-6.9", "5,5 - 6,9"),
                    ("7.0-8.4", "7,0 - 8,4"),
                    ("8.5-10.0", "8,5 - 10,0"),
                )
            ],
        ),
        StatChart(
            chart_id="faculty_grade_completion",
            title="Tiến độ hoàn tất nhập điểm theo khoa",
            chart_type="bar",
            counting_unit="percentage",
            unit_label="%",
            data_source="app.enrollment, app.enrollment_grade, app.faculty",
            availability_status="AVAILABLE" if fac_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["faculty_code"]),
                    label=str(r["faculty_name"] or r["faculty_code"]),
                    value=pct(int(r["graded"] or 0), int(r["total"] or 0)) or 0,
                    extra={
                        "total_enrollments": int(r["total"] or 0),
                        "graded_count": int(r["graded"] or 0),
                    },
                )
                for r in fac_rows
            ],
        ),
    ]

    return AcademicExamsGradesResponse(
        role_scope="ACADEMIC_MANAGER",
        domain="academic",
        data_freshness=agg.get("last_sync"),
        availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        high_fail_courses=high_fail_courses,
        unsupported=[
            UnsupportedNotice(
                feature_key="exam_appeals_and_sessions",
                label="Số kỳ thi & đơn phúc khảo điểm",
                reason="CSDL chưa có bảng quản lý ca thi, hội đồng thi và đơn phúc khảo.",
            )
        ],
    )


async def academic_curriculum_health(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AcademicStatsFilters,
) -> AcademicCurriculumHealthResponse:
    """Curriculum versions, course structure (General/Foundation/Major/Elective) & offering coverage."""
    departments = _academic_depts(access)
    dash_filters = _to_dash_filters(filters)

    prog_q, prog_tbl, _, _ = business.stats_query_for(
        "academic", "programs", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    prog_q = business.apply_business_filters(
        prog_q, "academic", "programs", departments, dash_filters, subset=False
    )
    prog_sync = business.last_sync(prog_tbl, departments, "academic")

    prog_sub = (
        prog_q.with_only_columns(
            m.Program.program_id.label("program_id"),
            m.Program.program_code.label("program_code"),
            m.Program.program_name.label("program_name"),
            m.Program.degree_level.label("degree_level"),
            m.Faculty.faculty_name.label("faculty_name"),
            (prog_sync if prog_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("scoped_programs")
    )

    cur_rows = list(
        (
            await db.execute(
                select(
                    prog_sub.c.program_id,
                    prog_sub.c.program_code,
                    prog_sub.c.program_name,
                    prog_sub.c.degree_level,
                    prog_sub.c.faculty_name,
                    func.count(func.distinct(m.Curriculum.curriculum_id)).label("total_curricula"),
                    func.count(func.distinct(m.Curriculum.curriculum_id))
                    .filter(func.upper(m.Curriculum.status) == "ACTIVE")
                    .label("active_curricula"),
                    func.max(prog_sub.c.last_sync).label("last_sync"),
                )
                .select_from(prog_sub)
                .outerjoin(m.Curriculum, m.Curriculum.program_id == prog_sub.c.program_id)
                .group_by(
                    prog_sub.c.program_id,
                    prog_sub.c.program_code,
                    prog_sub.c.program_name,
                    prog_sub.c.degree_level,
                    prog_sub.c.faculty_name,
                )
                .order_by(prog_sub.c.program_code.asc())
            )
        ).mappings()
    )

    # Active curriculum courses stats
    cc_q = (
        select(
            m.Curriculum.program_id,
            m.CurriculumCourse.course_id,
            m.CurriculumCourse.course_type,
            m.CurriculumCourse.is_required,
            m.CurriculumCourse.prerequisite_course_id,
            m.Course.credit_hours,
        )
        .select_from(prog_sub)
        .join(m.Curriculum, m.Curriculum.program_id == prog_sub.c.program_id)
        .join(m.CurriculumCourse, m.CurriculumCourse.curriculum_id == m.Curriculum.curriculum_id)
        .join(m.Course, m.Course.course_id == m.CurriculumCourse.course_id)
        .where(func.upper(m.Curriculum.status) == "ACTIVE")
    )
    cc_sub = cc_q.subquery("active_cc")

    # Offered courses in scoped classes (respecting semester_code / academic_year if given)
    class_q, _ = mgr_teaching.build_scoped_classes_query(departments, dash_filters, strict=True)
    offered_sub = (
        class_q.where(func.upper(m.CourseClass.class_status) != "CANCELLED")
        .with_only_columns(m.CourseClass.course_id.label("course_id"), maintain_column_froms=True)
        .distinct()
        .subquery("offered_courses")
    )

    prog_cc_rows = {
        int(r["program_id"]): r
        for r in (
            await db.execute(
                select(
                    cc_sub.c.program_id,
                    func.count(func.distinct(cc_sub.c.course_id)).label("planned_courses"),
                    func.coalesce(func.sum(cc_sub.c.credit_hours), 0).label("planned_credits"),
                    func.count(func.distinct(offered_sub.c.course_id)).label("offered_courses"),
                )
                .select_from(cc_sub)
                .outerjoin(offered_sub, offered_sub.c.course_id == cc_sub.c.course_id)
                .group_by(cc_sub.c.program_id)
            )
        ).mappings()
    }

    type_rows = list(
        (
            await db.execute(
                select(
                    func.coalesce(cc_sub.c.course_type, "Chưa phân loại").label("course_type"),
                    func.count(func.distinct(cc_sub.c.course_id)).label("course_count"),
                    func.count(func.distinct(cc_sub.c.course_id))
                    .filter(cc_sub.c.is_required.is_(True))
                    .label("required_count"),
                    func.count(func.distinct(cc_sub.c.course_id))
                    .filter(cc_sub.c.prerequisite_course_id.is_not(None))
                    .label("prereq_count"),
                )
                .select_from(cc_sub)
                .group_by("course_type")
                .order_by(func.count(func.distinct(cc_sub.c.course_id)).desc())
            )
        ).mappings()
    )

    programs: list[ProgramCurriculumCoverageItem] = []
    freshness = None
    programs_with_active = 0
    for r in cur_rows:
        pid = int(r["program_id"])
        act_c = int(r["active_curricula"] or 0)
        if act_c > 0:
            programs_with_active += 1
        if r.get("last_sync") and (freshness is None or r["last_sync"] > freshness):
            freshness = r["last_sync"]
        cc_info = prog_cc_rows.get(pid, {})
        programs.append(
            ProgramCurriculumCoverageItem(
                program_code=str(r["program_code"]),
                program_name=str(r["program_name"]),
                degree_level=str(r["degree_level"]),
                faculty_name=r["faculty_name"],
                active_curricula=act_c,
                total_curricula=int(r["total_curricula"] or 0),
                planned_courses_count=int(cc_info.get("planned_courses") or 0),
                planned_credits_sum=int(cc_info.get("planned_credits") or 0),
                offered_courses_count=int(cc_info.get("offered_courses") or 0),
            )
        )

    total_programs = len(programs)
    total_active_cur = sum(p.active_curricula for p in programs)
    total_cur = sum(p.total_curricula for p in programs)
    total_planned = sum(p.planned_courses_count for p in programs)
    total_offered = sum(p.offered_courses_count for p in programs)

    kpis = [
        StatKpiCard(
            key="total_programs",
            label="Tổng chương trình đào tạo",
            value=total_programs if total_programs > 0 else None,
            unit="program",
            unit_label="chương trình",
            availability_status="AVAILABLE" if total_programs > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="programs_with_active_curriculum_rate",
            label="Tỷ lệ CTĐT có khung Active",
            value=pct(programs_with_active, total_programs),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total_programs > 0 else "NOT_EVALUATED",
            note=f"{programs_with_active}/{total_programs} chương trình có ít nhất 1 khung Active.",
        ),
        StatKpiCard(
            key="active_curricula_versions",
            label="Phiên bản khung chương trình Active",
            value=total_active_cur if total_cur > 0 else None,
            unit="curriculum",
            unit_label="khung",
            availability_status="AVAILABLE" if total_cur > 0 else "NO_DATA",
            note=f"Tổng số phiên bản (kể cả Draft/Retired): {total_cur}.",
        ),
        StatKpiCard(
            key="curriculum_course_offering_coverage",
            label="Tỷ lệ học phần khung được mở lớp",
            value=pct(total_offered, total_planned),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total_planned > 0 else "NOT_EVALUATED",
        ),
    ]

    charts = [
        StatChart(
            chart_id="curriculum_courses_by_type",
            title="Cơ cấu học phần trong khung CTĐT Active theo khối kiến thức",
            chart_type="bar",
            counting_unit="course",
            unit_label="học phần",
            data_source="app.curriculum_course, app.curriculum",
            availability_status="AVAILABLE" if type_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["course_type"]),
                    label=str(r["course_type"]),
                    value=int(r["course_count"] or 0),
                    extra={
                        "required_count": int(r["required_count"] or 0),
                        "prerequisite_count": int(r["prereq_count"] or 0),
                    },
                )
                for r in type_rows
            ],
        )
    ]

    return AcademicCurriculumHealthResponse(
        role_scope="ACADEMIC_MANAGER",
        domain="academic",
        data_freshness=freshness,
        availability_status="AVAILABLE" if total_programs > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        programs=programs,
        unsupported=[
            UnsupportedNotice(
                feature_key="syllabus_and_clo_plo",
                label="Đề cương chi tiết & Đánh giá chuẩn đầu ra CLO/PLO",
                reason="CSDL chưa có bảng lưu đề cương học phần và ma trận đo lường CLO/PLO.",
            )
        ],
    )
