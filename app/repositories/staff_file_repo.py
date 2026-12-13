"""File inventory built from existing Bronze and ingestion lineage."""

from __future__ import annotations

from datetime import UTC
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit

from fastapi.responses import StreamingResponse
from minio.error import MinioException, S3Error
from sqlalchemy import BigInteger, String, and_, case, cast, func, or_, select, text, true
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.datasources.models import Dataset
from app.modules.ingestion.models import IngestionJob
from app.modules.staff import file_errors
from app.modules.users.models import User
from app.providers import bronze_reader_client
from app.repositories.staff_business_repo import manager_read, missing, scope
from app.repositories.workbook_key_proof import WORKBOOK_PROVIDER_RECEIPT

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

JOB = IngestionJob


async def visible_jobs(db: AsyncSession, user: dict, domain: str):
    departments = await scope(db, user, domain)
    query = (
        select(JOB, Dataset.dataset_name, User.username)
        .join(Dataset, Dataset.dataset_id == JOB.dataset_id)
        .outerjoin(User, cast(User.app_user_id, String) == JOB.requested_by)
        .where(Dataset.domain == domain, JOB.upload_input["filename"].as_string().is_not(None))
    )
    if departments is not None:
        ownership = Dataset.owner_department_id.in_(departments)
        query = query.where(
            ownership
            if manager_read(user)
            else or_(
                ownership,
                JOB.requested_by == str(user["sub"]),
            )
        )
    return query


# A file is complete only when its data was actually written to the business tables.
# This projection reads existing receipts; it does not change processing decisions.
PIPELINE = (
    text("""
    SELECT cleaning.cleaning_status,
           CASE WHEN cleaning.publication_status='NOT_STARTED'
                     AND cleaning.cleaning_status IN ('FAILED','RUNNING')
                THEN cleaning.cleaning_status
                ELSE coalesce(cleaning.publication_status, automatic.status) END AS review_status,
           gold.status AS summary_status, sync.status AS update_status,
           cleaning.records_passed AS valid_rows, cleaning.records_collapsed AS merged_rows,
           cleaning.records_quarantined AS rows_to_fix,
           CASE WHEN sync.status='SYNCED' AND jsonb_typeof(sync.result->'records_synced')='number'
                THEN (sync.result->>'records_synced')::bigint END AS synced_records,
           coalesce(sync.error_code, gold.error_code, cleaning.error_code, automatic.error_code,
                    CASE WHEN app.ingestion_job.error_message ~ '^[A-Z][A-Z0-9_]+$'
                         THEN app.ingestion_job.error_message END)
             AS processing_error
    FROM (SELECT 1) seed
    LEFT JOIN LATERAL (
        SELECT c.cleaning_status,c.publication_status,c.silver_snapshot_id,c.started_at,
               c.records_passed,c.records_collapsed,c.records_quarantined,c.error_code
        FROM app.cleaning_run c WHERE c.ingestion_job_id=app.ingestion_job.ingestion_job_id
        ORDER BY c.started_at DESC, c.run_id DESC LIMIT 1
    ) cleaning ON true
    LEFT JOIN LATERAL (
        SELECT a.status,a.created_at,a.result,a.error_code FROM app.auto_pipeline_job a
        WHERE a.ingestion_job_id=app.ingestion_job.ingestion_job_id
          AND (app.ingestion_job.upload_input->>'quality_review') IS DISTINCT FROM 'true'
        ORDER BY a.created_at DESC,a.job_id DESC LIMIT 1
    ) automatic ON true
    LEFT JOIN LATERAL (
        SELECT g.job_id,g.status,g.error_code FROM app.gold_job g
        WHERE g.silver_snapshot_id=CASE WHEN cleaning.started_at IS NOT NULL
            THEN cleaning.silver_snapshot_id ELSE automatic.result->'publication'->>'snapshot_id' END
        ORDER BY g.created_at DESC,g.job_id DESC LIMIT 1
    ) gold ON true
    LEFT JOIN app.gold_sync_job sync ON sync.gold_job_id=gold.job_id
""")
    .columns(
        cleaning_status=String,
        review_status=String,
        summary_status=String,
        update_status=String,
        valid_rows=BigInteger,
        merged_rows=BigInteger,
        rows_to_fix=BigInteger,
        synced_records=BigInteger,
        processing_error=String,
    )
    .lateral("file_pipeline")
)

