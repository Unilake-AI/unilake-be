"""Read only verified, job-bound artifacts. No current business tables are consulted."""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
from io import BytesIO, TextIOWrapper
from pathlib import Path
from threading import BoundedSemaphore
from time import monotonic
from typing import TYPE_CHECKING
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import pyarrow as pa
import pyarrow.parquet as pq
from minio.error import MinioException, S3Error
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool
from urllib3.exceptions import HTTPError

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.contracts.business_imports import (
    ImportOptions,
    contract_for,
    resolve,
    selected_configuration,
)
from app.modules.ingestion.mapping_engine import normalized_name
from app.modules.ingestion.services.input_validator import (
    InputValidationError,
    check_excel_size,
    csv_records,
)
from app.modules.ingestion.validation import CSVOptions
from app.modules.pipeline.repositories.silver_storage import MinioSilverStore, ObjectRef
from app.modules.pipeline.services.cleaning_report import issue_level
from app.providers import silver_writer_client
from app.repositories.staff_file_repo import artifact_job, open_bronze
from app.shared.quality_policy import row_locator

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


async def processing_evidence(db: AsyncSession, job, domain):
    bronze = job.bronze_output or {}
    query = text("""
        SELECT c.run_id,c.cleaning_status,c.publication_status,c.report_ref,c.records_read,
               c.records_passed,c.records_collapsed,c.records_quarantined,
               a.status AS automatic_status,
               CASE WHEN c.run_id IS NULL THEN a.result->'publication'->>'snapshot_id'
                    WHEN c.publication_status IN ('PUBLISHED','PUBLISHED_WITH_QUARANTINE')
                    THEN c.silver_snapshot_id END AS snapshot_id,
               g.scope, g.silver_manifest_ref
        FROM (SELECT 1) anchor
        LEFT JOIN LATERAL (
            SELECT * FROM app.cleaning_run
            WHERE ingestion_job_id=:job AND dataset_id=:dataset AND domain=:domain
              AND bronze_version=:version
            ORDER BY started_at DESC, run_id DESC LIMIT 1
        ) c ON true
        LEFT JOIN LATERAL (
            SELECT status,result FROM app.auto_pipeline_job
            WHERE ingestion_job_id=:job AND dataset_id=:dataset
            ORDER BY created_at DESC,job_id DESC LIMIT 1
        ) a ON true
        LEFT JOIN LATERAL (
            SELECT scope,silver_manifest_ref FROM app.gold_job
            WHERE dataset_id=:dataset AND domain=:domain
              AND silver_snapshot_id=CASE WHEN c.run_id IS NULL
                   THEN a.result->'publication'->>'snapshot_id' ELSE c.silver_snapshot_id END
            ORDER BY created_at DESC,job_id DESC LIMIT 1
        ) g ON true
    """)
    params = {
        "job": job.ingestion_job_id,
        "dataset": job.dataset_id,
        "domain": domain,
        "version": bronze.get("version_id"),
    }
    evidence = dict((await db.execute(query, params)).mappings().one())
    if isinstance(evidence["silver_manifest_ref"], str):
        evidence["silver_manifest_ref"] = json.loads(evidence["silver_manifest_ref"])
    return evidence


# Preview scans, including filtered totals, have separate limits from upload.
MAX_BYTES = 16 * 1024 * 1024
MAX_EXPANDED_BYTES = 64 * 1024 * 1024
MAX_ROWS = 50_000
MAX_COLUMNS = 128
MAX_CELLS = 1_000_000
MAX_CELL_CHARS = 2048
MAX_RESPONSE_CHARS = 1_000_000
MAX_SHEETS = 64
preview_budget = BoundedSemaphore(2)
PRIVATE_FIELDS = {
    "full_name",
    "national_id",
    "phone",
    "email",
    "date_of_birth",
    "gender",
    "address",
    "province",
    "high_school_name",
}
ISSUE_CODES = {
    "IMPORT_VALUE_NORMALIZED": "Giá trị đã được chuẩn hóa theo quy tắc nhập liệu.",
    "EXACT_DUPLICATE_COLLAPSED": "Dòng trùng khớp đã được gộp vào dòng liên quan.",
    "IMPORT_VALUE_INVALID": "Giá trị chưa thuộc danh mục hợp lệ.",
    "IMPORT_VALUE_REQUIRED": "Thiếu giá trị bắt buộc.",
    "IMPORT_VALUE_OUT_OF_RANGE": "Giá trị ngoài phạm vi cho phép.",
}


