"""Production statistics queries for HR_MANAGER (Phòng Nhân sự - PNS)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import Date, and_, case, cast, extract, func, literal, or_, select

from app.modules.manager.analytics_schemas import ManagerDashboardFilters
from app.modules.manager.stats_schemas import (
    DepartmentLecturerQualityItem,
    DepartmentTeachingEngagementItem,
    HRDataGovernanceResponse,
    HRDatasetGovernanceItem,
    HRLecturersQualificationsResponse,
    HRStatsFilters,
    HRTeachingEngagementResponse,
)
from app.modules.users import models as m
from app.repositories import manager_analytics_repo as mgr_analytics
from app.repositories import staff_business_repo as business
from app.shared.stats_contracts import (
    StatChart,
    StatChartPoint,
    StatKpiCard,
    StatsEnvelope,
    UnsupportedNotice,
    missing_by_field_note,
    pct,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess


def _hr_depts(access: ManagerAccess) -> tuple[int, ...]:
    access.require_scope("hr")
    return tuple(dept_id for area, dept_id in access.scopes if area == "hr")


def _to_dash_filters(filters: HRStatsFilters) -> ManagerDashboardFilters:
    return ManagerDashboardFilters(
        domain="hr",
        dataset_id=filters.dataset_id,
        department_code=filters.department_code,
        position_code=filters.position_code,
        employee_status=filters.employee_status,
        qualification_type=filters.qualification_type,
    )


async def hr_workforce_overview(
    db: AsyncSession,
    access: ManagerAccess,
    filters: HRStatsFilters,
) -> StatsEnvelope:
    """Workforce headcount, attrition, gender, age/tenure distribution, and hiring trend."""
    departments = _hr_depts(access)
    dash_filters = _to_dash_filters(filters)

    emp_q, emp_tbl, _, _ = business.stats_query_for(
        "hr", "employees", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    emp_q = business.apply_business_filters(
        emp_q, "hr", "employees", departments, dash_filters, subset=False
    )
    emp_sync = business.last_sync(emp_tbl, departments, "hr")

    lec_q, _, _, _ = business.stats_query_for(
        "hr", "lecturers", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    lec_q = business.apply_business_filters(
        lec_q, "hr", "lecturers", departments, dash_filters, subset=False
    )

    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    current_year = today.year

    emp_sub = (
        emp_q.outerjoin(m.Lecturer, m.Lecturer.employee_id == m.Employee.employee_id)
        .with_only_columns(
            m.Employee.employee_id.label("employee_id"),
            func.upper(m.Employee.employee_status).label("employee_status"),
            func.coalesce(func.nullif(func.trim(m.Employee.gender), ""), "Chưa cập nhật").label(
                "gender"
            ),
            m.Employee.date_of_birth.label("date_of_birth"),
            m.Employee.hire_date.label("hire_date"),
            m.Lecturer.employee_id.is_not(None).label("is_lecturer"),
            (emp_sync if emp_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("scoped_hr_employees")
    )

    agg = (
        await db.execute(
            select(
                func.count(emp_sub.c.employee_id).label("total"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.employee_status == "ACTIVE")
                .label("active_count"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.employee_status == "RESIGNED")
                .label("resigned_count"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.employee_status == "RETIRED")
                .label("retired_count"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.is_lecturer)
                .label("lecturer_count"),
                func.max(emp_sub.c.last_sync).label("last_sync"),
            ).select_from(emp_sub)
        )
    ).mappings().one()

    total = int(agg["total"] or 0)
    active = int(agg["active_count"] or 0)
    resigned = int(agg["resigned_count"] or 0)
    retired = int(agg["retired_count"] or 0)
    lecturers = int(agg["lecturer_count"] or 0)

    # Gender distribution
    gender_rows = list(
        (
            await db.execute(
                select(emp_sub.c.gender, func.count().label("cnt"))
                .select_from(emp_sub)
                .group_by(emp_sub.c.gender)
                .order_by(func.count().desc())
            )
        ).mappings()
    )

    # Age brackets (from date_of_birth)
    age_expr = current_year - extract("year", emp_sub.c.date_of_birth)
    age_bucket = case(
        (emp_sub.c.date_of_birth.is_(None), "Chưa cập nhật"),
        (age_expr < 30, "<30"),
        (age_expr < 40, "30-39"),
        (age_expr < 50, "40-49"),
        (age_expr < 60, "50-59"),
        else_=">=60",
    )
    age_rows = {
        str(r["bucket"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(age_bucket.label("bucket"), func.count().label("cnt"))
                .select_from(emp_sub)
                .group_by(age_bucket)
            )
        ).mappings()
    }

    # Tenure brackets (years since hire_date for Active employees)
    tenure_days = cast(literal(today) - emp_sub.c.hire_date, Date)
    tenure_years = extract("year", func.age(literal(today), emp_sub.c.hire_date))
    _ = tenure_days
    tenure_bucket = case(
        (emp_sub.c.hire_date.is_(None), "Chưa cập nhật"),
        (tenure_years < 1, "<1 năm"),
        (tenure_years < 3, "1-3 năm"),
        (tenure_years < 5, "3-5 năm"),
        (tenure_years < 10, "5-10 năm"),
        else_=">10 năm",
    )
    tenure_rows = {
        str(r["bucket"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(tenure_bucket.label("bucket"), func.count().label("cnt"))
                .select_from(emp_sub)
                .where(emp_sub.c.employee_status == "ACTIVE")
                .group_by(tenure_bucket)
            )
        ).mappings()
    }

    # Hiring trend by year
    hire_year_col = cast(extract("year", emp_sub.c.hire_date), m.Integer)
    hire_rows = list(
        (
            await db.execute(
                select(hire_year_col.label("yr"), func.count().label("cnt"))
                .select_from(emp_sub)
                .where(emp_sub.c.hire_date.is_not(None))
                .group_by(hire_year_col)
                .order_by(hire_year_col.asc())
            )
        ).mappings()
    )

    kpis = [
        StatKpiCard(
            key="unique_employees",
            label="Tổng nhân sự duy nhất",
            value=total if total > 0 else None,
            unit="employee",
            unit_label="người",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
            note="Không cộng gộp giảng viên vì Lecturer là phần mở rộng 1:1 của Employee.",
        ),
        StatKpiCard(
            key="active_employees",
            label="Đang công tác (Active)",
            value=active if total > 0 else None,
            unit="employee",
            unit_label="người",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="total_lecturers",
            label="Đội ngũ giảng viên",
            value=lecturers if total > 0 else None,
            unit="lecturer",
            unit_label="giảng viên",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
            note=f"Chiếm {pct(lecturers, total) or 0}% tổng nhân sự.",
        ),
        StatKpiCard(
            key="departed_employees",
            label="Đã nghỉ việc / Nghỉ hưu",
            value=resigned + retired if total > 0 else None,
            unit="employee",
            unit_label="người",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
            note=f"Nghỉ việc: {resigned}; Nghỉ hưu: {retired}.",
        ),
        StatKpiCard(
            key="resigned_profile_share",
            label="Tỷ trọng hồ sơ có trạng thái đã nghỉ việc",
            value=pct(resigned, total),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total > 0 else "NOT_EVALUATED",
            note="Cơ cấu hồ sơ hiện tại; không phải tỷ lệ nghỉ việc trong kỳ. Thiếu lịch sử headcount và ngày nghỉ.",
        ),
    ]

    charts = [
        StatChart(
            chart_id="workforce_gender",
            title="Cơ cấu nhân sự theo giới tính",
            chart_type="donut",
            counting_unit="employee",
            unit_label="người",
            data_source="app.employee",
            availability_status="AVAILABLE" if gender_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["gender"]),
                    label=str(r["gender"]),
                    value=int(r["cnt"] or 0),
                    extra={"share_pct": pct(int(r["cnt"] or 0), total)},
                )
                for r in gender_rows
            ],
        ),
        StatChart(
            chart_id="workforce_age_brackets",
            title="Phân bố độ tuổi nhân sự",
            chart_type="bar",
            counting_unit="employee",
            unit_label="người",
            data_source="app.employee",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
            items=[
                StatChartPoint(key=b, label=b, value=age_rows.get(b, 0))
                for b in ("<30", "30-39", "40-49", "50-59", ">=60", "Chưa cập nhật")
                if age_rows.get(b, 0) > 0 or b != "Chưa cập nhật"
            ],
        ),
        StatChart(
            chart_id="active_tenure_brackets",
            title="Thâm niên công tác (nhân sự đang làm việc)",
            chart_type="bar",
            counting_unit="employee",
            unit_label="người",
            data_source="app.employee",
            availability_status="AVAILABLE" if active > 0 else "NO_DATA",
            items=[
                StatChartPoint(key=b, label=b, value=tenure_rows.get(b, 0))
                for b in ("<1 năm", "1-3 năm", "3-5 năm", "5-10 năm", ">10 năm", "Chưa cập nhật")
                if tenure_rows.get(b, 0) > 0 or b != "Chưa cập nhật"
            ],
        ),
        StatChart(
            chart_id="hiring_trend_by_year",
            title="Xu hướng tuyển dụng mới theo năm vào làm",
            chart_type="line",
            counting_unit="employee",
            unit_label="người",
            data_source="app.employee",
            availability_status="AVAILABLE" if hire_rows else "NO_DATA",
            items=[
                StatChartPoint(key=str(r["yr"]), label=str(r["yr"]), value=int(r["cnt"] or 0))
                for r in hire_rows
            ],
        ),
    ]

    return StatsEnvelope(
        role_scope="HR_MANAGER",
        domain="hr",
        data_freshness=agg.get("last_sync"),
        availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        unsupported=[
            UnsupportedNotice(
                feature_key="payroll_leave_attendance",
                label="Quỹ lương, chấm công & nghỉ phép",
                reason="CSDL chưa có phân hệ Payroll, Attendance và Leave Management.",
            )
        ],
    )


async def hr_organization_and_assignments(
    db: AsyncSession,
    access: ManagerAccess,
    filters: HRStatsFilters,
) -> StatsEnvelope:
    """Department structure, position levels, primary vs multi-hatting, and expiring assignments."""
    departments = _hr_depts(access)
    dash_filters = _to_dash_filters(filters)

    asg_q, asg_tbl, _, _ = business.stats_query_for(
        "hr", "assignments", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    asg_q = business.apply_business_filters(
        asg_q, "hr", "assignments", departments, dash_filters, subset=False
    )
    asg_sync = business.last_sync(asg_tbl, departments, "hr")
    asg_cur = asg_q.where(business.current_assignment())

    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    in_60d = today + timedelta(days=60)

    cur_sub = (
        asg_cur.with_only_columns(
            m.Assignment.assignment_id.label("assignment_id"),
            m.Assignment.employee_id.label("employee_id"),
            m.Assignment.is_primary.label("is_primary"),
            m.Assignment.end_date.label("end_date"),
            m.Department.department_code.label("department_code"),
            m.Department.department_name.label("department_name"),
            m.Department.department_type.label("department_type"),
            m.Position.position_code.label("position_code"),
            m.Position.position_name.label("position_name"),
            func.coalesce(m.Position.position_level, "Chưa phân cấp").label("position_level"),
            (asg_sync if asg_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("current_assignments_sub")
    )

    dept_rows = list(
        (
            await db.execute(
                select(
                    cur_sub.c.department_code,
                    cur_sub.c.department_name,
                    cur_sub.c.department_type,
                    func.count(func.distinct(cur_sub.c.employee_id)).label("employees"),
                    func.count(func.distinct(cur_sub.c.assignment_id)).label("assignments"),
                    func.count(func.distinct(cur_sub.c.assignment_id))
                    .filter(cur_sub.c.is_primary.is_(False))
                    .label("concurrent_assignments"),
                    func.max(cur_sub.c.last_sync).label("last_sync"),
                )
                .group_by(
                    cur_sub.c.department_code, cur_sub.c.department_name, cur_sub.c.department_type
                )
                .order_by(func.count(func.distinct(cur_sub.c.employee_id)).desc())
            )
        ).mappings()
    )

    level_rows = list(
        (
            await db.execute(
                select(
                    cur_sub.c.position_level,
                    func.count(func.distinct(cur_sub.c.employee_id)).label("employees"),
                    func.count(func.distinct(cur_sub.c.assignment_id)).label("assignments"),
                )
                .group_by(cur_sub.c.position_level)
                .order_by(func.count(func.distinct(cur_sub.c.employee_id)).desc())
            )
        ).mappings()
    )

    expiring_count = int(
        (
            await db.execute(
                select(func.count(func.distinct(cur_sub.c.assignment_id)))
                .select_from(cur_sub)
                .where(cur_sub.c.end_date.is_not(None), cur_sub.c.end_date <= in_60d)
            )
        ).scalar_one()
        or 0
    )

    # Multi-hatting employees (>=2 active current assignments)
    emp_asg_cnt = (
        select(
            cur_sub.c.employee_id,
            func.count(func.distinct(cur_sub.c.assignment_id)).label("cnt"),
        )
        .group_by(cur_sub.c.employee_id)
        .subquery("emp_asg_cnt")
    )
    multi_hat_employees = int(
        (
            await db.execute(
                select(func.count()).select_from(emp_asg_cnt).where(emp_asg_cnt.c.cnt >= 2)
            )
        ).scalar_one()
        or 0
    )

    total_asg = sum(int(r["assignments"] or 0) for r in dept_rows)
    total_emp_assigned = int(
        (
            await db.execute(
                select(func.count(func.distinct(cur_sub.c.employee_id))).select_from(cur_sub)
            )
        ).scalar_one()
        or 0
    )
    freshness = max((r["last_sync"] for r in dept_rows if r.get("last_sync")), default=None)

    kpis = [
        StatKpiCard(
            key="active_assignments",
            label="Phân công hiện hành",
            value=total_asg if total_asg > 0 else None,
            unit="assignment",
            unit_label="phân công",
            availability_status="AVAILABLE" if total_asg > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="assigned_unique_employees",
            label="Nhân sự đang có phân công",
            value=total_emp_assigned if total_emp_assigned > 0 else None,
            unit="employee",
            unit_label="người",
            availability_status="AVAILABLE" if total_emp_assigned > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="multi_assignment_employees",
            label="Nhân sự kiêm nhiệm (≥2 phân công)",
            value=multi_hat_employees if total_emp_assigned > 0 else None,
            unit="employee",
            unit_label="người",
            availability_status="AVAILABLE" if total_emp_assigned > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="expiring_assignments_60d",
            label="Phân công sắp hết hạn (≤60 ngày)",
            value=expiring_count if total_asg > 0 else None,
            unit="assignment",
            unit_label="phân công",
            availability_status="AVAILABLE" if total_asg > 0 else "NO_DATA",
        ),
    ]

    charts = [
        StatChart(
            chart_id="employees_by_department",
            title="Nhân sự và lượt phân công hiện hành theo đơn vị",
            chart_type="bar",
            counting_unit="employee",
            unit_label="người",
            data_source="app.assignment, app.department",
            availability_status="AVAILABLE" if dept_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["department_code"]),
                    label=str(r["department_name"]),
                    value=int(r["employees"] or 0),
                    extra={
                        "department_type": str(r["department_type"]),
                        "assignments": int(r["assignments"] or 0),
                        "concurrent_assignments": int(r["concurrent_assignments"] or 0),
                    },
                )
                for r in dept_rows
            ],
        ),
        StatChart(
            chart_id="employees_by_position_level",
            title="Cơ cấu nhân sự theo cấp chức vụ",
            chart_type="donut",
            counting_unit="employee",
            unit_label="người",
            data_source="app.assignment, app.position",
            availability_status="AVAILABLE" if level_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["position_level"]),
                    label=str(r["position_level"]),
                    value=int(r["employees"] or 0),
                    extra={
                        "assignments": int(r["assignments"] or 0),
                        "share_pct": pct(int(r["employees"] or 0), total_emp_assigned),
                    },
                )
                for r in level_rows
            ],
        ),
    ]

    return StatsEnvelope(
        role_scope="HR_MANAGER",
        domain="hr",
        data_freshness=freshness,
        availability_status="AVAILABLE" if total_asg > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
    )


async def hr_lecturers_and_qualifications(
    db: AsyncSession,
    access: ManagerAccess,
    filters: HRStatsFilters,
) -> HRLecturersQualificationsResponse:
    """Lecturer academic degree/title structure per department & qualification trends."""
    departments = _hr_depts(access)
    dash_filters = _to_dash_filters(filters)

    lec_q, lec_tbl, _, _ = business.stats_query_for(
        "hr", "lecturers", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    lec_q = business.apply_business_filters(
        lec_q, "hr", "lecturers", departments, dash_filters, subset=False
    )
    lec_sync = business.last_sync(lec_tbl, departments, "hr")

    deg_upper = func.upper(func.coalesce(m.Lecturer.academic_degree, ""))
    title_upper = func.upper(func.coalesce(m.Lecturer.academic_title, ""))
    is_phd = deg_upper.in_(("PH.D.", "PHD", "DOCTOR", "DOCTORATE", "TIẾN SĨ"))
    is_masters = deg_upper.in_(("M.SC.", "M.SC", "MSC", "MASTER", "THẠC SĨ"))
    is_prof_assoc = title_upper.in_(("PROF.", "ASSOC. PROF.", "PROFESSOR", "ASSOCIATE PROFESSOR", "GS", "PGS"))

    lec_dept_sub = (
        lec_q.join(
            m.Assignment,
            and_(
                m.Assignment.employee_id == m.Lecturer.employee_id,
                business.current_assignment(),
                m.Assignment.department_id.in_(departments),
            ),
        )
        .join(m.Department, m.Department.department_id == m.Assignment.department_id)
        .with_only_columns(
            m.Lecturer.employee_id.label("employee_id"),
            m.Department.department_code.label("department_code"),
            m.Department.department_name.label("department_name"),
            is_phd.label("is_phd"),
            is_masters.label("is_masters"),
            is_prof_assoc.label("is_prof_assoc"),
            (lec_sync if lec_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("lec_dept_sub")
    )

    dept_rows = list(
        (
            await db.execute(
                select(
                    lec_dept_sub.c.department_code,
                    lec_dept_sub.c.department_name,
                    func.count(func.distinct(lec_dept_sub.c.employee_id)).label("total"),
                    func.count(func.distinct(lec_dept_sub.c.employee_id))
                    .filter(lec_dept_sub.c.is_phd)
                    .label("phd_count"),
                    func.count(func.distinct(lec_dept_sub.c.employee_id))
                    .filter(lec_dept_sub.c.is_masters)
                    .label("masters_count"),
                    func.count(func.distinct(lec_dept_sub.c.employee_id))
                    .filter(lec_dept_sub.c.is_prof_assoc)
                    .label("prof_assoc_count"),
                    func.max(lec_dept_sub.c.last_sync).label("last_sync"),
                )
                .group_by(lec_dept_sub.c.department_code, lec_dept_sub.c.department_name)
                .order_by(func.count(func.distinct(lec_dept_sub.c.employee_id)).desc())
            )
        ).mappings()
    )

    by_department: list[DepartmentLecturerQualityItem] = []
    freshness = None
    for r in dept_rows:
        tot = int(r["total"] or 0)
        phd = int(r["phd_count"] or 0)
        msc = int(r["masters_count"] or 0)
        if r.get("last_sync") and (freshness is None or r["last_sync"] > freshness):
            freshness = r["last_sync"]
        by_department.append(
            DepartmentLecturerQualityItem(
                department_code=str(r["department_code"]),
                department_name=str(r["department_name"]),
                total_lecturers=tot,
                phd_count=phd,
                masters_count=msc,
                bachelor_or_other_count=max(0, tot - phd - msc),
                professor_or_assoc_count=int(r["prof_assoc_count"] or 0),
                phd_rate_pct=pct(phd, tot),
            )
        )

    # Overall lecturer degree & title counts
    lec_all_sub = (
        lec_q.with_only_columns(
            m.Lecturer.employee_id.label("employee_id"),
            func.coalesce(func.nullif(func.trim(m.Lecturer.academic_degree), ""), "Chưa cập nhật").label(
                "academic_degree"
            ),
            func.coalesce(func.nullif(func.trim(m.Lecturer.academic_title), ""), "Chưa có học hàm").label(
                "academic_title"
            ),
            is_phd.label("is_phd"),
            is_prof_assoc.label("is_prof_assoc"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("lec_all_sub")
    )
    overall_lec = (
        await db.execute(
            select(
                func.count(func.distinct(lec_all_sub.c.employee_id)).label("total"),
                func.count(func.distinct(lec_all_sub.c.employee_id))
                .filter(lec_all_sub.c.is_phd)
                .label("phd"),
                func.count(func.distinct(lec_all_sub.c.employee_id))
                .filter(lec_all_sub.c.is_prof_assoc)
                .label("prof_assoc"),
            ).select_from(lec_all_sub)
        )
    ).mappings().one()
    tot_lec = int(overall_lec["total"] or 0)
    tot_phd = int(overall_lec["phd"] or 0)
    tot_prof = int(overall_lec["prof_assoc"] or 0)

    deg_dist = list(
        (
            await db.execute(
                select(lec_all_sub.c.academic_degree, func.count().label("cnt"))
                .select_from(lec_all_sub)
                .group_by(lec_all_sub.c.academic_degree)
                .order_by(func.count().desc())
            )
        ).mappings()
    )

    # Qualification type breakdown
    qual_q, _, _, _ = business.stats_query_for(
        "hr",
        "employee-qualifications",
        departments,
        None,
        dataset_id=filters.dataset_id,
        staff_output=True,
    )
    qual_q = business.apply_business_filters(
        qual_q, "hr", "employee-qualifications", departments, dash_filters, subset=False
    )
    qual_rows = list(
        (
            await db.execute(
                qual_q.with_only_columns(
                    func.coalesce(
                        func.nullif(func.trim(m.Qualification.qualification_type), ""), "Khác"
                    ).label("qtype"),
                    func.count().label("cnt"),
                    maintain_column_froms=True,
                ).group_by("qtype")
            )
        ).mappings()
    )

    kpis = [
        StatKpiCard(
            key="total_lecturers",
            label="Tổng số giảng viên",
            value=tot_lec if tot_lec > 0 else None,
            unit="lecturer",
            unit_label="giảng viên",
            availability_status="AVAILABLE" if tot_lec > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="phd_rate",
            label="Tỷ lệ giảng viên trình độ Tiến sĩ",
            value=pct(tot_phd, tot_lec),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if tot_lec > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="prof_assoc_rate",
            label="Tỷ lệ GS / PGS",
            value=pct(tot_prof, tot_lec),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if tot_lec > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="total_qualifications",
            label="Tổng văn bằng / chứng chỉ ghi nhận",
            value=sum(int(q["cnt"] or 0) for q in qual_rows),
            unit="qualification",
            unit_label="văn bằng",
            availability_status="AVAILABLE" if qual_rows else "NO_DATA",
        ),
    ]

    charts = [
        StatChart(
            chart_id="lecturers_by_degree",
            title="Phân bố học vị đội ngũ giảng viên",
            chart_type="donut",
            counting_unit="lecturer",
            unit_label="giảng viên",
            data_source="app.lecturer",
            availability_status="AVAILABLE" if deg_dist else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["academic_degree"]),
                    label=str(r["academic_degree"]),
                    value=int(r["cnt"] or 0),
                    extra={"share_pct": pct(int(r["cnt"] or 0), tot_lec)},
                )
                for r in deg_dist
            ],
        ),
        StatChart(
            chart_id="qualifications_by_type",
            title="Cơ cấu văn bằng & chứng chỉ theo loại",
            chart_type="bar",
            counting_unit="qualification",
            unit_label="văn bằng",
            data_source="app.employee_qualification, app.qualification",
            availability_status="AVAILABLE" if qual_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["qtype"]),
                    label=str(r["qtype"]),
                    value=int(r["cnt"] or 0),
                )
                for r in qual_rows
            ],
        ),
    ]

    return HRLecturersQualificationsResponse(
        role_scope="HR_MANAGER",
        domain="hr",
        data_freshness=freshness,
        availability_status="AVAILABLE" if tot_lec > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        by_department=by_department,
    )


async def hr_teaching_engagement(
    db: AsyncSession,
    access: ManagerAccess,
    filters: HRStatsFilters,
) -> HRTeachingEngagementResponse:
    """Lecturer engagement in teaching (class_lecturer) and cohort advising (cohort_class) aggregated by unit."""
    departments = _hr_depts(access)
    dash_filters = _to_dash_filters(filters)

    lec_q, lec_tbl, _, _ = business.stats_query_for(
        "hr", "lecturers", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    lec_q = business.apply_business_filters(
        lec_q, "hr", "lecturers", departments, dash_filters, subset=False
    )
    lec_sync = business.last_sync(lec_tbl, departments, "hr")

    # Teaching classes per lecturer (optionally filtered by semester_code)
    cls_cnt_q = (
        select(
            m.ClassLecturer.lecturer_id.label("lecturer_id"),
            func.count(func.distinct(m.ClassLecturer.class_id)).label("classes_count"),
        )
        .select_from(m.ClassLecturer)
        .join(m.CourseClass, m.CourseClass.class_id == m.ClassLecturer.class_id)
        .join(m.Semester, m.Semester.semester_id == m.CourseClass.semester_id)
        .where(func.upper(m.CourseClass.class_status) != "CANCELLED")
    )
    if filters.semester_code:
        cls_cnt_q = cls_cnt_q.where(m.Semester.semester_code == filters.semester_code)
    cls_cnt_sub = cls_cnt_q.group_by(m.ClassLecturer.lecturer_id).subquery("hr_lec_teaching_cnt")

    adv_sub = (
        select(
            m.CohortClass.advisor_lecturer_id.label("lecturer_id"),
            func.count(func.distinct(m.CohortClass.cohort_class_id)).label("advised_cohorts"),
        )
        .where(
            m.CohortClass.advisor_lecturer_id.is_not(None),
            func.upper(m.CohortClass.status) == "ACTIVE",
        )
        .group_by(m.CohortClass.advisor_lecturer_id)
        .subquery("hr_lec_advisor_cnt")
    )

    joined = (
        lec_q.join(
            m.Assignment,
            and_(
                m.Assignment.employee_id == m.Lecturer.employee_id,
                business.current_assignment(),
                m.Assignment.department_id.in_(departments),
            ),
        )
        .join(m.Department, m.Department.department_id == m.Assignment.department_id)
        .outerjoin(cls_cnt_sub, cls_cnt_sub.c.lecturer_id == m.Lecturer.employee_id)
        .outerjoin(adv_sub, adv_sub.c.lecturer_id == m.Lecturer.employee_id)
        .with_only_columns(
            m.Lecturer.employee_id.label("employee_id"),
            m.Department.department_code.label("department_code"),
            m.Department.department_name.label("department_name"),
            func.coalesce(cls_cnt_sub.c.classes_count, literal(0)).label("classes_count"),
            func.coalesce(adv_sub.c.advised_cohorts, literal(0)).label("advised_cohorts"),
            (lec_sync if lec_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("hr_lec_eng")
    )

    rows = list(
        (
            await db.execute(
                select(
                    joined.c.department_code,
                    joined.c.department_name,
                    func.count(func.distinct(joined.c.employee_id)).label("total_lecturers"),
                    func.count(func.distinct(joined.c.employee_id))
                    .filter(joined.c.classes_count > 0)
                    .label("teaching_lecturers"),
                    func.count(func.distinct(joined.c.employee_id))
                    .filter(joined.c.advised_cohorts > 0)
                    .label("advisor_lecturers"),
                    func.coalesce(func.sum(joined.c.classes_count), 0).label("total_classes"),
                    func.max(joined.c.last_sync).label("last_sync"),
                )
                .group_by(joined.c.department_code, joined.c.department_name)
                .order_by(func.count(func.distinct(joined.c.employee_id)).desc())
            )
        ).mappings()
    )

    by_department: list[DepartmentTeachingEngagementItem] = []
    freshness = None
    for r in rows:
        tot = int(r["total_lecturers"] or 0)
        teach = int(r["teaching_lecturers"] or 0)
        tot_cls = int(r["total_classes"] or 0)
        if r.get("last_sync") and (freshness is None or r["last_sync"] > freshness):
            freshness = r["last_sync"]
        by_department.append(
            DepartmentTeachingEngagementItem(
                department_code=str(r["department_code"]),
                department_name=str(r["department_name"]),
                total_lecturers=tot,
                teaching_lecturers=teach,
                advisor_lecturers=int(r["advisor_lecturers"] or 0),
                total_classes_assigned=tot_cls,
                avg_classes_per_teaching_lecturer=round(tot_cls / teach, 2) if teach > 0 else None,
            )
        )

    tot_lec = sum(d.total_lecturers for d in by_department)
    tot_teach = sum(d.teaching_lecturers for d in by_department)
    tot_adv = sum(d.advisor_lecturers for d in by_department)

    kpis = [
        StatKpiCard(
            key="lecturers_in_units",
            label="Tổng giảng viên thuộc đơn vị",
            value=tot_lec if tot_lec > 0 else None,
            unit="lecturer",
            unit_label="giảng viên",
            availability_status="AVAILABLE" if tot_lec > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="teaching_engagement_rate",
            label="Tỷ lệ giảng viên tham gia đứng lớp",
            value=pct(tot_teach, tot_lec),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if tot_lec > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="advisor_lecturers",
            label="Giảng viên làm cố vấn học tập",
            value=tot_adv if tot_lec > 0 else None,
            unit="lecturer",
            unit_label="giảng viên",
            availability_status="AVAILABLE" if tot_lec > 0 else "NO_DATA",
        ),
    ]

    charts = [
        StatChart(
            chart_id="lecturer_engagement_by_department",
            title="Giảng viên đứng lớp vs chưa phân công giảng dạy theo đơn vị",
            chart_type="stacked_bar",
            counting_unit="lecturer",
            unit_label="giảng viên",
            data_source="app.lecturer, app.class_lecturer, app.cohort_class",
            availability_status="AVAILABLE" if by_department else "NO_DATA",
            items=[
                StatChartPoint(
                    key=d.department_code,
                    label=d.department_name,
                    value=d.teaching_lecturers,
                    extra={
                        "total_lecturers": d.total_lecturers,
                        "unassigned_lecturers": max(0, d.total_lecturers - d.teaching_lecturers),
                        "advisor_lecturers": d.advisor_lecturers,
                        "total_classes_assigned": d.total_classes_assigned,
                    },
                )
                for d in by_department
            ],
        )
    ]

    return HRTeachingEngagementResponse(
        role_scope="HR_MANAGER",
        domain="hr",
        data_freshness=freshness,
        availability_status="AVAILABLE" if tot_lec > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        by_department=by_department,
        note="Tổng hợp mức độ tham gia giảng dạy và cố vấn học tập ở cấp đơn vị (không truy cập hồ sơ sinh viên hay điểm học phần).",
    )


async def hr_data_governance(
    db: AsyncSession,
    access: ManagerAccess,
    filters: HRStatsFilters,
) -> HRDataGovernanceResponse:
    """HR profile completeness & per-dataset quality supervision."""
    departments = _hr_depts(access)
    dash_filters = _to_dash_filters(filters)

    emp_q, emp_tbl, _, _ = business.stats_query_for(
        "hr", "employees", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    emp_q = business.apply_business_filters(
        emp_q, "hr", "employees", departments, dash_filters, subset=False
    )
    emp_sync = business.last_sync(emp_tbl, departments, "hr")

    missing_email = or_(m.Employee.email.is_(None), func.trim(m.Employee.email) == "")
    missing_phone = or_(m.Employee.phone.is_(None), func.trim(m.Employee.phone) == "")
    missing_dob = m.Employee.date_of_birth.is_(None)
    missing_hire = m.Employee.hire_date.is_(None)

    emp_sub = (
        emp_q.with_only_columns(
            m.Employee.employee_id.label("employee_id"),
            missing_email.label("missing_email"),
            missing_phone.label("missing_phone"),
            missing_dob.label("missing_dob"),
            missing_hire.label("missing_hire"),
            or_(missing_email, missing_phone, missing_dob, missing_hire).label("is_incomplete"),
            (emp_sync if emp_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("hr_emp_completeness")
    )
    comp = (
        await db.execute(
            select(
                func.count(emp_sub.c.employee_id).label("total"),
                func.count(emp_sub.c.employee_id)
                .filter(~emp_sub.c.is_incomplete)
                .label("complete"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.missing_email)
                .label("missing_email"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.missing_phone)
                .label("missing_phone"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.missing_dob)
                .label("missing_dob"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.missing_hire)
                .label("missing_hire"),
                func.max(emp_sub.c.last_sync).label("last_sync"),
            ).select_from(emp_sub)
        )
    ).mappings().one()

    total_emp = int(comp["total"] or 0)
    complete_emp = int(comp["complete"] or 0)

    supervision = await mgr_analytics.dataset_quality_supervision(
        db, access, domain="hr", dataset_id=filters.dataset_id
    )
    datasets = [
        HRDatasetGovernanceItem(
            dataset_id=d.dataset_id,
            dataset_code=d.dataset_code,
            dataset_name=d.dataset_name,
            evaluated_records=d.evaluated_records,
            valid_records=d.valid_records,
            quarantined_records=d.quarantined_records,
            open_issues=d.open_issues,
            verified_issues=d.verified_issues,
            publication_status=d.publication_status,
            gold_updated=d.gold_updated,
        )
        for d in supervision.items
    ]
    open_issues = sum(d.open_issues for d in datasets)
    verified_issues = sum(d.verified_issues for d in datasets)

    kpis = [
        StatKpiCard(
            key="hr_profile_completeness_rate",
            label="Tỷ lệ hồ sơ nhân sự đầy đủ thông tin",
            value=pct(complete_emp, total_emp),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total_emp > 0 else "NOT_EVALUATED",
            numerator=complete_emp,
            denominator=total_emp,
            # Says which field drives a low rate (e.g. one field absent from the source file).
            note=(
                missing_by_field_note(comp["missing_email"], comp["missing_phone"], comp["missing_dob"])
                + f" Ngày vào làm: {int(comp['missing_hire'] or 0)}."
            ) if total_emp > 0 else None,
        ),
        StatKpiCard(
            key="hr_open_issues",
            label="Phiếu lỗi dữ liệu nhân sự đang mở",
            value=open_issues,
            unit="issue",
            unit_label="phiếu",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="hr_verified_issues",
            label="Phiếu lỗi dữ liệu nhân sự đã xác minh",
            value=verified_issues,
            unit="issue",
            unit_label="phiếu",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="hr_missing_profile_fields",
            title="Số lượng hồ sơ nhân sự thiếu trường thông tin",
            chart_type="bar",
            counting_unit="employee",
            unit_label="người",
            data_source="app.employee",
            availability_status="AVAILABLE" if total_emp > 0 else "NO_DATA",
            items=[
                StatChartPoint(key="email", label="Thiếu Email", value=int(comp["missing_email"] or 0)),
                StatChartPoint(key="phone", label="Thiếu SĐT", value=int(comp["missing_phone"] or 0)),
                StatChartPoint(
                    key="date_of_birth", label="Thiếu Ngày sinh", value=int(comp["missing_dob"] or 0)
                ),
                StatChartPoint(
                    key="hire_date", label="Thiếu Ngày vào làm", value=int(comp["missing_hire"] or 0)
                ),
            ],
        )
    ]

    return HRDataGovernanceResponse(
        role_scope="HR_MANAGER",
        domain="hr",
        data_freshness=comp.get("last_sync"),
        availability_status="AVAILABLE" if total_emp > 0 or datasets else "NO_DATA",
        kpis=kpis,
        charts=charts,
        datasets=datasets,
    )
