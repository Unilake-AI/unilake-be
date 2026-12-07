"""Read-only, allow-listed projections for Staff business records."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import Date, String, cast, column, exists, func, or_, select, table

from app.core.exceptions import AppException
from app.core.roles import DATA_WRITE_ROLES, MANAGER_SCOPES, UPLOAD_STAFF_DOMAINS
from app.modules.datasources.models import Dataset
from app.modules.manager.access import manager_access
from app.modules.users import models as m
from app.repositories.business_identity import IDENTITIES, MODELS
from app.repositories.department_access_repo import active_department_choices

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class View:
    model: Any
    key: str
    columns: tuple[str, ...]
    search: tuple[str, ...]
    status: str | None = None
    relations: dict[str, tuple[str, str]] = field(default_factory=dict)


VIEWS = {
    "hr": {
        "employees": View(
            m.Employee,
            "employee_id",
            ("employee_code", "full_name", "hire_date", "employee_status"),
            ("employee_code", "full_name"),
            "employee_status",
            {
                "assignments": ("employee_id", "employee_id"),
                "employee-qualifications": ("employee_id", "employee_id"),
            },
        ),
        "positions": View(
            m.Position,
            "position_id",
            ("position_code", "position_name", "position_level"),
            ("position_code", "position_name"),
            "position_level",
            {"assignments": ("position_id", "position_id")},
        ),
        "assignments": View(
            m.Assignment,
            "assignment_id",
            (
                "employee_id",
                "position_id",
                "department_id",
                "start_date",
                "end_date",
                "assignment_status",
            ),
            (),
            "assignment_status",
        ),
        "qualifications": View(
            m.Qualification,
            "qualification_id",
            ("qualification_name", "qualification_type"),
            ("qualification_name",),
            "qualification_type",
            {"employee-qualifications": ("qualification_id", "qualification_id")},
        ),
        "employee-qualifications": View(
            m.EmployeeQualification,
            "qualification_id",
            ("employee_id", "institution", "year_obtained"),
            ("institution",),
        ),
    },
    "academic": {
        "faculties": View(
            m.Faculty,
            "faculty_id",
            ("faculty_code", "faculty_name", "status"),
            ("faculty_code", "faculty_name"),
            "status",
            {"majors": ("faculty_id", "faculty_id")},
        ),
        "majors": View(
            m.Major,
            "major_id",
            ("major_code", "major_name", "faculty_id", "status"),
            ("major_code", "major_name"),
            "status",
            {"programs": ("major_id", "major_id")},
        ),
        "programs": View(
            m.Program,
            "program_code",
            ("program_name", "major_id", "degree_level", "duration_years", "status"),
            ("program_code", "program_name"),
            "status",
            {
                "curricula": ("program_id", "program_id"),
                "cohorts": ("program_id", "program_id"),
                "students": ("program_id", "program_id"),
            },
        ),
        "courses": View(
            m.Course,
            "course_id",
            ("course_code", "course_name", "credit_hours", "status"),
            ("course_code", "course_name"),
            "status",
            {"classes": ("course_id", "course_id")},
        ),
        "semesters": View(
            m.Semester,
            "semester_id",
            ("semester_code", "academic_year", "start_date", "end_date", "status"),
            ("semester_code", "academic_year"),
            "status",
            {"classes": ("semester_id", "semester_id")},
        ),
        "students": View(
            m.Student,
            "student_id",
            ("student_code", "full_name", "program_id", "cohort_class_id", "student_status"),
            ("student_code", "full_name"),
            "student_status",
            {"enrollments": ("student_id", "student_id"), "grades": ("student_id", "student_id")},
        ),
        "cohorts": View(
            m.CohortClass,
            "cohort_class_id",
            ("cohort_code", "cohort_name", "program_id", "status"),
            ("cohort_code", "cohort_name"),
            "status",
            {"students": ("cohort_class_id", "cohort_class_id")},
        ),
        "classes": View(
            m.CourseClass,
            "class_id",
            ("class_code", "course_id", "semester_id", "room", "max_capacity", "class_status"),
            ("class_code", "room"),
            "class_status",
            {"teaching": ("class_id", "class_id"), "enrollments": ("class_id", "class_id")},
        ),
        "teaching": View(
            m.ClassLecturer,
            "class_lecturer_id",
            ("class_id", "lecturer_id", "teaching_role", "assigned_from", "assigned_to"),
            (),
            "teaching_role",
        ),
        "curricula": View(
            m.Curriculum,
            "curriculum_id",
            ("curriculum_code", "curriculum_name", "program_id", "version", "status"),
            ("curriculum_code", "curriculum_name"),
            "status",
            {"curriculum-courses": ("curriculum_id", "curriculum_id")},
        ),
        "curriculum-courses": View(
            m.CurriculumCourse,
            "curriculum_course_id",
            (
                "curriculum_id",
                "course_id",
                "semester_no",
                "course_type",
                "is_required",
                "prerequisite_course_id",
            ),
            (),
            "course_type",
        ),
        "enrollments": View(
            m.Enrollment,
            "enrollment_id",
            ("student_id", "class_id", "enrollment_date", "enrollment_status"),
            (),
            "enrollment_status",
            {"grades": ("enrollment_id", "enrollment_id")},
        ),
        "grades": View(
            m.EnrollmentGrade,
            "enrollment_grade_id",
            (
                "enrollment_id",
                "midterm_score",
                "final_score",
                "total_score",
                "grade_value",
                "letter_grade",
            ),
            ("letter_grade",),
            "letter_grade",
        ),
    },
    "admissions": {
        "applicants": View(
            m.Applicant,
            "applicant_id",
            ("full_name", "high_school_name", "province"),
            ("full_name", "high_school_name", "province"),
        ),
        "years": View(
            m.AdmissionYear,
            "admission_year_id",
            ("year_label", "start_date", "end_date", "status"),
            ("year_label",),
            "status",
        ),
        "methods": View(
            m.AdmissionMethod,
            "admission_method_id",
            ("method_code", "method_name", "max_score", "is_active"),
            ("method_code", "method_name"),
            "is_active",
        ),
    },
}

DEPARTMENTS = {"hr": "PNS", "academic": "PDT", "admissions": "PTS"}
GOLD_JOB = table("gold_job", column("job_id"), column("dataset_id"), schema="app")


def manager_read(user: dict) -> bool:
    return not set(user["roles"]).intersection(
        DATA_WRITE_ROLES | UPLOAD_STAFF_DOMAINS.keys()
    ) and any(role in MANAGER_SCOPES for role in user["roles"])


def missing() -> AppException:
    return AppException(
        "Không tìm thấy dữ liệu trong phạm vi được phép.",
        code="STAFF_RECORD_NOT_FOUND",
        status_code=404,
    )


def attributed(table, domain, departments, dataset_id, *, updated_from=None, updated_through=None):
    source = Dataset.__table__.alias("record_source")
    # A shared source-system namespace alone cannot prove department ownership.
    identity_entity = next(name for name, model in MODELS.items() if model is table)
    lineage = (
        select(1)
        .select_from(IDENTITIES.join(GOLD_JOB, GOLD_JOB.c.job_id == IDENTITIES.c.last_gold_job_id))
        .join(source, source.c.dataset_id == GOLD_JOB.c.dataset_id)
        .where(
            IDENTITIES.c.entity == identity_entity,
            source.c.domain == domain,
            source.c.status == "ACTIVE",
            source.c.owner_department_id.in_(departments),
            *(
                IDENTITIES.c.target_key[col.name].as_string() == cast(col, String)
                for col in table.primary_key
            ),
        )
        .correlate(table)
    )
    if dataset_id is not None:
        lineage = lineage.where(source.c.dataset_id == dataset_id)
    local_day = cast(func.timezone("Asia/Ho_Chi_Minh", IDENTITIES.c.updated_at), Date)
    if updated_from:
        lineage = lineage.where(local_day >= updated_from)
    if updated_through:
        lineage = lineage.where(local_day <= updated_through)
    return lineage.exists()


def manager_records(
    table, domain, departments, dataset_id, *, updated_from=None, updated_through=None
):
    lineage = attributed(
        table,
        domain,
        departments,
        dataset_id,
        updated_from=updated_from,
        updated_through=updated_through,
    )
    if domain == "hr" and not (dataset_id or updated_from or updated_through):
        assignment = m.Assignment.__table__
        # These relationships carry a department even for records created outside ingestion.
        if table is assignment:
            return assignment.c.department_id.in_(departments)
        if table in (m.Employee.__table__, m.EmployeeQualification.__table__):
            today = func.current_date()
            return exists(
                select(1).where(
                    assignment.c.department_id.in_(departments),
                    assignment.c.employee_id == table.c.employee_id,
                    assignment.c.assignment_status == "ACTIVE",
                    assignment.c.start_date <= today,
                    or_(assignment.c.end_date.is_(None), assignment.c.end_date >= today),
                )
            )
        if table is m.Position.__table__:
            return or_(
                lineage,
                exists(
                    select(1).where(
                        assignment.c.department_id.in_(departments),
                        assignment.c.position_id == table.c.position_id,
                    )
                ),
            )
        if table is m.Qualification.__table__:
            qualification = m.EmployeeQualification.__table__
            return or_(
                lineage,
                exists(
                    select(1)
                    .select_from(
                        qualification.join(
                            assignment,
                            qualification.c.employee_id == assignment.c.employee_id,
                        )
                    )
                    .where(
                        assignment.c.department_id.in_(departments),
                        qualification.c.qualification_id == table.c.qualification_id,
                    )
                ),
            )
    if domain == "admissions" and table in (m.AdmissionYear.__table__, m.AdmissionMethod.__table__):
        admission = m.Admission.__table__
        key = next(iter(table.primary_key))
        referenced = exists(
            select(1).where(
                admission.c[key.name] == key,
                attributed(
                    admission,
                    domain,
                    departments,
                    dataset_id,
                    updated_from=updated_from,
                    updated_through=updated_through,
                ),
            )
        )
        return or_(lineage, referenced)
    return lineage


async def scope(db: AsyncSession, user: dict, domain: str) -> tuple[int, ...] | None:
    roles = set(user["roles"])
    if not DATA_WRITE_ROLES.isdisjoint(roles):
        return None
    if manager_read(user):
        access = await manager_access(db, user)
        departments = tuple(dept for area, dept in access.scopes if area == domain)
        if not departments:
            raise missing()
        return departments
    if not any(role in roles and target == domain for role, target in UPLOAD_STAFF_DOMAINS.items()):
        raise missing()
    assigned = await active_department_choices(db, int(user["sub"]))
    if not any(row["department_code"] == DEPARTMENTS[domain] for row in assigned):
        raise missing()
    return tuple(row["department_id"] for row in assigned)


def query_for(
    domain: str,
    entity: str,
    departments,
    namespace: str | None,
    *,
    manager: bool = False,
    dataset_id: int | None = None,
):
    view = VIEWS[domain].get(entity)
    if view is None:
        raise missing()
    table = view.model.__table__
    query = select(*(table.c[name] for name in (view.key, *view.columns)))
    search = [table.c[name] for name in view.search]
    if domain == "hr" and departments is not None:
        if entity == "assignments":
            query = query.where(m.Assignment.department_id.in_(departments))
        elif entity in {"employees", "employee-qualifications"}:
            predicate = exists(
                select(1).where(
                    m.Assignment.employee_id == table.c.employee_id,
                    m.Assignment.department_id.in_(departments),
                )
            )
            query = query.where(predicate)
    if entity == "employee-qualifications":
        query = query.join(
            m.Qualification, m.Qualification.qualification_id == table.c.qualification_id
        ).add_columns(m.Qualification.qualification_name)
        search.append(m.Qualification.qualification_name)
    elif entity == "assignments":
        query = (
            query.join(m.Position, m.Position.position_id == table.c.position_id)
            .join(m.Employee, m.Employee.employee_id == table.c.employee_id)
            .add_columns(m.Position.position_name, m.Employee.full_name)
        )
        search.extend((m.Position.position_name, m.Employee.full_name))
    elif entity == "teaching":
        query = query.join(m.Employee, m.Employee.employee_id == table.c.lecturer_id).add_columns(
            m.Employee.full_name
        )
        search.append(m.Employee.full_name)
    elif entity == "curriculum-courses":
        query = query.join(m.Course, m.Course.course_id == table.c.course_id).add_columns(
            m.Course.course_code, m.Course.course_name
        )
        search.extend((m.Course.course_code, m.Course.course_name))
    elif entity in {"enrollments", "grades"}:
        if entity == "grades":
            query = query.join(m.Enrollment, m.Enrollment.enrollment_id == table.c.enrollment_id)
        query = (
            query.join(m.Student, m.Student.student_id == m.Enrollment.student_id)
            .join(m.CourseClass, m.CourseClass.class_id == m.Enrollment.class_id)
            .add_columns(m.Student.student_code, m.Student.full_name, m.CourseClass.class_code)
        )
        search.extend((m.Student.student_code, m.Student.full_name, m.CourseClass.class_code))
    elif entity == "applicants":
        identity = IDENTITIES.alias()
        code = (
            select(func.min(identity.c.source_key))
            .where(
                identity.c.namespace == namespace,
                identity.c.entity == "applicant",
                identity.c.target_key["applicant_id"].as_string()
                == cast(table.c.applicant_id, String),
            )
            .scalar_subquery()
        )
        query = query.where(code.is_not(None)).add_columns(code.label("source_key"))
        search.append(code)
    if manager:
        query = query.where(manager_records(table, domain, departments, dataset_id))
    return query, table, view, search


async def namespace_for(db, user, departments, dataset_id):
    if not dataset_id:
        raise missing()
    from app.modules.admissions.contracts import AdmissionRuleError
    from app.repositories.admission_workflow_repo import api_actor

    if departments is not None and not await db.scalar(
        select(Dataset.dataset_id).where(
            Dataset.dataset_id == dataset_id,
            Dataset.owner_department_id.in_(departments),
            Dataset.domain == "admissions",
        )
    ):
        raise missing()
    try:
        return await db.run_sync(
            lambda session: api_actor(session.connection(), user, dataset_id).namespace
        )
    except AdmissionRuleError:
        raise missing() from None


def public_record(record):
    data = dict(record)
    if source_key := data.pop("source_key", None):
        key = json.loads(source_key)
        if isinstance(key, list) and len(key) == 1 and isinstance(key[0], str):
            data["applicant_code"] = key[0]
    return data


async def page(db, user, domain, entity, filters, *, key=None, related=None):
    departments = await scope(db, user, domain)
    options = {"manager": manager_read(user), "dataset_id": filters.dataset_id}
    namespace = (
        await namespace_for(db, user, departments, filters.dataset_id)
        if entity == "applicants"
        else None
    )
    query, table, view, search = query_for(domain, entity, departments, namespace, **options)
    if key is not None:
        if entity == "employee-qualifications":
            parts = key.split("-")
            if len(parts) != 2 or not all(
                part.isascii() and part.isdecimal() and len(part) <= 18 for part in parts
            ):
                raise missing()
            query = query.where(
                table.c.employee_id == int(parts[0]), table.c.qualification_id == int(parts[1])
            )
        elif view.key == "program_code":
            query = query.where(table.c.program_code == key)
        elif key.isascii() and key.isdecimal() and len(key) <= 18:
            query = query.where(table.c[view.key] == int(key))
        else:
            raise missing()
        if related is None:
            record = (await db.execute(query)).mappings().one_or_none()
            if record is None:
                raise missing()
            return {"item": public_record(record), "relations": list(view.relations)}
        relation = view.relations.get(related)
        if relation is None:
            raise missing()
        parent, foreign = relation
        parent_id = await db.scalar(
            query.with_only_columns(table.c[parent], maintain_column_froms=True)
        )
        if parent_id is None:
            raise missing()
        query, table, view, search = query_for(domain, related, departments, namespace, **options)
        relation_key = (
            m.Enrollment.student_id
            if related == "grades" and foreign == "student_id"
            else table.c[foreign]
        )
        query = query.where(relation_key == parent_id)
    if filters.search:
        query = query.where(
            or_(
                *(
                    column.icontains(filters.search, autoescape=True)
                    for column in search or [cast(table.c[view.key], String)]
                )
            )
        )
    if filters.status and view.status:
        query = query.where(
            func.lower(cast(table.c[view.status], String)) == filters.status.lower()
        )
    column = (
        query.selected_columns[filters.sort]
        if filters.sort and filters.sort in query.selected_columns
        else table.c[view.key]
    )
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.execute(
        query.order_by(column.desc() if filters.descending else column.asc(), *table.primary_key)
        .limit(filters.limit)
        .offset(filters.offset)
    )
    return {"items": [public_record(record) for record in rows.mappings()], "total": total}


async def overview(db, user, domain, dataset_id):
    departments = await scope(db, user, domain)
    options = {"manager": manager_read(user), "dataset_id": dataset_id}
    counts = {}
    for entity in VIEWS[domain]:
        if entity == "applicants":
            continue
        query, _, _, _ = query_for(domain, entity, departments, None, **options)
        counts[entity] = await db.scalar(select(func.count()).select_from(query.subquery()))
    if domain == "admissions" and dataset_id:
        from app.repositories.admission_api_repo import registrations

        namespace = await namespace_for(db, user, departments, dataset_id)
        query, _, _, _ = query_for(domain, "applicants", departments, namespace, **options)
        counts["applicants"] = await db.scalar(select(func.count()).select_from(query.subquery()))
        for entity, workflow in (("applications", None), ("enrollment", "enrollment")):
            report = await db.run_sync(
                lambda session, workflow=workflow: registrations(
                    session.connection(),
                    user,
                    dataset_id,
                    limit=1,
                    workflow=workflow,
                )
            )
            counts[entity] = report["total"]
    return counts