P = PIPELINE.c
NEEDS_FIX = or_(
    P.rows_to_fix > 0,
    P.review_status.in_(("QUARANTINED", "PUBLISHED_WITH_QUARANTINE")),
)
HARD_FAILURE = or_(
    JOB.status.in_(("FAILED", "REJECTED", "CANCELED", "CANCELLED")),
    P.cleaning_status == "FAILED",
    P.review_status.in_(("FAILED", "CANCELED", "CANCELLED")),
    P.summary_status.in_(("FAILED", "SUPERSEDED")),
    P.update_status.in_(("FAILED", "BLOCKED", "SUPERSEDED")),
)
PROCESSING_STATUS = case(
    (HARD_FAILURE, "FAILED"),
    (
        and_(
            NEEDS_FIX,
            or_(
                P.update_status == "SYNCED",
                P.review_status.in_(("QUARANTINED", "BLOCKED", "SKIPPED")),
            ),
        ),
        "NEEDS_FIX",
    ),
    (P.review_status == "BLOCKED", "FAILED"),
    (P.update_status == "SYNCED", "COMPLETED"),
    (P.review_status.in_(("EMPTY", "SKIPPED")), "NO_DATA"),
    (
        and_(JOB.status == "SUCCESS", JOB.upload_input["bronze_only"].as_boolean().is_(True)),
        "RECEIVED",
    ),
    (
        and_(
            JOB.status == "SUCCESS",
            JOB.upload_input["quality_review"].as_boolean().is_(True),
            or_(P.review_status.is_(None), P.review_status == "NOT_STARTED"),
        ),
        "AWAITING_REVIEW",
    ),
    else_="PROCESSING",
)


def with_pipeline(query):
    return query.outerjoin(PIPELINE, true()).add_columns(
        PROCESSING_STATUS.label("processing_status"), *P
    )


def file_item(job, dataset, username, user, processing=None):
    raw = job.upload_input or {}
    bronze = job.bronze_output or {}
    parser = bronze.get("parser_options") or {}
    metadata = bronze.get("metadata") or {}
    sheets = parser.get("sheet_names") or (
        [parser["sheet_name"]] if parser.get("sheet_name") else []
    )
    return {
        "job_id": job.ingestion_job_id,
        "root_job_id": job.root_job_id or job.ingestion_job_id,
        "filename": raw["filename"],
        "dataset_id": job.dataset_id,
        "dataset": dataset,
        "import_type": job.import_type,
        "status": job.status,
        "uploader": username,
        "uploaded_at": job.created_at,
        "rows": job.rows_read,
        "size_bytes": bronze.get("size_bytes", raw.get("size_bytes")),
        "sha256": bronze.get("sha256", raw.get("sha256")),
        "bronze_version": bronze.get("version_id"),
        "batch_id": (job.workbook_batch or {}).get("batch_id"),
        "sheets": sheets,
        "sheet_count": len(sheets) if sheets else None,
        "mapping_revision": (raw.get("import_mapping_revision") or {}).get("revision"),
        "quality_policy_version": raw.get("quality_policy_version"),
        "source_type": metadata.get("source_type") or raw.get("source_type"),
        "can_download": bool(
            not manager_read(user)
            and bronze.get("version_id")
            and job.requested_by == str(user["sub"])
        ),
        **(processing if processing is not None else {}),
    }