def too_large():
    return AppException("Tệp vượt giới hạn xem trước.", code="STAFF_PREVIEW_LIMIT", status_code=413)


def unavailable():
    return AppException(
        "Không thể đọc bằng chứng xử lý.", code="STAFF_PREVIEW_UNAVAILABLE", status_code=503
    )


def missing_artifact():
    return AppException(
        "Không tìm thấy phiên bản tệp đã lưu.", code="STAFF_ARTIFACT_NOT_FOUND", status_code=404
    )


def inconsistent():
    return AppException(
        "Bằng chứng không khớp phiên bản của lần nạp.",
        code="STAFF_FILE_VERSION_MISMATCH",
        status_code=409,
    )


def pagination(filters, total):
    offset, size = filters.window
    return {
        "page": offset // size + 1,
        "page_size": size,
        "offset": offset,
        "total_rows": total,
        "total_pages": (total + size - 1) // size,
    }


def workbook_source(data, options, sheet_name):
    check_excel_size(data, MAX_EXPANDED_BYTES)
    workbook = load_workbook(data, read_only=True, data_only=False, keep_links=False)
    with closing(workbook):
        if len(workbook.sheetnames) > MAX_SHEETS:
            raise too_large()
        selected = options.get("sheet_names") or [options.get("sheet_name")]
        selected = [name for name in selected if name in workbook.sheetnames]
        header_row = int(options.get("skip_rows", 0)) + int(options.get("header_row", 1))
        if not 1 <= header_row <= MAX_ROWS:
            raise too_large()
        sheets = [
            {
                "name": sheet.title,
                "visibility": sheet.sheet_state,
                "kind": "DATA"
                if sheet.title in selected
                else (
                    "INSTRUCTIONS"
                    if sheet.title in options.get("instruction_sheets", ())
                    else "SKIPPED"
                    if selected or sheet.title in options.get("skipped_sheets", ())
                    else "UNKNOWN"
                ),
                "header_row": header_row if sheet.title in selected else None,
            }
            for sheet in workbook.worksheets
        ]
        name = sheet_name or (selected or workbook.sheetnames)[0]
        if name not in workbook.sheetnames:
            raise AppException(
                "Không tìm thấy trang tính.", code="STAFF_SHEET_NOT_FOUND", status_code=404
            )
        worksheet = workbook[name]
        worksheet.reset_dimensions()
        with closing(worksheet.iter_rows()) as iterator:
            # For unclassified sheets, do not guess a business header or expose free-form cells.
            header_at = header_row if name in selected else 0
            for _ in range(max(0, header_at - 1)):
                check_width(next(iterator, ()))
            headers = (
                [
                    cell.value if cell.data_type not in {"f", "e"} else None
                    for cell in check_width(next(iterator, ()))
                ]
                if header_at
                else []
            )

            def rows():
                for row_number, row in enumerate(iterator, header_at + 1):
                    cells = check_width(row)
                    yield (
                        row_number,
                        [cell.value for cell in cells],
                        {i for i, cell in enumerate(cells) if cell.data_type in {"f", "e"}},
                    )

            yield name, sheets, headers, rows()


def check_width(row):
    if len(row) > MAX_COLUMNS:
        raise too_large()
    return row


def csv_source(data, options, sheet_name):
    name = "CSV"
    if sheet_name not in (None, name):
        raise AppException(
            "Không tìm thấy trang tính.", code="STAFF_SHEET_NOT_FOUND", status_code=404
        )
    parser = CSVOptions.model_validate(
        {
            "kind": "CSV",
            **{key: value for key, value in options.items() if key in CSVOptions.model_fields},
        }
    )
    if parser.skip_rows > MAX_ROWS:
        raise too_large()
    with TextIOWrapper(data, encoding=parser.encoding, newline="") as stream:
        reader = csv_records(stream, parser, lambda: None)
        header_at = reader.line_num + 1 if parser.has_header else None
        headers = (
            list(check_width(next(reader, ())))
            if parser.has_header
            else list(parser.positional_columns)
        )

        def rows():
            # csv.reader.line_num is physical; capture the first line of multiline records.
            while True:
                start = reader.line_num + 1
                row = next(reader, None)
                if row is None:
                    break
                yield start, check_width(row), set()

        yield name, [{"name": name, "kind": "DATA", "header_row": header_at}], headers, rows()


