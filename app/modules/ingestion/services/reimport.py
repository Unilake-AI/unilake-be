"""Restage a verified Bronze version as a new, independently auditable import."""

from __future__ import annotations

import hashlib
import json
import re
from tempfile import TemporaryFile
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from fastapi import UploadFile
from minio.error import MinioException
from urllib3.exceptions import HTTPError

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.services.access import ingestion_read_domains
from app.modules.ingestion.services.uploads import supported_parser_options, upload_file
from app.providers import bronze_reader_client
from app.repositories.ingestion_repo import UPLOAD_JOB_TYPE, IngestionRepository
from app.shared.async_io import run_io

if TYPE_CHECKING:
    from typing import Any, BinaryIO

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.ingestion.business_imports import ImportOptions
    from app.modules.ingestion.schemas import IngestionJobRead


def invalid_bronze() -> AppException:
    return AppException(
        "Cần bản Bronze nguyên gốc có phiên bản và checksum đã xác minh.",
        code="IMPORT_REPLAY_BRONZE_INVALID",
        status_code=422,
    )


def download_bronze(output: dict[str, Any], target: BinaryIO) -> None:
    uri = urlsplit(output["uri"])
    version = output["version_id"]
    deadline = monotonic() + settings.upload_timeout_seconds
    response = bronze_reader_client().get_object(
        uri.netloc, uri.path.lstrip("/"), version_id=version
    )
    try:
        size = 0
        digest = hashlib.sha256()
        if response.headers.get("x-amz-version-id") != version:
            raise invalid_bronze()
        for chunk in response.stream(1024 * 1024):
            size += len(chunk)
            if size > output["size_bytes"] or monotonic() > deadline:
                raise invalid_bronze()
            target.write(chunk)
            digest.update(chunk)
        if size != output["size_bytes"] or digest.hexdigest() != output["sha256"]:
            raise invalid_bronze()
        target.seek(0)
    finally:
        response.close()
        response.release_conn()


async def reimport_bronze(
    db: AsyncSession, user: dict[str, Any], job_id: int, options: ImportOptions
) -> IngestionJobRead:
    scopes = ingestion_read_domains(user)
    if scopes is not None:
        raise AppException("Cần quyền Data Admin.", code="FORBIDDEN", status_code=403)
    job = await IngestionRepository(db).get(job_id, scopes)
    output = job.output if isinstance(job.output, dict) else {}
    binding = job.upload_input or {}
    if job.status != "SUCCESS" or job.job_type != UPLOAD_JOB_TYPE or not output:
        raise invalid_bronze()
    uri = urlsplit(output.get("uri", ""))
    parts = uri.path.lstrip("/").split("/")
    version, checksum, size = (
        output.get("version_id"),
        output.get("sha256"),
        output.get("size_bytes"),
    )
    parser = output.get("parser_options")
    source_system_id = binding.get("source_system_id")
    if (
        uri.scheme != "s3"
        or uri.netloc != settings.minio_bucket_bronze
        or uri.query
        or uri.fragment
        or len(parts) != 6
        or parts[0] != binding.get("domain")
        or parts[-2:] != [f"job-{job_id}", job.source_table]
        or not isinstance(version, str)
        or version in {"", "null"}
        or not isinstance(checksum, str)
        or not re.fullmatch(r"[0-9a-f]{64}", checksum)
        or type(size) is not int
        or not 0 < size <= settings.upload_max_bytes
        or checksum != binding.get("sha256")
        or type(source_system_id) is not int
        or source_system_id <= 0
        or binding.get("dataset_id") != job.dataset_id
        or binding.get("data_source_id") != job.data_source_id
        or not isinstance(parser, dict)
    ):
        raise invalid_bronze()
    with TemporaryFile() as stream:
        try:
            await run_io(download_bronze, output, stream)
        except (MinioException, HTTPError, OSError):
            raise AppException(
                "Không đọc được phiên bản Bronze đã lưu.",
                code="IMPORT_REPLAY_BRONZE_UNAVAILABLE",
                status_code=503,
            ) from None
        return await upload_file(
            db,
            user,
            UploadFile(stream, filename=job.source_table),
            dataset_id=job.dataset_id,
            parser_options=json.dumps(supported_parser_options(parser)),
            import_options=options.model_dump_json(),
            replay_of_job_id=job_id,
            replay_source_system_id=source_system_id,
        )