async def page(db: AsyncSession, user: dict, domain: str, filters):
    query = await visible_jobs(db, user, domain)
    if not (filters.include_attempts and manager_read(user)):
        query = query.where(
            JOB.ingestion_job_id == func.coalesce(JOB.root_job_id, JOB.ingestion_job_id)
        )
    if filters.quality_only:
        query = query.where(
            or_(
                JOB.upload_input["quality_review"].as_boolean().is_(True),
                JOB.rows_rejected > 0,
                JOB.status.in_(("FAILED", "REJECTED")),
                text("""EXISTS (
                SELECT 1 FROM app.cleaning_run c WHERE c.ingestion_job_id=app.ingestion_job.ingestion_job_id
                AND (c.records_quarantined > 0 OR c.publication_status IN ('FAILED','BLOCKED'))
            )"""),
            )
        )
    if filters.search:
        query = query.where(
            or_(
                JOB.upload_input["filename"].as_string().icontains(filters.search, autoescape=True),
                Dataset.dataset_name.icontains(filters.search, autoescape=True),
            )
        )
    if filters.status:
        query = query.where(JOB.status == filters.status)
    if filters.uploader:
        query = query.where(User.username.icontains(filters.uploader, autoescape=True))
    if filters.uploaded_from:
        query = query.where(
            JOB.created_at >= filters.uploaded_from.astimezone(UTC).replace(tzinfo=None)
        )
    if filters.uploaded_before:
        query = query.where(
            JOB.created_at < filters.uploaded_before.astimezone(UTC).replace(tzinfo=None)
        )
    query = with_pipeline(query)
    if filters.processing_status:
        query = query.where(filters.processing_status == PROCESSING_STATUS)
    if filters.dataset_id:
        query = query.where(JOB.dataset_id == filters.dataset_id)
    sort = {
        "filename": JOB.upload_input["filename"].as_string(),
        "dataset": Dataset.dataset_name,
        "status": JOB.status,
        "processing_status": PROCESSING_STATUS,
        "uploader": User.username,
        "rows": JOB.rows_read,
    }.get(filters.sort, JOB.created_at)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.execute(
        query.order_by(
            sort.desc() if filters.descending else sort.asc(), JOB.ingestion_job_id.desc()
        )
        .limit(filters.limit)
        .offset(filters.offset)
    )
    return {
        "items": [
            file_item(
                row[0],
                row[1],
                row[2],
                user,
                {key: row._mapping[key] for key in ("processing_status", *P.keys())},
            )
            for row in rows
        ],
        "total": total,
    }


async def detail(db: AsyncSession, user: dict, domain: str, job_id: int):
    query = await visible_jobs(db, user, domain)
    row = (
        await db.execute(with_pipeline(query.where(JOB.ingestion_job_id == job_id)))
    ).one_or_none()
    if row is None:
        raise missing()
    job, dataset, username = row[:3]
    related = await db.execute(
        query.where(JOB.root_job_id == (job.root_job_id or job_id))
        .order_by(JOB.ingestion_job_id.desc())
        .limit(100)
    )
    return {
        "file": file_item(
            job,
            dataset,
            username,
            user,
            {key: row._mapping[key] for key in ("processing_status", *P.keys())},
        ),
        "jobs": [file_item(item, name, uploader, user) for item, name, uploader in related],
    }


# Đủ để gom lỗi theo loại; bảng chỉ hiện 100 dòng đầu.
ERROR_SCAN_LIMIT = 5000


async def errors(db: AsyncSession, user: dict, domain: str, job_id: int) -> dict:
    """Lỗi chi tiết của một lần nạp mà người dùng được xem."""
    query = await visible_jobs(db, user, domain)
    row = (
        await db.execute(with_pipeline(query.where(JOB.ingestion_job_id == job_id)))
    ).one_or_none()
    if row is None:
        raise missing()
    processing = row._mapping
    run = (
        (
            await db.execute(
                text("""
        SELECT c.run_id, c.records_quarantined,
               c.profile_evidence->'definition'->'field_mapping' AS field_mapping,
               a.result->'failure'->>'stage' AS stage
        FROM app.ingestion_job j
        LEFT JOIN LATERAL (
            SELECT * FROM app.cleaning_run c WHERE c.ingestion_job_id=j.ingestion_job_id
            ORDER BY c.started_at DESC, c.run_id DESC LIMIT 1
        ) c ON true
        LEFT JOIN LATERAL (
            SELECT a.result FROM app.auto_pipeline_job a WHERE a.ingestion_job_id=j.ingestion_job_id
            ORDER BY a.created_at DESC, a.job_id DESC LIMIT 1
        ) a ON true
        WHERE j.ingestion_job_id=:job
    """),
                {"job": job_id},
            )
        )
        .mappings()
        .one()
    )
    records = []
    if run["run_id"]:
        records = (
            (
                await db.execute(
                    text("""
            SELECT record_position, locator, issues FROM app.quarantine_record
            WHERE cleaning_run_id=:run ORDER BY record_position LIMIT :limit
        """),
                    {"run": run["run_id"], "limit": ERROR_SCAN_LIMIT},
                )
            )
            .mappings()
            .all()
        )
    mapping = run["field_mapping"] if isinstance(run["field_mapping"], dict) else {}
    return file_errors.build_file_errors(
        records,
        total_rows=max(int(run["records_quarantined"] or 0), len(records)),
        columns={str(k): str(v) for k, v in mapping.items()},
        failure=file_errors.explain_job_error(processing["processing_error"], run["stage"]),
    )