def contract_binding(job, domain):
    raw = job.upload_input or {}
    if not raw.get("business_import"):
        return None, None
    options = ImportOptions.model_validate(raw["business_import"])
    return contract_for(options, domain), options


def staff_fields(contract):
    return {
        field.name: (field.aliases[0] if field.aliases else field.name)
        for field in (contract.fields if contract else ())
        if not field.private
        and field.name not in PRIVATE_FIELDS
        and not field.name.startswith("_")
        and not field.name.endswith("_id")
    }


def permitted_columns(job, domain, headers):
    contract, options = contract_binding(job, domain)
    if not contract:
        return set()
    names = [str(value).strip() if value is not None else "" for value in headers]
    config = selected_configuration((job.upload_input or {}).get("import_mapping_revision"), names)
    mapping = resolve(contract, names, options, config).mapping
    private_aliases = {
        normalized_name(alias)
        for field in contract.fields
        if field.private or field.name in PRIVATE_FIELDS
        for alias in (field.name, *field.aliases, *field.input_aliases, *field.header_v2_aliases)
    }
    safe_names = {mapping.get(field) for field in staff_fields(contract)}
    return {
        i
        for i, name in enumerate(names)
        if name in safe_names
        and names.count(name) == 1
        and normalized_name(name) not in private_aliases
    }


def source_payload(job, domain, filters, data):
    filename = job.upload_input["filename"]
    options = (job.bronze_output or {}).get("parser_options") or {}
    suffix = Path(filename).suffix.lower()
    if suffix not in {".xlsx", ".xlsm", ".csv"}:
        raise AppException(
            "Định dạng tệp chưa hỗ trợ xem trước.", code="STAFF_PREVIEW_FORMAT", status_code=415
        )
    reader = csv_source if suffix == ".csv" else workbook_source
    start, size = filters.window
    term = (filters.search or "").strip().casefold()
    deadline = monotonic() + 10
    result = []
    total = 0
    cells = 0
    response_chars = 0
    with closing(reader(BytesIO(data), options, filters.sheet)) as source:
        name, sheets, header, rows = next(source)
        allowed = permitted_columns(job, domain, header) if header else set()
        width = len(header)
        for row_number, row, unsafe in rows:
            cells += len(row)
            if row_number > MAX_ROWS or cells > MAX_CELLS or monotonic() > deadline:
                raise too_large()
            width = max(width, len(row))
            if not any(value is not None and value != "" for value in row):
                continue
            visible = [
                value if i in allowed and i not in unsafe else None for i, value in enumerate(row)
            ]
            visible_lengths = [len(str(value)) for value in visible if value is not None]
            if max(visible_lengths, default=0) > MAX_CELL_CHARS:
                raise too_large()
            if term and not any(
                term in str(value).casefold() for value in visible if value is not None
            ):
                continue
            total += 1
            if start < total <= start + size:
                response_chars += sum(visible_lengths)
                if response_chars > MAX_RESPONSE_CHARS:
                    raise too_large()
                result.append(
                    {
                        "row_number": row_number,
                        "values": visible,
                        "redacted_columns": [
                            i + 1 for i in range(len(row)) if i not in allowed or i in unsafe
                        ],
                    }
                )
    # Only column names of the import sheet are schema. Other cells can be free-form private data.
    columns = [
        {
            "index": i + 1,
            "name": str(header[i]) if i < len(header) and header[i] is not None else None,
            "redacted": i not in allowed,
        }
        for i in range(width)
    ]
    return {
        "filename": filename,
        "sheet": name,
        "sheets": sheets,
        "columns": columns,
        "rows": result,
        "pagination": pagination(filters, total),
    }


def bronze_bytes(job):
    bronze = job.bronze_output or {}
    size = bronze.get("size_bytes")
    if not isinstance(size, int) or not bronze.get("sha256"):
        raise missing_artifact()
    if not 0 <= size <= MAX_BYTES:
        raise too_large()
    obj = open_bronze(bronze, timeout=10)
    try:
        data = obj.read(size + 1)
    finally:
        obj.close()
        obj.release_conn()
    if len(data) != size or sha256(data).hexdigest() != bronze["sha256"]:
        raise inconsistent()
    return data


