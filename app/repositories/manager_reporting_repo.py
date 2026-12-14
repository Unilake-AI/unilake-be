"""Scoped queries for printable Manager reports."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import String, case, cast, func, or_, select

from app.modules.datasources.models import Dataset
from app.modules.ingestion.models import IngestionJob
from app.modules.pipeline.repositories.object_metadata import configuration
from app.modules.users import models as m
from app.repositories import manager_business_repo, manager_report_repo, staff_file_repo
from app.repositories.silver_governance_repo import manager_authorized, review_dataset
from app.repositories.staff_business_repo import attributed, manager_records, query_for

LOCAL = ZoneInfo("Asia/Ho_Chi_Minh")


def local_boundary(day: date, *, through=False):
    value = datetime.combine(day, time.min, LOCAL)
    return value + timedelta(days=through)


def date_filter(query, field, filters, *, naive=False):
    if filters.start:
        start = local_boundary(filters.start)
        query = query.where(
            field >= (start.astimezone(UTC).replace(tzinfo=None) if naive else start)
        )
    if filters.end:
        end = local_boundary(filters.end, through=True)
        query = query.where(field < (end.astimezone(UTC).replace(tzinfo=None) if naive else end))
    return query


def search_filter(query, search, columns):
    return (
        query.where(or_(*(cast(col, String).icontains(search, autoescape=True) for col in columns)))
        if search and columns
        else query
    )


def ownership(table, domain, departments, filters):
    options = {
        "updated_from": filters.start,
        "updated_through": filters.end,
    }
    owner = manager_records(table, domain, departments, filters.dataset_id, **options)
    if (
        domain == "hr"
        and table is m.Employee.__table__
        and not (filters.start or filters.end or filters.dataset_id)
    ):
        return or_(owner, attributed(table, domain, departments, None))
    return owner


def business_query(domain, report, departments, filters):
    if report.source == "admissions":
        table = m.Admission.__table__
        query = (
            select(
                *table.c,
                m.Program.program_name,
                m.Applicant.full_name,
                m.AdmissionYear.year_label,
                m.AdmissionMethod.method_name,
            )
            .join(m.Program, m.Program.program_id == table.c.program_id)
            .join(m.Applicant, m.Applicant.applicant_id == table.c.applicant_id)
            .join(m.AdmissionYear, m.AdmissionYear.admission_year_id == table.c.admission_year_id)
            .join(
                m.AdmissionMethod,
                m.AdmissionMethod.admission_method_id == table.c.admission_method_id,
            )
        )
        if report.view == "results":
            query = query.where(
                table.c.admission_status.in_(("ACCEPTED", "REJECTED", "WAITLISTED"))
            )
        if report.view == "enrollment":
            query = query.where(table.c.admission_status == "ACCEPTED")
    else:
        # Applicants are attributed to their own synchronized records. The report
        # does not need or expose source-specific identifiers.
        if report.view == "applicants":
            table = m.Applicant.__table__
            query = select(*(table.c[key] for key in report.columns))
        else:
            # The employee report uses the same ownership union as the overview,
            # including synchronized HR records that have no current assignment.
            scope = None if domain == "hr" and report.view == "employees" else departments
            query, table, _, _ = query_for(domain, report.view, scope, None)
        if report.view == "teaching":
            query = query.join(
                m.CourseClass, m.CourseClass.class_id == table.c.class_id
            ).add_columns(m.CourseClass.class_code)

    query = query.where(ownership(table, domain, departments, filters))
    columns = [query.selected_columns[key] for key in report.columns]
    query = search_filter(query, filters.search, columns)
    return query.with_only_columns(*columns, maintain_column_froms=True).order_by(
        *table.primary_key
    )


async def page_rows(db, query, offset, limit):
    total = await db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    data = (await db.execute(query.limit(limit).offset(offset))).mappings()
    return [dict(row) for row in data], total


async def files(db, access, domain, report, filters, offset, limit):
    user = {
        "sub": access.context.user_id,
        "roles": [r for r in access.context.roles if r.endswith("_MANAGER")],
    }
    raw = await staff_file_repo.visible_jobs(db, user, domain)
    raw = raw.where(
        Dataset.status == "ACTIVE",
        IngestionJob.ingestion_job_id
        == func.coalesce(IngestionJob.root_job_id, IngestionJob.ingestion_job_id),
    )
    query = staff_file_repo.with_pipeline(raw)
    if filters.dataset_id:
        query = query.where(Dataset.dataset_id == filters.dataset_id)
    file_name = IngestionJob.upload_input["filename"].as_string()
    username = query.selected_columns["username"]
    query = date_filter(query, IngestionJob.created_at, filters, naive=True)
    query = search_filter(query, filters.search, (file_name, Dataset.dataset_name, username))
    columns = {
        "dataset": Dataset.dataset_name,
        "filename": file_name,
        "uploader": username,
        "rows": IngestionJob.rows_read,
        "uploaded_at": IngestionJob.created_at,
        "status": IngestionJob.status,
        "processing_status": staff_file_repo.PROCESSING_STATUS,
        **{
            key: staff_file_repo.P[key]
            for key in (
                "review_status",
                "summary_status",
                "update_status",
                "valid_rows",
                "merged_rows",
                "rows_to_fix",
            )
        },
    }
    return await page_rows(
        db,
        query.with_only_columns(
            *(columns[key].label(key) for key in report.columns), maintain_column_froms=True
        ).order_by(IngestionJob.created_at.desc(), IngestionJob.ingestion_job_id.desc()),
        offset,
        limit,
    )


async def issues(db, access, domain, filters, offset, limit):
    from app.modules.manager.schemas import ManagerIssueFilters

    query = manager_report_repo.issue_query(
        access, ManagerIssueFilters(domain=domain, dataset_id=filters.dataset_id)
    )
    c = query.selected_columns
    query = search_filter(query, filters.search, (c.title, Dataset.dataset_name, c.assignee_name))
    query = date_filter(query, c.updated_at, filters)
    return await page_rows(
        db,
        query.with_only_columns(
            c.title,
            Dataset.dataset_name.label("dataset"),
            c.assignee_name,
            c.status,
            c.updated_at,
            maintain_column_froms=True,
        ).order_by(c.updated_at.desc(), c.issue_id),
        offset,
        limit,
    )


def approval_state(connection, access, domain):
    if not manager_authorized(connection, str(access.context.user_id), domain):
        return None
    state = configuration(connection)
    return (
        state
        if any(
            grant["domain"] == domain
            and str(grant["user_id"]) == str(access.context.user_id)
            and grant["revoked_at"] is None
            for grant in state["grants"].values()
        )
        else None
    )


def approvals(connection, access, domain, filters, offset, limit):
    from app.core.exceptions import AppException

    state = approval_state(connection, access, domain)
    if state is None:
        raise AppException(
            "Bạn chưa được cấp quyền xem lịch sử phê duyệt.",
            status_code=403,
            code="REPORT_APPROVAL_SCOPE_REQUIRED",
        )
    rows = []
    for key, approval in state["approvals"].items():
        revision = state["revisions"].get(key)
        if not revision:
            continue
        definition = revision["definition"]
        if definition["domain"] != domain or (
            filters.dataset_id and filters.dataset_id != definition["dataset_id"]
        ):
            continue
        dataset = review_dataset(connection, definition)
        if not dataset or (filters.search and filters.search.casefold() not in dataset.casefold()):
            continue
        for status, field in (("APPROVED", "approved_at"), ("REVOKED", "revoked_at")):
            if event_time := approval[field]:
                actual = (
                    event_time
                    if isinstance(event_time, datetime)
                    else datetime.fromisoformat(str(event_time))
                )
                on_date = actual.astimezone(LOCAL).date()
                if (filters.start and on_date < filters.start) or (
                    filters.end and on_date > filters.end
                ):
                    continue
                rows.append(
                    {
                        "dataset": dataset,
                        "version": revision["revision"],
                        "status": status,
                        "date": actual,
                    }
                )
    rows.sort(key=lambda item: (item["date"], item["dataset"], item["version"]), reverse=True)
    return rows[offset : offset + limit], len(rows)


async def groups(db, access, domain, report, departments, filters, offset, limit):
    from app.modules.manager.schemas import BusinessStatisticsFilters

    if report.view in {"students-by-faculty", "students-by-major"}:
        table = m.Student.__table__
        if report.view.endswith("faculty"):
            group = func.coalesce(
                func.concat(m.Faculty.faculty_name, " · ", m.Faculty.faculty_code),
                "Chưa ghi nhận khoa",
            )
            group = case((m.Faculty.faculty_id.is_(None), "Chưa ghi nhận khoa"), else_=group)
        else:
            group = func.concat(m.Major.major_name, " · ", m.Major.major_code)
        query = (
            select(group.label("name"), func.count().label("count"))
            .select_from(m.Student)
            .join(m.Program, m.Student.program_id == m.Program.program_id)
            .join(m.Major, m.Program.major_id == m.Major.major_id)
            .outerjoin(m.Faculty, m.Faculty.faculty_id == m.Major.faculty_id)
            .where(ownership(table, domain, departments, filters))
        )
        return await page_rows(
            db,
            search_filter(query, filters.search, (group,)).group_by(group).order_by(group),
            offset,
            limit,
        )
    query_filters = BusinessStatisticsFilters.model_construct(
        dataset_id=filters.dataset_id,
        updated_from=filters.start,
        updated_through=filters.end,
        search=filters.search,
        offset=offset,
        limit=limit,
    )
    result = await manager_business_repo.read(db, access, domain, report.view, query_filters)
    return result["items"], result["total"]


async def counts(db, access, domain, departments, filters, offset, limit):
    if domain == "hr" and not (filters.start or filters.end):
        hr = await manager_business_repo.hr_headcounts(db, access, filters.dataset_id)
        rows = (
            []
            if hr is None
            else [
                {"name": name, "count": getattr(hr, key)}
                for key, name in [
                    ("employees", "Nhân sự"),
                    ("departments", "Phòng ban"),
                    ("assignments", "Phân công"),
                    ("lecturers", "Giảng viên"),
                ]
            ]
        )
        return rows[offset : offset + limit], len(rows)
    tables = {
        "hr": (("Nhân sự", m.Employee), ("Phân công", m.Assignment), ("Giảng viên", m.Lecturer)),
        "academic": (
            ("Sinh viên", m.Student),
            ("Chương trình đào tạo", m.Program),
            ("Học phần", m.Course),
            ("Lớp học phần", m.CourseClass),
            ("Đăng ký học phần", m.Enrollment),
        ),
        "admissions": (("Thí sinh", m.Applicant), ("Hồ sơ xét tuyển", m.Admission)),
    }
    rows = []
    for label, model in tables[domain]:
        table = model.__table__
        count = await db.scalar(
            select(func.count())
            .select_from(table)
            .where(ownership(table, domain, departments, filters))
        )
        rows.append({"name": label, "count": count})
    return rows[offset : offset + limit], len(rows)


async def rows(db, access, domain, report, filters, offset, limit):
    departments = tuple(department for area, department in access.scopes if area == domain)
    if report.source == "approvals":
        return await db.run_sync(
            lambda session: approvals(session.connection(), access, domain, filters, offset, limit)
        )
    if report.source == "issues":
        return await issues(db, access, domain, filters, offset, limit)
    if report.source == "files":
        return await files(db, access, domain, report, filters, offset, limit)
    if report.source == "counts":
        return await counts(db, access, domain, departments, filters, offset, limit)
    if report.source == "published":
        return await published_rows(db, access, domain, report, filters, offset, limit)
    if report.source == "group":
        return await groups(db, access, domain, report, departments, filters, offset, limit)
    return await page_rows(db, business_query(domain, report, departments, filters), offset, limit)


async def published_topics(db, access, domain, dataset_id=None):
    from sqlalchemy import text

    from app.modules.manager.report_registry import PUBLISHED
    from app.modules.manager.schemas import ReportFilters

    clause, params = manager_report_repo.dataset_scope(
        access, ReportFilters(domain=domain, dataset_id=dataset_id)
    )
    stored = (
        await db.execute(
            text(
                "SELECT DISTINCT m.entity,m.metric FROM gold.current_metrics m"
                " JOIN app.dataset d ON d.dataset_id=m.dataset_id AND d.domain=m.domain WHERE "
                + clause
            ),
            params,
        )
    ).all()
    known = {(topic.entity, topic.metric) for _, topic in PUBLISHED[domain].values()}
    # Diagnostic metadata remains on the server. No field values or personal data are logged.
    missing = set(stored) - known
    if missing:
        import logging

        logging.getLogger(__name__).debug(
            "Unmapped Manager metrics for %s: %s", domain, sorted(missing)
        )
    return {
        code: report
        for code, (report, topic) in PUBLISHED[domain].items()
        if (topic.entity, topic.metric) in stored
    }


async def published_rows(db, access, domain, report, filters, offset, limit):
    from sqlalchemy import text

    from app.modules.manager.report_registry import DEGREES, PUBLISHED, STATUS
    from app.modules.manager.schemas import ReportFilters

    topic = PUBLISHED[domain][report.view][1]
    clause, params = manager_report_repo.dataset_scope(
        access, ReportFilters(domain=domain, dataset_id=filters.dataset_id)
    )
    params.update(entity=topic.entity, metric=topic.metric)
    if filters.start:
        clause += " AND m.finished_at>=:from_date"
        params["from_date"] = local_boundary(filters.start)
    if filters.end:
        clause += " AND m.finished_at<:before_date"
        params["before_date"] = local_boundary(filters.end, through=True)
    metrics = (
        await db.execute(
            text(
                "SELECT m.value,m.dimensions,m.finished_at,d.dataset_name,origin.ingestion_job_id"
                " FROM gold.current_metrics m JOIN app.dataset d ON d.dataset_id=m.dataset_id AND d.domain=m.domain"
                " LEFT JOIN LATERAL (SELECT c.ingestion_job_id FROM app.cleaning_run c"
                " WHERE c.silver_snapshot_id=m.silver_snapshot_id AND c.dataset_id=m.dataset_id"
                " AND c.ingestion_job_id IS NOT NULL ORDER BY c.started_at DESC,c.run_id DESC LIMIT 1) origin ON TRUE"
                " WHERE " + clause + " AND m.entity=:entity AND m.metric=:metric"
                " ORDER BY d.dataset_name,m.dataset_id,m.scope,m.gold_snapshot_id,m.dimensions"
            ),
            params,
        )
    ).mappings()
    data = []
    search = filters.search.strip().casefold() if filters.search else ""
    for raw in metrics:
        values = raw["dimensions"]
        value = values.get(topic.dimension) if topic.dimension else None
        if topic.dimension is None:
            if values:
                continue
            name = "Tổng số dòng"
        elif topic.dimension not in values:
            continue
        elif value is None or value == "":
            name = "Chưa ghi nhận"
        elif topic.dimension in {"employee_status", "admission_status"}:
            name = STATUS.get(str(value).upper())
        elif topic.dimension in {"academic_degree", "degree_level"}:
            name = DEGREES.get(str(value).upper())
            if name is None and any(character.isspace() for character in str(value)):
                name = str(value)
        else:
            name = str(value)
        if name is None:
            import logging

            logging.getLogger(__name__).info(
                "Unmapped Manager dimension for %s/%s", domain, report.view
            )
            continue
        if search and search not in name.casefold():
            continue
        data.append(
            {
                "name": name,
                "count": raw["value"],
                "dataset": raw["dataset_name"],
                "source": f"Lần nạp {raw['ingestion_job_id']}" if raw["ingestion_job_id"] else None,
                "updated_at": raw["finished_at"],
            }
        )
    return data[offset : offset + limit], len(data)