async def artifact_job(db: AsyncSession, user: dict, domain: str, job_id: int):
    if manager_read(user):
        raise missing()
    query = await visible_jobs(db, user, domain)
    row = (
        await db.execute(
            query.where(JOB.ingestion_job_id == job_id, JOB.requested_by == str(user["sub"]))
        )
    ).one_or_none()
    if row is None:
        raise missing()
    return row[0]


def open_bronze(bronze, *, timeout=None):
    bronze = bronze or {}
    target = urlsplit(bronze.get("uri", ""))
    version = bronze.get("version_id")
    if (
        target.scheme != "s3"
        or target.netloc != settings.minio_bucket_bronze
        or not target.path
        or version in {None, "", "null"}
    ):
        raise missing()
    try:
        client = (
            bronze_reader_client(timeout=timeout) if timeout is not None else bronze_reader_client()
        )
        obj = client.get_object(
            settings.minio_bucket_bronze,
            target.path.lstrip("/"),
            version_id=version,
        )
    except S3Error as exc:
        if timeout is not None and exc.code in {"NoSuchKey", "NoSuchVersion", "NoSuchBucket"}:
            raise AppException(
                "Không tìm thấy phiên bản tệp đã lưu.",
                code="STAFF_ARTIFACT_NOT_FOUND",
                status_code=404,
            ) from None
        raise AppException(
            "Tạm thời không thể đọc tệp nguồn.", code="STAFF_FILE_UNAVAILABLE", status_code=503
        ) from None
    except (MinioException, OSError):
        raise AppException(
            "Tạm thời không thể đọc tệp Bronze.", code="STAFF_FILE_UNAVAILABLE", status_code=503
        ) from None
    if obj.headers.get("x-amz-version-id") != version or obj.headers.get("Content-Length") != str(
        bronze.get("size_bytes")
    ):
        obj.close()
        obj.release_conn()
        raise AppException(
            "Phiên bản tệp không khớp.", code="STAFF_FILE_VERSION_MISMATCH", status_code=409
        )

    return obj


async def download(db: AsyncSession, user: dict, domain: str, job_id: int):
    job = await artifact_job(db, user, domain, job_id)
    obj = await run_in_threadpool(open_bronze, job.bronze_output)

    def stream():
        try:
            yield from obj.stream(1024 * 1024)
        finally:
            obj.close()
            obj.release_conn()

    name = quote(job.upload_input["filename"], safe="")
    return StreamingResponse(
        stream(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def batches(db: AsyncSession, user: dict, domain: str, filters):
    await scope(db, user, domain)
    query = f"""
        FROM app.workbook_batch b
        JOIN app.workbook_batch_step_state st USING(batch_id)
        JOIN app.ingestion_job j ON j.ingestion_job_id=st.job_id
        JOIN app.dataset d ON d.dataset_id=j.dataset_id
        LEFT JOIN LATERAL ({WORKBOOK_PROVIDER_RECEIPT}) receipt
          ON st.configuration->>'quality_review'='true'
        WHERE b.requested_by=:actor AND d.domain=:domain
        AND (CAST(:search AS text) IS NULL OR strpos(lower(b.source_filename), lower(:search))>0)
        GROUP BY b.batch_id
    """
    params = {
        "actor": str(user["sub"]),
        "domain": domain,
        "search": filters.search,
        "limit": filters.limit,
        "offset": filters.offset,
    }
    total = await db.scalar(
        text("SELECT count(*) FROM (SELECT b.batch_id " + query + ") b"), params
    )
    rows = await db.execute(
        text(
            "SELECT b.batch_id, b.source_filename AS filename, b.created_at AS uploaded_at, "
            "count(*) AS step_count, count(*) FILTER (WHERE coalesce(receipt.status,st.status)='SYNCED') AS synced_steps "
            + query
            + " ORDER BY b.created_at DESC, b.batch_id LIMIT :limit OFFSET :offset"
        ),
        params,
    )
    return {"items": [dict(row) for row in rows.mappings()], "total": total}
