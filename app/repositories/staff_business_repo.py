"""Read-only, allow-listed projections for Staff business records."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import Date, String, and_, case, cast, column, exists, func, or_, select, table

from app.core.exceptions import AppException
from app.core.roles import DATA_WRITE_ROLES, MANAGER_SCOPES, UPLOAD_STAFF_DOMAINS
from app.modules.admissions.models import EVENTS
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
        "lecturers": View(
            m.Lecturer,
            "employee_id",
            ("academic_degree", "academic_title", "research_field"),
            (),
            relations={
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
        "applications": View(
            m.Admission,
            "admission_id",
            (
                "preference_rank",
                "application_date",
                "admission_score",
                "admission_status",
                "enrollment_status",
                "enrollment_date",
            ),
            (),
            "admission_status",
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


def attributed(
    table,
    domain,
    departments,
    dataset_id,
    *,
    updated_from=None,
    updated_through=None,
    namespace=None,
):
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
    if namespace is not None:
        lineage = lineage.where(IDENTITIES.c.namespace == namespace)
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
    staff_output: bool = False,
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
        elif entity in {"employees", "lecturers", "employee-qualifications"}:
            predicate = exists(
                select(1)
                .where(
                    m.Assignment.employee_id == table.c.employee_id,
                    m.Assignment.department_id.in_(departments),
                )
                # Callers may join assignment onto this query; only the scoped table correlates.
                .correlate(table)
            )
            query = query.where(predicate)
    if entity == "lecturers":
        query = query.join(m.Employee, m.Employee.employee_id == table.c.employee_id)
        query = query.add_columns(
            m.Employee.employee_code, m.Employee.full_name, m.Employee.employee_status
        )
        search.extend((m.Employee.employee_code, m.Employee.full_name))
    elif entity == "employee-qualifications":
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
    elif entity in {"applicants", "applications"}:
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
        if departments is not None and not manager:
            query = query.where(attributed(table, domain, departments, None, namespace=namespace))
        search.append(code)
    if staff_output or entity == "applications":
        query, extra = business_columns(query, domain, entity)
        search.extend(extra)
        if (
            domain == "admissions"
            and entity in {"years", "methods"}
            and departments is not None
            and not manager
        ):
            query = query.where(manager_records(table, domain, departments, dataset_id))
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
    manager = manager_read(user)
    if manager and entity in {"lecturers", "applications"}:
        raise missing()
    options = {
        "manager": manager,
        "dataset_id": filters.dataset_id,
        "staff_output": not manager,
    }
    namespace = (
        await namespace_for(db, user, departments, filters.dataset_id)
        if entity in {"applicants", "applications"}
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
    if options["staff_output"]:
        query = apply_business_filters(query, domain, related or entity, departments, filters)
        if entity == "applicants":
            query = filter_applicants(query, departments, namespace, filters)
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
    update = last_sync(table, departments, domain) if options["staff_output"] else None
    if update is None:
        total = await db.scalar(select(func.count()).select_from(query.subquery()))
        latest = None
    else:
        window = query.add_columns(update.label("last_sync")).subquery()
        total, latest = (
            await db.execute(select(func.count(), func.max(window.c.last_sync)).select_from(window))
        ).one()
    rows = await db.execute(
        query.order_by(column.desc() if filters.descending else column.asc(), *table.primary_key)
        .limit(filters.limit)
        .offset(filters.offset)
    )
    return {
        "items": [public_record(record) for record in rows.mappings()],
        "total": total,
        **(
            {
                "updated_at": latest,
                "supported_filters": supported_filters(query, domain, related or entity),
            }
            if options["staff_output"]
            else {}
        ),
    }


async def overview(db, user, domain, dataset_id):
    departments = await scope(db, user, domain)
    options = {"manager": manager_read(user), "dataset_id": dataset_id}
    counts = {}
    for entity in VIEWS[domain]:
        if entity in {"applicants", "applications"} or (
            entity == "lecturers" and options["manager"]
        ):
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


def last_sync(record, departments, domain):
    entity = next((name for name, model in MODELS.items() if model is record), None)
    if entity is None:
        return None
    source = Dataset.__table__
    query = (
        select(func.max(IDENTITIES.c.updated_at))
        .select_from(IDENTITIES.join(GOLD_JOB, GOLD_JOB.c.job_id == IDENTITIES.c.last_gold_job_id))
        .join(source, source.c.dataset_id == GOLD_JOB.c.dataset_id)
        .where(
            IDENTITIES.c.entity == entity,
            source.c.domain == domain,
            *(
                IDENTITIES.c.target_key[col.name].as_string() == cast(col, String)
                for col in record.primary_key
            ),
        )
        .correlate(record)
    )
    if departments is not None:
        query = query.where(source.c.owner_department_id.in_(departments))
    if entity == "admission":
        audit = (
            select(func.max(EVENTS.c.created_at))
            .select_from(EVENTS.join(source, source.c.dataset_id == EVENTS.c.dataset_id))
            .where(EVENTS.c.admission_id == record.c.admission_id, source.c.domain == domain)
            .correlate(record)
        )
        if departments is not None:
            audit = audit.where(source.c.owner_department_id.in_(departments))
        return func.greatest(query.scalar_subquery(), audit.scalar_subquery())
    return query.scalar_subquery()


def scoped_last_sync(record, keys, departments, domain):
    """Lần Gold cập nhật gần nhất của đúng các bản ghi có khóa trong `keys`, tính một lần.

    Cùng kết quả với ``max(last_sync(...))`` trên từng dòng, nhưng không chạy truy vấn con cho
    mỗi dòng (bảng đăng ký học phần có hàng trăm nghìn dòng). `keys` là một cột khóa chính
    của `record` lấy từ tập đã lọc theo quyền (thường là cột của một CTE).
    """
    entity = next((name for name, model in MODELS.items() if model is record), None)
    pk = list(record.primary_key)
    if entity is None or len(pk) != 1 or entity == "admission":
        return None
    source = Dataset.__table__
    query = (
        select(func.max(IDENTITIES.c.updated_at))
        .select_from(IDENTITIES.join(GOLD_JOB, GOLD_JOB.c.job_id == IDENTITIES.c.last_gold_job_id))
        .join(source, source.c.dataset_id == GOLD_JOB.c.dataset_id)
        .where(
            IDENTITIES.c.entity == entity,
            source.c.domain == domain,
            IDENTITIES.c.target_key[pk[0].name].as_string().in_(select(cast(keys, String))),
        )
    )
    if departments is not None:
        query = query.where(source.c.owner_department_id.in_(departments))
    return query.scalar_subquery()


def current_assignment():
    today = cast(func.timezone("Asia/Ho_Chi_Minh", func.now()), Date)
    return and_(
        m.Assignment.assignment_status == "ACTIVE",
        m.Assignment.start_date <= today,
        or_(m.Assignment.end_date.is_(None), m.Assignment.end_date >= today),
    )


def academic_joins(query, entity):
    if entity in {"enrollments", "grades", "teaching"}:
        if entity == "teaching":
            query = query.join(m.CourseClass, m.CourseClass.class_id == m.ClassLecturer.class_id)
            query = query.add_columns(m.CourseClass.class_code)
        query = query.join(m.Course, m.Course.course_id == m.CourseClass.course_id)
        query = query.add_columns(m.Course.course_code, m.Course.course_name)
    if entity in {"classes", "enrollments", "grades", "teaching"}:
        if entity == "classes":
            query = query.join(m.Course, m.Course.course_id == m.CourseClass.course_id)
            query = query.add_columns(m.Course.course_code, m.Course.course_name)
        query = query.join(m.Semester, m.Semester.semester_id == m.CourseClass.semester_id)
        query = query.add_columns(m.Semester.semester_code, m.Semester.academic_year)
    if entity in {"students", "cohorts", "enrollments", "grades", "curricula"}:
        owner = (
            m.Student
            if entity in {"students", "enrollments", "grades"}
            else VIEWS["academic"][entity].model
        )
        query = query.join(m.Program, m.Program.program_id == owner.program_id)
        query = query.add_columns(m.Program.program_code, m.Program.program_name)
        if entity != "curricula":
            query = query.join(
                m.AdmissionYear, m.AdmissionYear.admission_year_id == owner.admission_year_id
            )
            query = query.add_columns(m.AdmissionYear.year_label)
        if entity == "students":
            query = query.outerjoin(
                m.CohortClass, m.CohortClass.cohort_class_id == m.Student.cohort_class_id
            )
            query = query.add_columns(m.CohortClass.cohort_code, m.CohortClass.cohort_name)
    if entity in {"students", "cohorts", "enrollments", "grades", "programs", "curricula"}:
        query = query.join(m.Major, m.Major.major_id == m.Program.major_id)
        query = query.add_columns(m.Major.major_code, m.Major.major_name)
    if entity in {
        "students",
        "cohorts",
        "enrollments",
        "grades",
        "programs",
        "majors",
        "curricula",
    }:
        query = query.join(m.Faculty, m.Faculty.faculty_id == m.Major.faculty_id)
        query = query.add_columns(m.Faculty.faculty_code, m.Faculty.faculty_name)
    if entity == "grades":
        query = query.add_columns(
            case((m.EnrollmentGrade.total_score.is_not(None), "RECORDED"), else_="PARTIAL").label(
                "grade_state"
            )
        )
    return query


def business_columns(query, domain, entity):
    before = set(query.selected_columns.keys())
    if domain == "academic":
        query = academic_joins(query, entity)
    elif entity == "assignments":
        query = query.join(m.Department, m.Department.department_id == m.Assignment.department_id)
        query = query.add_columns(
            m.Department.department_code,
            m.Department.department_name,
            m.Position.position_code,
            m.Employee.employee_code,
            m.Employee.employee_status,
        )
    elif entity == "employee-qualifications":
        query = query.join(
            m.Employee, m.Employee.employee_id == m.EmployeeQualification.employee_id
        )
        query = query.add_columns(
            m.Employee.employee_code,
            m.Employee.full_name,
            m.Employee.employee_status,
            m.Qualification.qualification_type,
        )
    elif entity == "applications":
        query = (
            query.join(m.Applicant, m.Applicant.applicant_id == m.Admission.applicant_id)
            .join(m.Program, m.Program.program_id == m.Admission.program_id)
            .join(m.Major, m.Major.major_id == m.Program.major_id)
            .join(
                m.AdmissionYear, m.AdmissionYear.admission_year_id == m.Admission.admission_year_id
            )
            .outerjoin(
                m.AdmissionMethod,
                m.AdmissionMethod.admission_method_id == m.Admission.admission_method_id,
            )
            .add_columns(
                m.Applicant.full_name,
                m.Program.program_code,
                m.Program.program_name,
                m.Major.major_code,
                m.Major.major_name,
                m.AdmissionYear.year_label,
                m.AdmissionMethod.method_code,
                m.AdmissionMethod.method_name,
            )
        )
    return query, [
        col
        for col in query.selected_columns
        if col.key not in before and col.key.endswith(("_code", "_name"))
    ]


BUSINESS_FILTERS = {
    "hr": ("department_code", "position_code", "employee_status", "qualification_type"),
    "academic": ("academic_year", "semester_code", "faculty_code", "major_code", "year_label"),
    "admissions": ("year_label", "major_code", "method_code", "admission_status"),
}


INDIRECT_FILTERS = {
    "employees": {"department_code", "position_code"},
    "lecturers": {"department_code", "position_code"},
    "positions": {"department_code", "employee_status"},
    "employee-qualifications": {"department_code", "position_code"},
    "applicants": set(BUSINESS_FILTERS["admissions"]),
}


def supported_filters(query, domain, entity):
    return [
        key
        for key in BUSINESS_FILTERS[domain]
        if key in query.selected_columns or key in INDIRECT_FILTERS.get(entity, ())
    ]


def grade_required():
    return or_(
        func.upper(m.Enrollment.enrollment_status) == "COMPLETED",
        and_(
            func.upper(m.CourseClass.class_status).in_(("CLOSED", "COMPLETED")),
            func.upper(m.Enrollment.enrollment_status).in_(("ENROLLED", "REGISTERED")),
        ),
    )


def total_grade():
    return exists(
        select(1).where(
            m.EnrollmentGrade.enrollment_id == m.Enrollment.enrollment_id,
            m.EnrollmentGrade.total_score.is_not(None),
        )
    )


def teaching_assignment():
    today = cast(func.timezone("Asia/Ho_Chi_Minh", func.now()), Date)
    return exists(
        select(1).where(
            m.ClassLecturer.class_id == m.CourseClass.class_id,
            or_(
                m.ClassLecturer.assigned_from.is_(None),
                m.ClassLecturer.assigned_from <= func.least(today, m.Semester.end_date),
            ),
            or_(
                m.ClassLecturer.assigned_to.is_(None),
                m.ClassLecturer.assigned_to >= m.Semester.start_date,
            ),
        )
    )


SUBSETS = {
    # Trang Sinh viên của nhân viên: lọc sinh viên chưa xếp lớp sinh hoạt.
    "students": {"no_cohort": lambda: m.Student.cohort_class_id.is_(None)},
    "employees": {
        "working": lambda: func.upper(m.Employee.employee_status) == "ACTIVE",
        "departed": lambda: func.upper(m.Employee.employee_status).in_(("RESIGNED", "RETIRED")),
    },
    "assignments": {"current": current_assignment},
    "enrollments": {
        "missing-grade": lambda: and_(grade_required(), ~total_grade()),
        "recorded-grade": lambda: and_(grade_required(), total_grade()),
    },
    "classes": {
        "assigned": teaching_assignment,
        "missing-teacher": lambda: and_(
            func.upper(m.CourseClass.class_status).in_(
                ("IN_PROGRESS", "INPROGRESS", "CLOSED", "COMPLETED")
            ),
            ~teaching_assignment(),
        ),
    },
    "applications": {
        "unknown-method": lambda: func.nullif(func.btrim(m.AdmissionMethod.method_code), "").is_(
            None
        ),
        "decided": lambda: func.upper(m.Admission.admission_status).in_(("ACCEPTED", "REJECTED")),
        "pending-result": lambda: func.upper(m.Admission.admission_status).in_(
            ("APPLIED", "WAITLISTED")
        ),
        "accepted": lambda: func.upper(m.Admission.admission_status) == "ACCEPTED",
        "rejected": lambda: func.upper(m.Admission.admission_status) == "REJECTED",
        "confirmed": lambda: and_(
            func.upper(m.Admission.admission_status) == "ACCEPTED",
            func.upper(m.Admission.enrollment_status) == "CONFIRMED",
        ),
        "pending-confirmation": lambda: and_(
            func.upper(m.Admission.admission_status) == "ACCEPTED",
            func.upper(m.Admission.enrollment_status) == "PENDING",
        ),
        "declined": lambda: and_(
            func.upper(m.Admission.admission_status) == "ACCEPTED",
            func.upper(m.Admission.enrollment_status) == "DECLINED",
        ),
    },
}


def assignment_membership(owner, departments, *, department=None, position=None, status=None):
    query = select(1).select_from(m.Assignment).where(current_assignment())
    query = query.where(owner)
    if departments is not None:
        query = query.where(m.Assignment.department_id.in_(departments))
    if department:
        query = query.join(m.Department, m.Department.department_id == m.Assignment.department_id)
        query = query.where(m.Department.department_code == department)
    if position:
        query = query.join(m.Position, m.Position.position_id == m.Assignment.position_id)
        query = query.where(m.Position.position_code == position)
    if status:
        query = query.join(m.Employee, m.Employee.employee_id == m.Assignment.employee_id)
        query = query.where(m.Employee.employee_status == status)
    return query.exists()


def apply_business_filters(query, domain, entity, departments, filters, *, subset=True):
    for dimension in BUSINESS_FILTERS[domain]:
        value = getattr(filters, dimension, None)
        if value and dimension in query.selected_columns:
            query = query.where(query.selected_columns[dimension] == value)
    if domain == "hr" and entity in {
        "employees",
        "lecturers",
        "employee-qualifications",
        "positions",
    }:
        position = getattr(filters, "position_code", None)
        department = getattr(filters, "department_code", None)
        status = getattr(filters, "employee_status", None)
        if entity == "positions" and (department or status):
            query = query.where(
                assignment_membership(
                    m.Assignment.position_id == m.Position.position_id,
                    departments,
                    department=department,
                    status=status,
                )
            )
        elif entity != "positions" and (position or department):
            model = VIEWS[domain][entity].model
            query = query.where(
                assignment_membership(
                    m.Assignment.employee_id == model.employee_id,
                    departments,
                    department=department,
                    position=position,
                )
            )
    if domain == "admissions" and entity == "applications":
        if start := getattr(filters, "application_from", None):
            query = query.where(m.Admission.application_date >= start)
        if end := getattr(filters, "application_through", None):
            query = query.where(m.Admission.application_date <= end)
    if (
        domain == "academic"
        and entity == "students"
        and (cohort := getattr(filters, "cohort_code", None))
    ):
        query = query.where(m.CohortClass.cohort_code == cohort)
    predicate = SUBSETS.get(entity, {}).get(getattr(filters, "subset", None))
    if subset and predicate is not None:
        query = query.where(predicate())
    return query


def filter_applicants(query, departments, namespace, filters):
    if not any(getattr(filters, name, None) for name in BUSINESS_FILTERS["admissions"]):
        return query
    applications, _, _, _ = query_for("admissions", "applications", departments, namespace)
    applications = apply_business_filters(
        applications, "admissions", "applications", departments, filters
    )
    admission = applications.add_columns(m.Admission.applicant_id).subquery()
    return query.where(
        exists(select(1).where(admission.c.applicant_id == m.Applicant.applicant_id))
    )
