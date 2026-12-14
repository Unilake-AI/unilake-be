"""Grouped counts of traceable department business records."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import String, cast, exists, func, or_, select

from app.modules.datasources.models import Dataset
from app.modules.manager.schemas import HRHeadcounts
from app.modules.users import models as m
from app.repositories.staff_business_repo import attributed, manager_records, missing, query_for

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess
    from app.modules.manager.schemas import BusinessStatisticsFilters


# Business labels come from the related catalog records, not from internal IDs.
REPORTS = {
    "hr": {
        "workforce": ("employees", m.Employee.employee_status, None, None),
        "positions": ("assignments", m.Position.position_name, None, None),
        "qualifications": (
            "employee-qualifications",
            m.Qualification.qualification_name,
            None,
            None,
        ),
        "assignments": ("assignments", m.Assignment.assignment_status, None, None),
    },
    "academic": {
        "students": ("students", m.Student.student_status, None, None),
        "grades": ("grades", m.EnrollmentGrade.letter_grade, None, None),
        "enrollments": ("enrollments", m.Enrollment.enrollment_status, None, None),
        "teaching": ("teaching", m.ClassLecturer.teaching_role, None, None),
    },
    "admissions": {
        "years": (
            None,
            m.AdmissionYear.year_label,
            m.AdmissionYear,
            m.Admission.admission_year_id == m.AdmissionYear.admission_year_id,
        ),
        "programs": (
            None,
            m.Program.program_name,
            m.Program,
            m.Admission.program_id == m.Program.program_id,
        ),
        "majors": (None, m.Major.major_name, m.Major, m.Program.major_id == m.Major.major_id),
        "methods": (
            None,
            m.AdmissionMethod.method_name,
            m.AdmissionMethod,
            m.Admission.admission_method_id == m.AdmissionMethod.admission_method_id,
        ),
        "results": (None, m.Admission.admission_status, None, None),
        "enrollment": (None, m.Admission.enrollment_status, None, None),
    },
}


async def hr_headcounts(
    db: AsyncSession, access: ManagerAccess, dataset_id: int | None
) -> HRHeadcounts | None:
    access.require_scope("hr")
    departments = tuple(department for area, department in access.scopes if area == "hr")
    if dataset_id is not None:
        owner = await db.scalar(
            select(Dataset.owner_department_id).where(
                Dataset.dataset_id == dataset_id,
                Dataset.domain == "hr",
                Dataset.status == "ACTIVE",
                Dataset.owner_department_id.in_(departments),
            )
        )
        if owner is None:
            return None
        departments = (owner,)

    employee = m.Employee.__table__
    lecturer = m.Lecturer.__table__
    assignment = m.Assignment.__table__
    employees = attributed(employee, "hr", departments, dataset_id)
    if dataset_id is None:
        employees = or_(employees, manager_records(employee, "hr", departments, None))

    lecturers = or_(
        attributed(lecturer, "hr", departments, dataset_id),
        exists(select(1).where(employee.c.employee_id == lecturer.c.employee_id, employees)),
    )
    assignments = assignment.c.department_id.in_(departments)
    if dataset_id is not None:
        assignments = assignments & attributed(assignment, "hr", departments, dataset_id)
    totals = (
        (
            await db.execute(
                select(
                    select(func.count())
                    .select_from(employee)
                    .where(employees)
                    .scalar_subquery()
                    .label("employees"),
                    select(func.count())
                    .select_from(assignment)
                    .where(assignments)
                    .scalar_subquery()
                    .label("assignments"),
                    select(func.count())
                    .select_from(lecturer)
                    .where(lecturers)
                    .scalar_subquery()
                    .label("lecturers"),
                )
            )
        )
        .mappings()
        .one()
    )
    return HRHeadcounts(departments=len(set(departments)), **totals)


async def read(
    db: AsyncSession,
    access: ManagerAccess,
    domain: str,
    report: str,
    filters: BusinessStatisticsFilters,
) -> dict:
    access.require_scope(domain)
    spec = REPORTS[domain].get(report)
    if spec is None:
        raise missing()
    view, dimension, lookup, condition = spec
    departments = tuple(department for area, department in access.scopes if area == domain)
    if view:
        query, table, _, _ = query_for(domain, view, departments, None)
    else:
        table = m.Admission.__table__
        query = select(table.c.admission_id)
        if report == "majors":
            query = query.join(m.Program, m.Admission.program_id == m.Program.program_id)
        if lookup is not None:
            query = query.join(lookup, condition)
        if report == "enrollment":
            query = query.where(m.Admission.admission_status == "ACCEPTED")

    owned = manager_records(
        table,
        domain,
        departments,
        filters.dataset_id,
        updated_from=filters.updated_from,
        updated_through=filters.updated_through,
    )
    business_code = {
        ("hr", "positions"): m.Position.position_code,
        ("admissions", "programs"): m.Program.program_code,
        ("admissions", "majors"): m.Major.major_code,
        ("admissions", "methods"): m.AdmissionMethod.method_code,
    }.get((domain, report))
    group = cast(dimension, String)
    name = group if business_code is None else func.concat(group, " · ", business_code)
    query = query.with_only_columns(
        name.label("name"), func.count().label("count"), maintain_column_froms=True
    ).where(owned)
    if filters.search:
        query = query.where(name.icontains(filters.search, autoescape=True))
    query = query.group_by(name)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.execute(
        query.order_by(name.asc().nulls_last()).offset(filters.offset).limit(filters.limit)
    )
    return {"items": [dict(row) for row in rows.mappings()], "total": total}
