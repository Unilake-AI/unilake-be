"""Operational statistics queries for HR_STAFF (Nhân viên Nhân sự - PNS)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import and_, exists, func, literal, or_, select

from app.modules.manager.analytics_schemas import ManagerDashboardFilters
from app.modules.staff.stats_schemas import (
    ExpiringAssignmentItem,
    StaffHRAssignmentMonitoringResponse,
    StaffHRStatsFilters,
)
from app.modules.users import models as m
from app.repositories import staff_business_repo as business
from app.shared.stats_contracts import (
    ASSIGNMENTS_NOT_IMPORTED,
    QUALIFICATIONS_NOT_IMPORTED,
    StatChart,
    StatChartPoint,
    StatKpiCard,
    StatsEnvelope,
    missing_by_field_note,
    pct,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


def _to_dash_filters(filters: StaffHRStatsFilters) -> ManagerDashboardFilters:
    return ManagerDashboardFilters(
        domain="hr",
        dataset_id=filters.dataset_id,
        department_code=filters.department_code,
        position_code=filters.position_code,
        employee_status=filters.employee_status,
    )


async def hr_staff_overview(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    filters: StaffHRStatsFilters,
) -> StatsEnvelope:
    """Operational overview for HR Staff: active headcount, missing assignments & profile gaps."""
    dash_filters = _to_dash_filters(filters)
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    in_window = today + timedelta(days=filters.expiring_within_days)

    emp_q, emp_tbl, _, _ = business.stats_query_for(
        "hr", "employees", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    emp_q = business.apply_business_filters(
        emp_q, "hr", "employees", departments, dash_filters, subset=False
    )
    emp_sync = business.last_sync(emp_tbl, departments, "hr")

    # Statistics scope is dataset ownership: HR manages every employee, so a current
    # assignment in any unit counts, not only one in the staff member's own department.
    has_current_asg = exists(
        select(1).where(
            m.Assignment.employee_id == m.Employee.employee_id,
            business.current_assignment(),
        )
    )
    has_any_asg = exists(select(1).where(m.Assignment.employee_id == m.Employee.employee_id))
    missing_email = or_(m.Employee.email.is_(None), func.trim(m.Employee.email) == "")
    missing_phone = or_(m.Employee.phone.is_(None), func.trim(m.Employee.phone) == "")
    missing_dob = m.Employee.date_of_birth.is_(None)
    missing_contact = or_(missing_email, missing_phone, missing_dob)

    emp_sub = (
        emp_q.with_only_columns(
            m.Employee.employee_id.label("employee_id"),
            func.upper(m.Employee.employee_status).label("employee_status"),
            has_current_asg.label("has_current_asg"),
            has_any_asg.label("has_any_asg"),
            missing_contact.label("missing_contact"),
            missing_email.label("missing_email"),
            missing_phone.label("missing_phone"),
            missing_dob.label("missing_dob"),
            (emp_sync if emp_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_hr_emp")
    )

    agg = (
        await db.execute(
            select(
                func.count(emp_sub.c.employee_id).label("total"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.employee_status == "ACTIVE")
                .label("active_count"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.employee_status == "ACTIVE", ~emp_sub.c.has_current_asg)
                .label("active_no_asg"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.missing_contact)
                .label("incomplete_profiles"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.has_any_asg).label("with_any_asg"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.missing_email).label("missing_email"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.missing_phone).label("missing_phone"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.missing_dob).label("missing_dob"),
                func.max(emp_sub.c.last_sync).label("last_sync"),
            ).select_from(emp_sub)
        )
    ).mappings().one()

    asg_q, _, _, _ = business.stats_query_for(
        "hr", "assignments", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    asg_q = business.apply_business_filters(
        asg_q, "hr", "assignments", departments, dash_filters, subset=False
    )
    expiring_cnt = int(
        (
            await db.execute(
                select(func.count()).select_from(
                    asg_q.where(
                        business.current_assignment(),
                        m.Assignment.end_date.is_not(None),
                        m.Assignment.end_date <= in_window,
                    ).with_only_columns(m.Assignment.assignment_id, maintain_column_froms=True).distinct().subquery()
                )
            )
        ).scalar_one()
        or 0
    )

    status_rows = list(
        (
            await db.execute(
                select(emp_sub.c.employee_status, func.count().label("cnt"))
                .select_from(emp_sub)
                .group_by(emp_sub.c.employee_status)
                .order_by(func.count().desc())
            )
        ).mappings()
    )

    total = int(agg["total"] or 0)
    active_no_asg = int(agg["active_no_asg"] or 0)
    incomplete = int(agg["incomplete_profiles"] or 0)
    # No assignment at all in scope: "not assigned" cannot be told apart from
    # "assignment data not imported", so the KPI is not evaluated.
    assignments_known = int(agg["with_any_asg"] or 0) > 0
    assignment_note = None if assignments_known else ASSIGNMENTS_NOT_IMPORTED
    incomplete_note = missing_by_field_note(agg["missing_email"], agg["missing_phone"], agg["missing_dob"])

    kpis = [
        StatKpiCard(
            key="total_employees",
            label="Tổng nhân sự quản lý",
            value=total if total > 0 else None,
            unit="employee",
            unit_label="người",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="active_employees",
            label="Nhân sự đang công tác",
            value=int(agg["active_count"] or 0) if total > 0 else None,
            unit="employee",
            unit_label="người",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="active_without_assignment",
            label="Nhân sự Active chưa có phân công hiện hành",
            value=active_no_asg if assignments_known else None,
            unit="employee",
            unit_label="người",
            availability_status="AVAILABLE" if assignments_known else "NOT_EVALUATED",
            note=assignment_note,
        ),
        StatKpiCard(
            key="expiring_assignments",
            label=f"Phân công sắp hết hạn (≤{filters.expiring_within_days} ngày)",
            value=expiring_cnt,
            unit="assignment",
            unit_label="phân công",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="incomplete_hr_profiles",
            label="Hồ sơ thiếu Email / SĐT / Ngày sinh",
            value=incomplete,
            unit="employee",
            unit_label="người",
            availability_status="AVAILABLE",
            note=incomplete_note,
        ),
    ]
    backlog = [
        StatChartPoint(key="active_no_asg", label="Active chưa có phân công", value=active_no_asg),
        StatChartPoint(
            key="expiring_asg",
            label=f"Sắp hết hạn ≤{filters.expiring_within_days}d",
            value=expiring_cnt,
        ),
        StatChartPoint(key="incomplete_profiles", label="Thiếu thông tin cá nhân", value=incomplete),
    ]
    if not assignments_known:
        backlog = backlog[2:]

    charts = [
        StatChart(
            chart_id="employees_by_status",
            title="Phân bố nhân sự theo trạng thái công tác",
            chart_type="donut",
            counting_unit="employee",
            unit_label="người",
            data_source="app.employee",
            availability_status="AVAILABLE" if status_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["employee_status"]),
                    label=str(r["employee_status"]),
                    value=int(r["cnt"] or 0),
                )
                for r in status_rows
            ],
        ),
        StatChart(
            chart_id="hr_staff_action_backlog",
            title="Đầu việc cần rà soát hồ sơ & phân công (PNS)",
            chart_type="bar",
            counting_unit="record",
            unit_label="hồ sơ / phân công",
            data_source="app.employee, app.assignment",
            availability_status="AVAILABLE",
            items=backlog,
            note=assignment_note,
        ),
    ]

    return StatsEnvelope(
        role_scope="HR_STAFF",
        domain="hr",
        data_freshness=agg.get("last_sync"),
        availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
    )


async def hr_staff_profile_completeness(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    filters: StaffHRStatsFilters,
) -> StatsEnvelope:
    """Field-by-field completeness for employees, lecturers, and missing qualifications."""
    dash_filters = _to_dash_filters(filters)

    emp_q, emp_tbl, _, _ = business.stats_query_for(
        "hr", "employees", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    emp_q = business.apply_business_filters(
        emp_q, "hr", "employees", departments, dash_filters, subset=False
    )
    emp_sync = business.last_sync(emp_tbl, departments, "hr")

    has_qual = exists(
        select(1).where(m.EmployeeQualification.employee_id == m.Employee.employee_id)
    )

    def _blank(col):
        return or_(col.is_(None), func.trim(col) == "")

    emp_sub = (
        emp_q.outerjoin(m.Lecturer, m.Lecturer.employee_id == m.Employee.employee_id)
        .with_only_columns(
            m.Employee.employee_id.label("employee_id"),
            _blank(m.Employee.email).label("missing_email"),
            _blank(m.Employee.phone).label("missing_phone"),
            m.Employee.date_of_birth.is_(None).label("missing_dob"),
            _blank(m.Employee.gender).label("missing_gender"),
            m.Employee.hire_date.is_(None).label("missing_hire"),
            (~has_qual).label("missing_qualification"),
            m.Lecturer.employee_id.is_not(None).label("is_lecturer"),
            _blank(m.Lecturer.academic_degree).label("missing_degree"),
            _blank(m.Lecturer.research_field).label("missing_research"),
            (emp_sync if emp_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_hr_comp")
    )

    comp = (
        await db.execute(
            select(
                func.count(emp_sub.c.employee_id).label("total"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.missing_email).label("missing_email"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.missing_phone).label("missing_phone"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.missing_dob).label("missing_dob"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.missing_gender).label("missing_gender"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.missing_hire).label("missing_hire"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.missing_qualification)
                .label("missing_qual"),
                func.count(emp_sub.c.employee_id).filter(emp_sub.c.is_lecturer).label("total_lecturers"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.is_lecturer, emp_sub.c.missing_degree)
                .label("lec_missing_degree"),
                func.count(emp_sub.c.employee_id)
                .filter(emp_sub.c.is_lecturer, emp_sub.c.missing_research)
                .label("lec_missing_research"),
                func.max(emp_sub.c.last_sync).label("last_sync"),
            ).select_from(emp_sub)
        )
    ).mappings().one()

    total = int(comp["total"] or 0)
    tot_lec = int(comp["total_lecturers"] or 0)
    missing_qual = int(comp["missing_qual"] or 0)
    # Nobody in scope has any qualification record: the data was not imported, which
    # must not read as "everyone lacks a degree".
    qualifications_known = missing_qual < total
    qualification_note = None if qualifications_known else QUALIFICATIONS_NOT_IMPORTED

    kpis = [
        StatKpiCard(
            key="employees_without_qualification",
            label="Nhân sự chưa có văn bằng/chứng chỉ",
            value=missing_qual if qualifications_known else None,
            unit="employee",
            unit_label="người",
            availability_status=(
                "AVAILABLE" if qualifications_known else "NOT_EVALUATED" if total > 0 else "NO_DATA"
            ),
            note=qualification_note,
        ),
        StatKpiCard(
            key="lecturers_missing_degree",
            label="Giảng viên chưa cập nhật học vị",
            value=int(comp["lec_missing_degree"] or 0),
            unit="lecturer",
            unit_label="giảng viên",
            availability_status="AVAILABLE" if tot_lec > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="lecturers_missing_research_field",
            label="Giảng viên chưa cập nhật lĩnh vực NC",
            value=int(comp["lec_missing_research"] or 0),
            unit="lecturer",
            unit_label="giảng viên",
            availability_status="AVAILABLE" if tot_lec > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="email_coverage_rate",
            label="Tỷ lệ có Email công vụ",
            value=pct(total - int(comp["missing_email"] or 0), total),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total > 0 else "NOT_EVALUATED",
        ),
    ]

    charts = [
        StatChart(
            chart_id="hr_missing_fields_breakdown",
            title="Số nhân sự thiếu từng trường thông tin hồ sơ",
            chart_type="bar",
            counting_unit="employee",
            unit_label="người",
            data_source="app.employee, app.employee_qualification, app.lecturer",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
            items=[
                StatChartPoint(key="email", label="Thiếu Email", value=int(comp["missing_email"] or 0)),
                StatChartPoint(key="phone", label="Thiếu SĐT", value=int(comp["missing_phone"] or 0)),
                StatChartPoint(key="date_of_birth", label="Thiếu Ngày sinh", value=int(comp["missing_dob"] or 0)),
                StatChartPoint(key="gender", label="Thiếu Giới tính", value=int(comp["missing_gender"] or 0)),
                StatChartPoint(key="hire_date", label="Thiếu Ngày vào làm", value=int(comp["missing_hire"] or 0)),
                *(
                    (StatChartPoint(key="qualification", label="Chưa có bằng cấp", value=missing_qual),)
                    if qualifications_known
                    else ()
                ),
            ],
            note=qualification_note,
        )
    ]

    return StatsEnvelope(
        role_scope="HR_STAFF",
        domain="hr",
        data_freshness=comp.get("last_sync"),
        availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
    )


async def hr_staff_assignment_monitoring(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    filters: StaffHRStatsFilters,
) -> StaffHRAssignmentMonitoringResponse:
    """Detect expiring assignments, overdue ACTIVE assignments, and departed employees still ACTIVE-assigned."""
    dash_filters = _to_dash_filters(filters)
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    in_window = today + timedelta(days=filters.expiring_within_days)

    asg_q, asg_tbl, _, _ = business.stats_query_for(
        "hr", "assignments", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    asg_q = business.apply_business_filters(
        asg_q, "hr", "assignments", departments, dash_filters, subset=False
    )
    asg_sync = business.last_sync(asg_tbl, departments, "hr")

    asg_sub = (
        asg_q.with_only_columns(
            m.Assignment.assignment_id.label("assignment_id"),
            m.Employee.employee_code.label("employee_code"),
            m.Employee.full_name.label("full_name"),
            func.upper(m.Employee.employee_status).label("employee_status"),
            m.Department.department_name.label("department_name"),
            m.Position.position_name.label("position_name"),
            m.Assignment.start_date.label("start_date"),
            m.Assignment.end_date.label("end_date"),
            m.Assignment.is_primary.label("is_primary"),
            func.upper(m.Assignment.assignment_status).label("assignment_status"),
            (asg_sync if asg_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_hr_asg_mon")
    )

    is_asg_active = asg_sub.c.assignment_status == "ACTIVE"
    overdue_cond = and_(
        is_asg_active, asg_sub.c.end_date.is_not(None), asg_sub.c.end_date < today
    )
    expiring_cond = and_(
        is_asg_active,
        asg_sub.c.end_date.is_not(None),
        asg_sub.c.end_date >= today,
        asg_sub.c.end_date <= in_window,
    )
    departed_still_active = and_(
        is_asg_active, asg_sub.c.employee_status.in_(("RESIGNED", "RETIRED"))
    )

    counts = (
        await db.execute(
            select(
                func.count(asg_sub.c.assignment_id).label("total"),
                func.count(asg_sub.c.assignment_id).filter(expiring_cond).label("expiring"),
                func.count(asg_sub.c.assignment_id).filter(overdue_cond).label("overdue"),
                func.count(asg_sub.c.assignment_id)
                .filter(departed_still_active)
                .label("departed_active"),
                func.max(asg_sub.c.last_sync).label("last_sync"),
            ).select_from(asg_sub)
        )
    ).mappings().one()

    action_rows = list(
        (
            await db.execute(
                select(asg_sub)
                .where(or_(overdue_cond, expiring_cond, departed_still_active))
                .order_by(asg_sub.c.end_date.asc().nulls_last(), asg_sub.c.assignment_id.asc())
                .limit(25)
            )
        ).mappings()
    )

    action_items: list[ExpiringAssignmentItem] = []
    for r in action_rows:
        end_d = r["end_date"]
        days_rem = (end_d - today).days if end_d is not None else None
        if r["employee_status"] in ("RESIGNED", "RETIRED"):
            issue_type = "DEPARTED_WITH_ACTIVE_ASSIGNMENT"
        elif days_rem is not None and days_rem < 0:
            issue_type = "OVERDUE_ACTIVE_ASSIGNMENT"
        else:
            issue_type = "EXPIRING_SOON"
        action_items.append(
            ExpiringAssignmentItem(
                assignment_id=int(r["assignment_id"]),
                employee_code=str(r["employee_code"]),
                full_name=str(r["full_name"]),
                department_name=str(r["department_name"]),
                position_name=str(r["position_name"]),
                start_date=r["start_date"],
                end_date=end_d,
                days_remaining=days_rem,
                issue_type=issue_type,
            )
        )

    total = int(counts["total"] or 0)
    expiring_cnt = int(counts["expiring"] or 0)
    overdue_cnt = int(counts["overdue"] or 0)
    departed_cnt = int(counts["departed_active"] or 0)

    kpis = [
        StatKpiCard(
            key="total_assignments",
            label="Tổng phân công công tác",
            value=total if total > 0 else None,
            unit="assignment",
            unit_label="phân công",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="expiring_soon_assignments",
            label=f"Sắp hết hạn (≤{filters.expiring_within_days} ngày)",
            value=expiring_cnt,
            unit="assignment",
            unit_label="phân công",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="overdue_active_assignments",
            label="Quá hạn end_date nhưng vẫn ACTIVE",
            value=overdue_cnt,
            unit="assignment",
            unit_label="phân công",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="departed_active_assignments",
            label="Nhân sự đã nghỉ nhưng còn phân công ACTIVE",
            value=departed_cnt,
            unit="assignment",
            unit_label="phân công",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="assignment_anomalies",
            title="Phân loại bất thường phân công cần xử lý",
            chart_type="bar",
            counting_unit="assignment",
            unit_label="phân công",
            data_source="app.assignment, app.employee",
            availability_status="AVAILABLE",
            items=[
                StatChartPoint(
                    key="EXPIRING_SOON",
                    label=f"Sắp hết hạn ≤{filters.expiring_within_days}d",
                    value=expiring_cnt,
                ),
                StatChartPoint(
                    key="OVERDUE_ACTIVE",
                    label="Quá hạn nhưng vẫn ACTIVE",
                    value=overdue_cnt,
                ),
                StatChartPoint(
                    key="DEPARTED_ACTIVE",
                    label="Đã nghỉ việc còn phân công ACTIVE",
                    value=departed_cnt,
                ),
            ],
        )
    ]

    return StaffHRAssignmentMonitoringResponse(
        role_scope="HR_STAFF",
        domain="hr",
        data_freshness=counts.get("last_sync"),
        availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        action_items=action_items,
    )