def source_preview(job, domain, filters):
    return source_payload(job, domain, filters, bronze_bytes(job))


def location(locator):
    if not isinstance(locator, str):
        return None
    for pattern in (r"sheet:(.+):row:([1-9][0-9]*)", r"(?:line|row):([1-9][0-9]*)"):
        match = re.fullmatch(pattern, locator)
        if match:
            return {
                "sheet": match[1] if len(match.groups()) == 2 else None,
                "row_number": int(match.groups()[-1]),
            }
    if match := re.fullmatch(r"record:([1-9][0-9]*)", locator):
        return {"sheet": None, "row_number": None, "record_number": int(match[1])}
    return None


def issue_payload(issue, labels, values=None):
    code = issue.get("code") or "QUALITY_RULE_UNKNOWN"
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}", str(code)):
        code = "QUALITY_RULE_UNKNOWN"
    field = issue.get("target_field") or issue.get("field")
    field = field if isinstance(field, str) and field in labels else None
    level = issue_level(issue)
    rule = issue.get("rule_id")
    if not isinstance(rule, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", rule):
        rule = None
    normalized = issue.get("disposition") == "NORMALIZED"
    return {
        "code": code,
        "level": {"error": "ERROR", "warning": "WARNING", "information": "INFO"}[level],
        "reason": ISSUE_CODES.get(
            code,
            {
                "error": "Dòng có lỗi cần rà soát.",
                "warning": "Dòng có cảnh báo kiểm tra.",
                "information": "Có ghi nhận trong báo cáo xử lý.",
            }[level],
        ),
        "field": field,
        "label": labels.get(field),
        "rule": rule,
        "after": values.get(field) if values and normalized and field else None,
        "related_source": location(issue.get("related_locator")),
    }


def bounded_object(store, raw, budget):
    ref = ObjectRef(**raw)
    if ref.size < 0 or ref.size > budget:
        raise too_large()
    return store.get(ref, bounded=True)


def snapshot_rows(store, job, domain, evidence, contract, labels):
    if not evidence["snapshot_id"] or not evidence["silver_manifest_ref"] or not contract:
        return None
    manifest = json.loads(bounded_object(store, evidence["silver_manifest_ref"], MAX_BYTES))
    if (
        manifest.get("format") != "unilake-silver-v1"
        or manifest.get("mode") != "production"
        or manifest.get("scope") != evidence["scope"]
        or manifest.get("snapshot_id") != evidence["snapshot_id"]
    ):
        raise inconsistent()
    artifact = manifest["entities"].get(contract.entity)
    if artifact is None:
        return None
    bronze = job.bronze_output or {}
    bindings = {}
    for batch in artifact["lineage"]:
        provenance = batch.get("provenance") or {}
        if str(provenance.get("ingestion_job_id")) != str(job.ingestion_job_id):
            continue
        if (
            str(provenance.get("dataset_id")) != str(job.dataset_id)
            or str(provenance.get("data_source_id")) != str(job.data_source_id)
            or provenance.get("object_version_id") != bronze.get("version_id")
            or provenance.get("content_sha256") != bronze.get("sha256")
            or provenance.get("source_ref") != bronze.get("uri")
            or batch.get("key", {}).get("domain_id") != domain
        ):
            raise inconsistent()
        for row in batch["record_locators"]:
            if row["source_record_id"] in bindings:
                raise inconsistent()
            bindings[row["source_record_id"]] = row["locator"]
    if not bindings:
        return None
    if artifact["rows"] > MAX_ROWS or len(bindings) > MAX_ROWS:
        raise too_large()
    data = bounded_object(store, artifact.get("business_object") or artifact["object"], MAX_BYTES)
    parquet = pq.ParquetFile(BytesIO(data))
    if parquet.metadata.num_rows != artifact["rows"]:
        raise inconsistent()
    # Refuse oversized decompressed Parquet before materialization.
    if (
        sum(
            parquet.metadata.row_group(i).total_byte_size
            for i in range(parquet.metadata.num_row_groups)
        )
        > MAX_EXPANDED_BYTES
    ):
        raise too_large()
    cols = set(parquet.schema_arrow.names)
    fields = list(cols.intersection(labels))
    if "_business_import_row" in cols:
        fields.append("_business_import_row")
    result = {}
    for group in parquet.iter_batches(batch_size=256, columns=["_source_record_id", *fields]):
        for row in group.to_pylist():
            record_id = row.pop("_source_record_id")
            if record_id not in bindings:
                continue
            locator = bindings.pop(record_id)
            if not location(locator) or locator in result:
                raise inconsistent()
            operational = row.pop("_business_import_row", None)
            if operational is not None:
                payload = json.loads(operational)
                if payload["locator"] != locator or payload.get("domain") != domain:
                    raise inconsistent()
                row = payload["values"]
            result[locator] = {name: row[name] for name in labels if name in row}
    if bindings:
        raise inconsistent()
    return result


def processing_state(job_status, evidence, records, report):
    if evidence["publication_status"] in {"EMPTY", "SKIPPED"} and evidence.get("records_read") == 0:
        return "NO_DATA"
    if records is not None or report is not None:
        if records is None and evidence.get("records_passed"):
            return "EVIDENCE_UNAVAILABLE"
        return "AVAILABLE"
    states = {job_status, evidence["cleaning_status"], evidence["automatic_status"]}
    if states.intersection({"FAILED", "REJECTED", "CANCELED", "CANCELLED"}):
        return "FAILED"
    if evidence["publication_status"] in {"EMPTY", "SKIPPED"}:
        return "NO_DATA"
    if evidence["snapshot_id"] or evidence["cleaning_status"] == "COMPLETED":
        return "EVIDENCE_UNAVAILABLE"
    if states.intersection({"QUEUED", "RUNNING", "PENDING", "RETRY_WAIT"}):
        return "PROCESSING"
    return "NOT_PROCESSED"


def include_before_values(job, domain, page_rows, by_row):
    """Pair a report field and a verified Silver row with its exact Bronze cell."""
    wanted = defaultdict(lambda: defaultdict(list))
    for row in page_rows:
        source = row["source"]
        if row["status"] != "NORMALIZED" or not source["sheet"]:
            continue
        locator = f"sheet:{source['sheet']}:row:{source['row_number']}"
        for original, public in zip(by_row[locator], row["issues"], strict=True):
            if (
                original.get("code") == "IMPORT_VALUE_NORMALIZED"
                and isinstance(original.get("column"), str)
                and public["field"]
                and public["after"] is not None
            ):
                wanted[source["sheet"]][source["row_number"]].append((original["column"], public))
    if not wanted:
        return
    try:
        data = bronze_bytes(job)
        options = (job.bronze_output or {}).get("parser_options") or {}
        deadline = monotonic() + 5
        cells = 0
        for sheet, targets in wanted.items():
            with closing(workbook_source(BytesIO(data), options, sheet)) as source:
                _, _, header, rows = next(source)
                allowed = permitted_columns(job, domain, header)
                positions = {str(header[i]).strip(): i for i in allowed}
                last_row = max(targets)
                for number, values, unsafe in rows:
                    cells += len(values)
                    if (
                        number > last_row
                        or number > MAX_ROWS
                        or cells > MAX_CELLS
                        or monotonic() > deadline
                    ):
                        break
                    for column, issue in targets.get(number, ()):
                        index = positions.get(column)
                        if index is not None and index < len(values) and index not in unsafe:
                            value = values[index]
                            if len(str(value)) <= MAX_CELL_CHARS:
                                issue["before"] = value
    except (
        AppException,
        InputValidationError,
        BadZipFile,
        InvalidFileException,
        ParseError,
        OSError,
        HTTPError,
    ):
        # Bronze may have expired while the verified Silver and report remain available.
        return


def normalized_preview(job, domain, evidence, filters):
    contract, _ = contract_binding(job, domain)
    labels = staff_fields(contract)
    storage = (
        MinioSilverStore(silver_writer_client(), settings.minio_bucket_silver)
        if (evidence["report_ref"] or evidence["silver_manifest_ref"])
        else None
    )
    report = None
    if evidence["report_ref"]:
        report = json.loads(bounded_object(storage, evidence["report_ref"], MAX_BYTES))
        if (
            report.get("run_id") != evidence["run_id"]
            or str(report.get("ingestion_job_id")) != str(job.ingestion_job_id)
            or report.get("domain") != domain
        ):
            raise inconsistent()
    records = snapshot_rows(storage, job, domain, evidence, contract, labels)
    by_row = defaultdict(list)
    summary_issues = []
    for issue in (report or {}).get("issues", []):
        locator = row_locator(issue)
        if location(locator):
            by_row[locator].append(issue)
        elif locator is None and len(summary_issues) < 100:
            summary_issues.append(issue_payload(issue, labels))
    rows = []
    for locator in dict.fromkeys([*(records or {}), *by_row]):
        values = (records or {}).get(locator, {})
        issues = by_row.get(locator, [])
        dispositions = {item.get("disposition") for item in issues}
        if "QUARANTINED" in dispositions:
            status = "NEEDS_CORRECTION"
        elif "COLLAPSED" in dispositions:
            status = "MERGED"
        elif records is not None and locator in records:
            status = "NORMALIZED" if "NORMALIZED" in dispositions else "VALID"
        else:
            continue
        if filters.status and filters.status != status:
            continue
        source = location(locator)
        public_issues = [issue_payload(issue, labels, values) for issue in issues]
        term = (filters.search or "").strip().casefold()
        if term and not any(
            term in str(value).casefold()
            for value in (
                *values.values(),
                source["sheet"],
                source["row_number"],
                source.get("record_number"),
                *(issue["reason"] for issue in public_issues),
            )
            if value is not None
        ):
            continue
        rows.append({"status": status, "source": source, "values": values, "issues": public_issues})
    rows.sort(
        key=lambda row: (
            row["source"]["sheet"] or "",
            row["source"]["row_number"] or row["source"].get("record_number") or 0,
        )
    )
    offset, size = filters.window
    page_rows = rows[offset : offset + size]
    include_before_values(job, domain, page_rows, by_row)
    if (
        sum(len(json.dumps(row, ensure_ascii=False, default=str)) for row in page_rows)
        > MAX_RESPONSE_CHARS
    ):
        raise too_large()
    return {
        "filename": job.upload_input["filename"],
        "state": processing_state(job.status, evidence, records, report),
        "records_available": records is not None,
        "report_available": report is not None,
        "valid_rows": evidence["records_passed"],
        "merged_rows": evidence["records_collapsed"],
        "rows_to_fix": evidence["records_quarantined"],
        "columns": [{"field": field, "label": label} for field, label in labels.items()],
        "rows": page_rows,
        "issues": summary_issues,
        "pagination": pagination(filters, len(rows)),
    }


def read_preview(reader, *args):
    if not preview_budget.acquire(blocking=False):
        raise AppException(
            "Đang có nhiều yêu cầu xem trước.", code="STAFF_PREVIEW_BUSY", status_code=503
        )
    try:
        return reader(*args)
    except S3Error as exc:
        if exc.code in {"NoSuchKey", "NoSuchVersion", "NoSuchBucket"}:
            raise missing_artifact() from exc
        raise unavailable() from exc
    except InputValidationError as exc:
        if exc.code == "RESOURCE_LIMIT_EXCEEDED":
            raise too_large() from exc
        raise unavailable() from exc
    except (BadZipFile, InvalidFileException, ParseError, UnicodeError, csv.Error) as exc:
        raise AppException(
            "Không đọc được cấu trúc tệp nguồn.", code="STAFF_PREVIEW_PARSE_ERROR", status_code=422
        ) from exc
    except (MinioException, HTTPError, OSError, pa.ArrowException) as exc:
        raise unavailable() from exc
    except (TypeError, ValueError, LookupError) as exc:
        raise inconsistent() from exc
    finally:
        preview_budget.release()


async def preview_source(db, user, domain, job_id, filters):
    job = await artifact_job(db, user, domain, job_id)
    return await run_in_threadpool(read_preview, source_preview, job, domain, filters)


async def preview_normalized(db, user, domain, job_id, filters):
    job = await artifact_job(db, user, domain, job_id)
    evidence = await processing_evidence(db, job, domain)
    return await run_in_threadpool(read_preview, normalized_preview, job, domain, evidence, filters)
