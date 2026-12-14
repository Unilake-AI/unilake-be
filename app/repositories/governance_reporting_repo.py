"""SQL projections and recorded decisions for Data Admin reports."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, column, func, select, table, true

from app.modules.datasources.models import Dataset
from app.modules.ingestion.models import IngestionJob
from app.modules.pipeline.models import CLEANING_RUNS, DATA_QUALITY_ISSUES, QUARANTINE_RECORDS
from app.modules.pipeline.repositories.object_metadata import configuration
from app.modules.users.models import Department

LOCAL = ZoneInfo("Asia/Ho_Chi_Minh")
UTC = ZoneInfo("UTC")


async def dataset_name(db, filters):
    return await db.scalar(scope(select(D.dataset_name), filters))


D = Dataset.__table__.c
J = IngestionJob.__table__.c
R = CLEANING_RUNS.c
Q = QUARANTINE_RECORDS.c
ISSUE = DATA_QUALITY_ISSUES.c
GOLD = table(
    "gold_job",
    *(column(key) for key in ("job_id", "dataset_id", "status", "created_at", "finished_at")),
    schema="app",
)
SYNC = table("gold_sync_job", column("gold_job_id"), column("status"), schema="app")


def timestamp_bounds(query, field, filters, *, naive=False):
    for day, lower in ((filters.start, True), (filters.end, False)):
        if day is None:
            continue
        boundary = datetime.combine(day if lower else day + timedelta(days=1), time.min, LOCAL)
        if naive:
            boundary = boundary.astimezone(UTC).replace(tzinfo=None)
        query = query.where(field >= boundary if lower else field < boundary)
    return query


def scope(query, filters):
    if filters.domain:
        query = query.where(D.domain == filters.domain)
    if filters.dataset_id:
        query = query.where(D.dataset_id == filters.dataset_id)
    return query


def projections(code, filters, dialect):
    if code in {"overview", "performance"}:
        local_time = func.timezone("Asia/Ho_Chi_Minh", func.timezone("UTC", J.created_at))
        day = cast(local_time, Date) if dialect == "postgresql" else func.date(J.created_at)
        if code == "overview":
            columns = [
                day,
                func.count(),
                func.count().filter(J.status == "SUCCESS"),
                func.count().filter(J.status.in_(("FAILED", "REJECTED"))),
            ]
            conditions = [J.created_at.is_not(None)]
        else:
            elapsed = (
                func.extract("epoch", J.finished_at - J.started_at)
                if dialect == "postgresql"
                else (func.julianday(J.finished_at) - func.julianday(J.started_at)) * 86400
            )
            columns = [day, func.count(), func.round(func.avg(elapsed), 1)]
            conditions = [J.created_at.is_not(None), J.finished_at >= J.started_at]
        query = (
            select(*columns).select_from(IngestionJob).join(Dataset, D.dataset_id == J.dataset_id)
        )
        query = scope(query.where(*conditions), filters)
        return (
            timestamp_bounds(query, J.created_at, filters, naive=True)
            .group_by(day)
            .order_by(day.desc())
        )

    if code in {"publications", "synchronization", "synchronization-status"}:
        g, sync = GOLD.c, SYNC.c
        if code == "publications":
            query = (
                select(D.dataset_name, g.status, g.finished_at)
                .select_from(GOLD)
                .where(g.status == "SUCCEEDED")
            )
            when = g.finished_at
        elif code == "synchronization":
            query = select(D.dataset_name, g.status, sync.status, g.created_at).select_from(GOLD)
            query = query.outerjoin(SYNC, sync.gold_job_id == g.job_id)
            when = g.created_at
        else:
            query = (
                select(sync.status, func.count())
                .select_from(GOLD)
                .outerjoin(SYNC, sync.gold_job_id == g.job_id)
                .join(Dataset, D.dataset_id == g.dataset_id)
            )
            return (
                timestamp_bounds(scope(query, filters), g.created_at, filters)
                .group_by(sync.status)
                .order_by(func.count().desc(), sync.status)
            )
        return timestamp_bounds(
            scope(query.join(Dataset, D.dataset_id == g.dataset_id), filters), when, filters
        ).order_by(when.desc(), g.job_id)

    if code == "corrections":
        query = select(
            ISSUE.title, D.dataset_name, Department.department_name, ISSUE.status, ISSUE.created_at
        )
        query = query.select_from(DATA_QUALITY_ISSUES).join(
            Dataset, D.dataset_id == ISSUE.dataset_id
        )
        query = query.join(Department, Department.department_id == ISSUE.department_id)
        return timestamp_bounds(scope(query, filters), ISSUE.created_at, filters).order_by(
            ISSUE.created_at.desc(), ISSUE.issue_id
        )

    # Count each job's most recent completed result within the selected window.
    ranked = (
        select(
            R.run_id,
            R.ingestion_job_id,
            R.started_at,
            D.dataset_name,
            D.dataset_id,
            D.owner_department_id,
            R.records_read,
            R.records_passed,
            R.records_quarantined,
            R.records_collapsed,
            func.row_number()
            .over(partition_by=R.ingestion_job_id, order_by=(R.started_at.desc(), R.run_id.desc()))
            .label("rank"),
        )
        .select_from(CLEANING_RUNS)
        .join(Dataset, D.dataset_id == R.dataset_id)
        .where(R.cleaning_status == "COMPLETED")
    )
    ranked = timestamp_bounds(scope(ranked, filters), R.started_at, filters).cte("ranked_cleaning")
    latest = select(ranked).where(ranked.c.rank == 1).cte("latest_cleaning")
    cleaned = latest.c

    if code == "errors":
        codes = func.jsonb_array_elements_text(Q.error_codes).table_valued("code").render_derived()
        return (
            select(codes.c.code, func.count())
            .select_from(
                latest.join(QUARANTINE_RECORDS, Q.cleaning_run_id == cleaned.run_id).join(
                    codes, true()
                )
            )
            .group_by(codes.c.code)
            .order_by(func.count().desc(), codes.c.code)
        )
    if code == "quarantine":
        return (
            select(cleaned.dataset_name, J.source_table, Q.locator, cleaned.started_at)
            .select_from(latest.join(QUARANTINE_RECORDS, Q.cleaning_run_id == cleaned.run_id))
            .join(IngestionJob, J.ingestion_job_id == cleaned.ingestion_job_id)
            .order_by(cleaned.started_at.desc(), Q.record_position, Q.record_id)
        )
    columns = [
        func.sum(cleaned[key])
        for key in ("records_read", "records_passed", "records_quarantined", "records_collapsed")
    ]
    if code == "department-quality":
        name = func.coalesce(Department.department_name, "Chưa phân công phòng ban")
        return (
            select(name, *columns)
            .select_from(latest)
            .outerjoin(Department, Department.department_id == cleaned.owner_department_id)
            .group_by(cleaned.owner_department_id, Department.department_name)
            .order_by(name, cleaned.owner_department_id)
        )
    return (
        select(cleaned.dataset_name, *columns)
        .group_by(cleaned.dataset_id, cleaned.dataset_name)
        .order_by(cleaned.dataset_name, cleaned.dataset_id)
    )


def approval_rows(connection, filters):
    state = configuration(connection)
    labels = dict(connection.execute(scope(select(D.dataset_id, D.dataset_name), filters)).all())
    rows = []
    for key, approval in state["approvals"].items():
        revision = state["revisions"].get(key)
        if revision is None:
            continue
        label = labels.get(revision["definition"].get("dataset_id"))
        if label is None:
            continue
        for field, caption in (
            ("approved_at", "Đã duyệt"),
            ("revoked_at", "Đã thu hồi quyết định"),
        ):
            value = approval.get(field)
            if value is None:
                continue
            moment = (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(LOCAL)
            if filters.start and moment.date() < filters.start:
                continue
            if filters.end and moment.date() > filters.end:
                continue
            rows.append([label, revision["revision"], caption, moment])
    return sorted(rows, key=lambda row: row[3], reverse=True)
