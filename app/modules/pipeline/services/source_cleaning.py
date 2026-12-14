"""Làm sạch và lưu dữ liệu Bronze vào Silver theo cấu hình của nguồn thực tế."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from contextlib import suppress
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.contracts import MappingBinding
from app.modules.ingestion.contracts.readers import (
    ReadRequest,
    ReadResult,
    SourceReaderFactory,
    read_file_snapshot,
    reader_to_batch,
)
from app.modules.pipeline.cleaning.format_validation import (
    SourceFormatOptions,
    build_format_profile,
)
from app.modules.pipeline.cleaning.missing_values import MissingValueProfile, MissingValueRule
from app.modules.pipeline.cleaning.partial_safety import partial_key_evidence
from app.modules.pipeline.cleaning.pipeline import (
    CleaningPipeline,
    CleaningTask,
)
from app.modules.pipeline.cleaning.quarantine import (
    collect_standardization_issues,
    quarantine_source,
    save_quarantine_records,
)
from app.modules.pipeline.repositories.auto_pipeline import AutoPipelineRepository
from app.modules.pipeline.repositories.cleaning_runs import CleaningRunRepository
from app.modules.pipeline.repositories.identity import CrosswalkRepository
from app.modules.pipeline.repositories.silver import SilverRepository
from app.modules.pipeline.repositories.silver_storage import MinioSilverStore, SilverError, checksum
from app.modules.pipeline.services.source_profiles import SourceProfile, _tuples
from app.modules.pipeline.silver.lineage import record_pipeline_lineage_sync
from app.modules.pipeline.silver.pipeline import NormalizationTask, SilverPipeline
from app.modules.pipeline.silver.publication import SilverPublicationService
from app.modules.pipeline.standardization.duckdb_engine import DuckDBStandardizationEngine
from app.providers import silver_writer_client, source_reader_client
from app.repositories.silver_governance_repo import (
    approval_required,
    approved_evidence,
    recheck_approvals,
    reject,
)
from app.repositories.silver_profile_repo import load_source_profile
from app.repositories.upload_auto_return_repo import auto_return_quarantine
from app.shared.quality_policy import QUALITY_POLICY_VERSION, build_quality_evidence

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine

    from app.modules.pipeline.standardization.identity_standardization import (
        IdentityResult,
        IdentityStandardizationService,
    )
    from app.modules.pipeline.standardization.schema_mapping import SchemaMappingService

logger = logging.getLogger(__name__)


# Nạp thường: có dòng lỗi nghiệp vụ bị cách ly ở Silver nên giữ cả tệp, chưa công bố.
BUSINESS_ROWS_QUARANTINED = "BUSINESS_ROWS_QUARANTINED"


def _job_context(
    engine: Any, ingestion_job_id: int, *, bronze_diagnostics: bool = False
) -> dict[str, Any]:
    with engine.begin() as connection:
        row = (
            connection.execute(
                text("""
                SELECT j.ingestion_job_id,j.status,j.job_type,j.output,j.source_table,j.created_at,
                       j.rows_read,j.data_source_id,j.dataset_id,j.root_job_id,j.upload_input,
                       ds.source_type,
                       ds.configuration,ds.location,s.source_system_id,s.source_code,
                       d.domain,d.dataset_code,d.source_system_id AS dataset_source_id,
                       l.layer_code, ds.is_active AS source_active,
                       s.is_active AS system_active, d.status AS dataset_status
                FROM app.ingestion_job j
                JOIN app.data_source ds ON ds.data_source_id=j.data_source_id
                JOIN app.source_system s ON s.source_system_id=ds.source_system_id
                JOIN app.dataset d ON d.dataset_id=j.dataset_id
                JOIN app.data_layer l ON l.data_layer_id=j.target_layer_id
                WHERE j.ingestion_job_id=:job_id
                """),
                {"job_id": ingestion_job_id},
            )
            .mappings()
            .first()
        )
    if row is None:
        raise LookupError("INGESTION_JOB_NOT_FOUND")
    context = dict(row)
    if (
        not context["source_active"]
        or not context["system_active"]
        or context["dataset_status"] != "ACTIVE"
    ):
        raise ValueError("SOURCE_OR_DATASET_INACTIVE")
    output = context["output"]
    if isinstance(output, dict) and output.get("reused_bronze"):
        parts = urlsplit(output.get("uri", "")).path.lstrip("/").split("/")
        match = re.fullmatch(r"job-([1-9][0-9]*)", parts[4]) if len(parts) == 6 else None
        if match is None:
            raise ValueError("BRONZE_REUSE_ORIGIN_REQUIRED")
        with engine.begin() as connection:
            original = (
                connection.execute(
                    text("""
                    SELECT ingestion_job_id,root_job_id,job_type,data_source_id,dataset_id,
                           source_table,upload_input,bronze_output
                    FROM app.ingestion_job WHERE ingestion_job_id=:job_id
                    """),
                    {"job_id": int(match.group(1))},
                )
                .mappings()
                .first()
            )
        context["bronze_ingestion_job_id"] = _validate_reused_bronze(
            context, dict(original) if original is not None else None
        )
    _validate_job_context(context, bronze_diagnostics=bronze_diagnostics)
    return context


def _validate_reused_bronze(context: dict[str, Any], original: dict[str, Any] | None) -> int:
    """Chỉ nhận lại file từ một lần chạy cùng chuỗi, cùng bộ dữ liệu và cùng file đầu vào."""
    if (
        original is None
        or context["job_type"] != "UPLOAD_V1"
        or original["job_type"] != "UPLOAD_V1"
        or (original["root_job_id"] or original["ingestion_job_id"])
        != (context["root_job_id"] or context["ingestion_job_id"])
        or any(
            original[field] != context[field]
            for field in ("data_source_id", "dataset_id", "source_table", "upload_input")
        )
        or not isinstance(original["upload_input"], dict)
        or not isinstance(original["bronze_output"], dict)
        or any(
            original["bronze_output"].get(field) != context["output"].get(field)
            for field in ("uri", "version_id", "sha256", "size_bytes", "source_version_id")
        )
    ):
        raise ValueError("BRONZE_REUSE_ORIGIN_MISMATCH")
    return int(original["ingestion_job_id"])


def _validate_job_context(context: dict[str, Any], *, bronze_diagnostics: bool = False) -> None:
    if context["status"] != "SUCCESS" or context["job_type"] not in {"EXECUTION_V1", "UPLOAD_V1"}:
        raise ValueError("SUCCESSFUL_BRONZE_JOB_REQUIRED")
    bronze_only = (context.get("upload_input") or {}).get("bronze_only") is True
    if bronze_only != bronze_diagnostics:
        raise ValueError("IMPORT_BRONZE_ONLY" if bronze_only else "BRONZE_ONLY_JOB_REQUIRED")
    domain = context["domain"]
    if (
        context["dataset_source_id"] != context["source_system_id"]
        or context["layer_code"] != "BRONZE"
    ):
        raise ValueError("BRONZE_DATASET_SOURCE_MISMATCH")
    if context["source_type"] not in {"CSV", "EXCEL"}:
        raise ValueError("UNSUPPORTED_BRONZE_FILE_TYPE")
    source_table = context["source_table"]
    extensions = (".xlsx", ".xlsm") if context["source_type"] == "EXCEL" else (".csv",)
    if not isinstance(source_table, str) or not source_table.lower().endswith(extensions):
        raise ValueError("BRONZE_SOURCE_FILE_TYPE_MISMATCH")
    # File thuộc lần nạp này hoặc lần trước đã được đối chiếu trong cùng chuỗi chạy lại.
    output = context["output"]
    if not isinstance(output, dict):
        raise ValueError("BRONZE_JOB_OUTPUT_REQUIRED")
    uri = urlsplit(output.get("uri", ""))
    object_parts = uri.path.lstrip("/").split("/")
    if (
        uri.scheme != "s3"
        or uri.netloc != settings.minio_bucket_bronze
        or uri.query
        or uri.fragment
        or len(object_parts) != 6
        or object_parts[0] != domain
        or object_parts[4]
        != f"job-{context.get('bronze_ingestion_job_id', context['ingestion_job_id'])}"
        or object_parts[-1] != source_table
    ):
        raise ValueError("BRONZE_JOB_OUTPUT_INVALID_OR_UNSUPPORTED")
    if (
        not isinstance(output.get("version_id"), str)
        or not output["version_id"]
        or output["version_id"] == "null"
        or not isinstance(output.get("sha256"), str)
        or re.fullmatch(r"[0-9a-fA-F]{64}", output["sha256"]) is None
        or type(output.get("size_bytes")) is not int
        or output["size_bytes"] < 0
        or type(context["rows_read"]) is not int
        or context["rows_read"] < 0
    ):
        raise ValueError("BRONZE_JOB_EVIDENCE_REQUIRED")
    context["object_key"] = "/".join(object_parts)


def read_bronze_snapshot(context: dict[str, Any]) -> ReadResult:
    """Đọc đúng file gốc và kiểm tra nội dung trước khi đề xuất hoặc áp dụng cách xử lý."""
    output = context["output"]
    source_type = context["source_type"]
    # Đọc đúng phiên bản tệp được ghi nhận khi thu thập, kể cả khi đã có phiên bản mới hơn.
    request = ReadRequest(
        source_type=source_type,
        location=output["uri"],
        configuration=context["parser_options"],
        source_table=context["source_table"],
        object_version_id=output["version_id"],
    )
    object_stat = source_reader_client(settings.minio_bucket_bronze).stat_object(
        settings.minio_bucket_bronze,
        context["object_key"],
        version_id=output["version_id"],
    )
    if object_stat.version_id != output["version_id"] or object_stat.size != output["size_bytes"]:
        raise ValueError("BRONZE_JOB_OBJECT_EVIDENCE_MISMATCH")
    parsed = read_file_snapshot(
        request,
        SourceReaderFactory.get_reader(source_type),
        source_system_id=str(context["source_system_id"]),
        data_source_id=str(context["data_source_id"]),
        dataset_id=str(context["dataset_id"]),
    )
    # Đối chiếu mã kiểm tra nội dung và số dòng với thông tin của lần thu thập.
    provenance = parsed.provenance
    if (
        provenance is None
        or provenance.content_sha256.lower() != output["sha256"].lower()
        or provenance.object_version_id != output["version_id"]
        or parsed.rows_read != context["rows_read"]
    ):
        raise ValueError("BRONZE_JOB_CAPTURE_MISMATCH")

    parsed = replace(
        parsed,
        provenance=replace(provenance, ingestion_job_id=context["ingestion_job_id"]),
    )

    return parsed


def _read_bronze(context: dict[str, Any], profile: SourceProfile) -> CleaningTask:
    return build_cleaning_task(context, profile, read_bronze_snapshot(context))


def build_cleaning_task(
    context: dict[str, Any], profile: SourceProfile, parsed: ReadResult
) -> CleaningTask:
    """Dùng chung cách làm sạch cho bản xem trước và lần lưu dữ liệu thật."""
    source_type = context["source_type"]
    key = profile.key()
    binding = MappingBinding(
        key.source_system_id,
        key.entity,
        key.source_schema_version,
        key.mapping_id,
        key.mapping_version,
        key.target_schema_version,
    )
    batch = reader_to_batch(
        parsed,
        batch_id=f"job-{context['ingestion_job_id']}-{uuid4().hex}",
        domain_id=profile.domain,
        source_type=source_type,
        binding=binding,
    )
    expected = set(profile.field_mapping.values()) | set(profile.ignored_columns)
    if set(parsed.columns) != expected:
        raise ValueError("SOURCE_LAYOUT_MISMATCH")
    entity_schema = profile.source_schema["entities"][profile.entity]
    options = {
        name: SourceFormatOptions(**_tuples(values))
        for name, values in profile.format_options.items()
    }
    missing = MissingValueProfile(
        profile.domain,
        profile.entity,
        profile.rule_version,
        tuple(profile.field_mapping.values()),
        tuple(
            MissingValueRule(
                profile.field_mapping[column["name"]],
                nullable=column["nullable"],
                null_tokens=tuple(profile.null_tokens.get(column["name"], [""])),
            )
            for column in entity_schema["columns"]
            if column["name"] in profile.field_mapping
        ),
    )
    cleaning = CleaningTask(
        batch=batch,
        missing_profile=missing,
        format_profile=build_format_profile(
            profile.source_schema,
            domain=profile.domain,
            entity=profile.entity,
            version=profile.rule_version,
            target_to_source=profile.field_mapping,
            source_options=options,
        ),
        duplicate_profile=profile.duplicate_profile(),
    )
    return cleaning


def _identity_service(
    engine: Any, profile: SourceProfile
) -> tuple[SchemaMappingService, IdentityStandardizationService]:
    if profile.identity_mode == "source":
        return profile.services()
    assert profile.crosswalk_release is not None
    with engine.begin() as connection:
        crosswalk = CrosswalkRepository(connection).load(profile.crosswalk_release)
    return profile.services(crosswalk)


def _bind_profile(context: dict[str, Any], profile: SourceProfile) -> None:
    upload = context.get("upload_input") or {}
    if requested := upload.get("business_import"):
        from app.modules.ingestion.contracts.business_imports import ImportOptions

        evidence = profile.business_import or {}
        pinned = upload.get("business_import_contract_fingerprint")
        mapping_revision = (upload.get("import_mapping_revision") or {}).get("revision")
        if (
            not evidence.get("options")
            or ImportOptions.model_validate(evidence["options"]).metadata()
            != ImportOptions.model_validate(requested).metadata()
            or (pinned and evidence.get("contract_fingerprint") != pinned)
            or evidence.get("mapping_revision") != mapping_revision
        ):
            raise ValueError("IMPORT_AUTOMATION_PROFILE_CONFLICT")
    for field in (
        "data_source_id",
        "dataset_id",
        "source_system_id",
        "source_type",
        "source_table",
        "domain",
    ):
        if context[field] != getattr(profile, field):
            raise ValueError("SILVER_PROFILE_SOURCE_MISMATCH")
    output = context["output"]
    if output.get("source_type") != profile.source_type or not isinstance(
        output.get("parser_options"), dict
    ):
        raise ValueError("BRONZE_PARSER_EVIDENCE_REQUIRED")
    context["parser_options"] = output["parser_options"]
    context["configuration"] = output["parser_options"]


def run_manual_cleaning(
    ingestion_job_id: int,
    *,
    requested_by: str,
    profile_id: str,
    base_snapshot: str | None = "active",
    # [SỬA - Vấn đề 1] Cho phép xuất bản riêng các dòng sạch khi tệp vẫn còn dòng bị cách ly.
    allow_partial_publication: bool = True,
    auto_context: dict[str, Any] | None = None,
    engine_override: Engine | None = None,
) -> dict[str, Any]:
    """Làm sạch và lưu vào Silver từ một lần thu thập thành công, dùng quy tắc của nguồn đã khai báo."""
    if base_snapshot is not None and (
        not isinstance(base_snapshot, str) or not base_snapshot.strip()
    ):
        raise ValueError("INVALID_MANUAL_CLEANING_OPTIONS")
    if type(allow_partial_publication) is not bool:
        raise ValueError("INVALID_MANUAL_CLEANING_OPTIONS")
    if type(ingestion_job_id) is not int or ingestion_job_id <= 0:
        raise ValueError("INVALID_INGESTION_JOB_ID")
    engine = engine_override or create_engine(
        URL.create(
            "postgresql+psycopg",
            username=settings.db_user,
            password=settings.db_password,
            host=settings.db_host,
            port=settings.db_port,
            database=settings.db_name,
        ),
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
    repository = CleaningRunRepository(engine)
    run_id = None
    cleaning_completed = False
    publication_committed = False
    try:
        profile = (
            SourceProfile.model_validate(auto_context["policy"]["profile_definition"])
            if auto_context
            else load_source_profile(engine, settings.silver_profiles_path, profile_id)
        )
        if auto_context and profile.fingerprint != auto_context["policy"]["profile_fingerprint"]:
            raise ValueError("AUTO_PIPELINE_PROFILE_MISMATCH")
        approvals: list[dict[str, Any]] = []
        automatic_recipe = None
        if auto_context and auto_context["policy"].get("mode") == "automatic":
            from app.modules.pipeline.contracts.automation import AUTOMATIC_RECIPE_VERSION

            if (
                auto_context["policy"].get("recipe_version") != AUTOMATIC_RECIPE_VERSION
                or profile.version != AUTOMATIC_RECIPE_VERSION
                or profile.identity_mode != "source"
            ):
                raise ValueError("AUTO_PIPELINE_RECIPE_MISMATCH")
            automatic_recipe = {
                "job_id": auto_context["job_id"],
                "recipe_version": AUTOMATIC_RECIPE_VERSION,
                "profile_fingerprint": profile.fingerprint,
            }
        context = _job_context(engine, ingestion_job_id)
        pilot = (context.get("upload_input") or {}).get("quality_review") is True
        from app.modules.pipeline.services.publication_safety import (
            check_publication_keys,
            require_quality_review,
        )
        from app.shared.publication_capabilities import CAPABILITY_VERSION

        capability = require_quality_review(context) if pilot else None
        if capability:
            if auto_context is not None or base_snapshot != "active":
                raise ValueError("QUALITY_MANUAL_ACTIVE_BASE_REQUIRED")
            if (profile.business_import or {}).get(
                "quality_policy_version"
            ) != QUALITY_POLICY_VERSION:
                raise ValueError("QUALITY_PROFILE_BINDING_REQUIRED")
            if profile.contracts[profile.domain]["$defs"][profile.entity]["x-primary-key"] != list(
                capability.key
            ):
                raise ValueError("QUALITY_PROFILE_BINDING_REQUIRED")
        requires_owner = pilot or (approval_required() and automatic_recipe is None)
        if requires_owner:
            with engine.begin() as connection:
                approvals.append(approved_evidence(connection, profile_id, profile.fingerprint))
        if auto_context:
            # Chạy lại chỉ được đọc đúng bản Bronze đã xếp hàng, không lấy file mới hơn.
            with engine.begin() as connection:
                frozen_job = AutoPipelineRepository.fence(
                    connection, auto_context["job_id"], auto_context["lease_token"]
                )
                if frozen_job["policy"] != auto_context["policy"]:
                    raise ValueError("AUTO_PIPELINE_PROFILE_MISMATCH")
            if context["output"] != auto_context["bronze_input"]:
                raise ValueError("AUTO_PIPELINE_BRONZE_MISMATCH")
        _bind_profile(context, profile)
        pilot_input = None
        if pilot:
            from app.modules.pipeline.services.business_import_profile import build_import_profile
            from app.modules.pipeline.services.source_schema_builder import load_silver_templates

            pilot_input = read_bronze_snapshot(context)
            _, templates = load_silver_templates(context["domain"])
            expected = build_import_profile(context, pilot_input, templates)
            if expected is None or expected.fingerprint != profile.fingerprint:
                raise ValueError("QUALITY_PROFILE_BINDING_REQUIRED")
        mapping, identity = _identity_service(engine, profile)
        run_id = repository.start(
            context,
            entity=profile.entity,
            actor=requested_by,
            session=profile.scope,
            auto_job_id=auto_context["job_id"] if auto_context else None,
        )
        repository.update(
            run_id,
            profile_evidence={
                "profile_id": profile_id,
                "fingerprint": profile.fingerprint,
                "rule_version": profile.rule_version,
                "definition": profile.model_dump(mode="json"),
                "approval": approvals[0]
                if approvals
                else {"status": "NEEDS_DOMAIN_OWNER_APPROVAL"},
            },
        )
        cleaning = (
            build_cleaning_task(context, profile, pilot_input)
            if pilot_input is not None
            else _read_bronze(context, profile)
        )
        from app.modules.pipeline.services.business_import_profile import (
            analytic_reference_codes,
            mapped_person_name,
        )

        contract_quarantine = {}
        contract_blockers = []
        contract_normalization = []
        if pilot:
            from app.modules.pipeline.services.business_import_profile import (
                assess_operational_fields,
            )

            with engine.connect() as connection:
                assessment = assess_operational_fields(
                    profile,
                    cleaning.batch,
                    connection=connection,
                    isolate_rows=True,
                )
                contract_blockers = check_publication_keys(
                    connection, profile, cleaning.batch, assessment
                )
            business_fields = assessment.fields
            contract_quarantine = assessment.quarantined
            contract_normalization = [
                item
                for item in assessment.normalization
                if item["locator"] not in contract_quarantine
            ]
        elif profile.business_import:
            from app.modules.pipeline.services.business_import_profile import (
                assess_operational_fields,
            )

            # Bronze đã nhận cả tệp; lỗi nghiệp vụ theo dòng được cách ly tại đây và trả về
            # người nạp. Lỗi cấp tệp vẫn làm lượt làm sạch thất bại như trước.
            with engine.connect() as connection:
                assessment = assess_operational_fields(
                    profile, cleaning.batch, connection=connection, quarantine_rows=True
                )
            if assessment.blockers:
                from app.modules.ingestion.contracts.business_imports import (
                    ImportValidationError,
                )

                raise ImportValidationError(assessment.blockers)
            business_fields = assessment.fields
            contract_quarantine = assessment.quarantined
        else:
            business_fields = {}
        if profile.entity in {"employee", "student", "applicant"}:
            for locator, record in zip(
                cleaning.batch.record_locators, cleaning.batch.records, strict=True
            ):
                value = mapped_person_name(profile, record)
                if value:
                    name = unicodedata.normalize("NFC", value)
                    if name and len(name) <= 200 and "\x00" not in name:
                        business_fields.setdefault(profile.entity, {})[locator] = {
                            "full_name": name
                        }
        cleaning_input = cleaning
        if contract_quarantine or contract_blockers:
            excluded = set(contract_quarantine) | {
                issue["locator"] for issue in contract_blockers if issue.get("locator")
            }
            kept = [
                (locator, row)
                for locator, row in zip(
                    cleaning.batch.record_locators, cleaning.batch.records, strict=True
                )
                if locator not in excluded
            ]
            cleaning_input = replace(
                cleaning,
                batch=replace(
                    cleaning.batch,
                    records=tuple(row for _, row in kept),
                    record_locators=tuple(locator for locator, _ in kept),
                ),
            )
        if profile.business_import:
            with engine.begin() as connection:
                codes = analytic_reference_codes(connection, profile, cleaning_input.batch)
            cleaning_input = replace(cleaning_input, batch=codes)
        cleaned = CleaningPipeline().clean(cleaning_input)
        report = cleaned.report

        # [SỬA - Vấn đề 2] Chạy trước các bước chuẩn hóa (S2 Mapping -> S3 Type -> S4 Identity/Dictionary)
        # ngay tại đây để phát hiện và gom các dòng bị loại ở bước chuẩn hóa vào cùng hồ sơ quarantine.
        standardized: IdentityResult | None = None
        std_rejected: set[str] = set()
        std_issues: list[dict[str, Any]] = []
        if cleaned.batch.records:
            standardized = DuckDBStandardizationEngine().standardize(
                cleaned.batch, mapping, identity, **profile.derivation_options(cleaned.batch)
            )
            std_rejected = set(standardized.rejected_locators)
            std_issues = [
                item
                for issues in collect_standardization_issues(
                    standardized, field_mapping=profile.field_mapping
                ).values()
                for item in issues
            ]

        total_quarantined = (
            report.records_quarantined + len(std_rejected) + len(contract_quarantine)
        )
        total_passed = report.records_passed - len(std_rejected)
        counts = {
            "records_read": len(cleaning.batch.records)
            if pilot or contract_quarantine
            else report.records_read,
            "records_passed": total_passed,
            "records_quarantined": total_quarantined,
            "records_collapsed": report.records_collapsed,
        }
        # Giữ số liệu làm sạch và chuẩn hóa kể cả khi bước công bố Silver thất bại ở bước sau.
        with engine.begin() as connection:
            # Lưu đầy đủ thông tin lần chạy và hồ sơ quarantine của cả Cleaning + Standardization.
            evidence = None
            if total_quarantined:
                evidence = {
                    **quarantine_source(context, cleaning.batch),
                    "allowed_columns": list(
                        (profile.business_import or {})["field_mapping"].values()
                    )
                    if pilot
                    else profile.source_preview_columns,
                    **(
                        {
                            "business_key_columns": [
                                (profile.business_import or {})["field_mapping"][name]
                                for name in capability.key
                            ]
                        }
                        if capability
                        else {}
                    ),
                }
                save_quarantine_records(
                    connection,
                    run_id,
                    cleaning.batch,
                    cleaned,
                    standardized=standardized,
                    field_mapping=profile.field_mapping,
                    additional_issues=contract_quarantine,
                )
            repository.update(
                run_id,
                connection=connection,
                cleaning_status="COMPLETED",
                input_version=report.input_version,
                quarantine_source=evidence,
                **counts,
            )
            # Hồ sơ đã lưu đủ nguồn đọc lại: giao ngay cho người nạp file, cùng giao dịch.
            upload_return = (
                auto_return_quarantine(
                    connection,
                    run_id,
                    summary=(
                        f"Có {total_quarantined} dòng lỗi nghiệp vụ bị giữ lại ở Silver nên cả "
                        "tệp chưa được lưu vào hệ thống. Sửa các dòng này rồi nộp lại tệp."
                    )
                    if not pilot and contract_quarantine
                    else None,
                )
                if total_quarantined
                else None
            )
        cleaning_completed = True
        result: dict[str, Any] = {
            "status": "CLEANED",
            "run_id": run_id,
            "ingestion_job_id": ingestion_job_id,
            "requested_by": requested_by,
            "domain": report.domain,
            "entity": report.entity,
            "input_version": report.input_version,
            **counts,
            "issues": [
                *[item for issues in contract_quarantine.values() for item in issues],
                *contract_blockers,
                *contract_normalization,
                *[asdict(issue) for issue in report.issues],
                *std_issues,
            ],
            "publication": None,
            "quarantine_report": None,
            "upload_return": upload_return,
            "profile_id": profile_id,
            "profile_fingerprint": profile.fingerprint,
            "profile_approval": approvals[0]
            if approvals
            else {"status": "SYSTEM_RECIPE_VERIFIED", **automatic_recipe}
            if automatic_recipe
            else {"status": "NEEDS_DOMAIN_OWNER_APPROVAL"},
        }
        no_source_key = (
            profile.identity_mode == "source"
            and not profile.source_schema["entities"][profile.entity]["primary_key"]
        )
        if not pilot and contract_quarantine:
            # Nạp thường không có bằng chứng an toàn để công bố một phần: giữ cả tệp tới khi
            # người nạp sửa các dòng bị cách ly và nộp lại.
            result["partial_key_check"] = {
                "status": "BLOCKED",
                "reason": BUSINESS_ROWS_QUARANTINED,
            }
        elif pilot and contract_blockers:
            result["partial_key_check"] = {"status": "BLOCKED", "blockers": contract_blockers}
        elif pilot and (report.records_quarantined or std_rejected):
            # A new validator rejected rows outside the approved ImportContract assessment.
            result["partial_key_check"] = {
                "status": "BLOCKED",
                "reason": "QUALITY_UPSTREAM_REJECTION",
            }
        elif pilot and total_quarantined:
            result["partial_key_check"] = {
                "status": "PASSED",
                "version": "course-key-v1"
                if capability.contract == "academic_course"
                else CAPABILITY_VERSION,
            }
        elif total_quarantined and no_source_key:
            # Chưa có cột phân biệt đối tượng thì không thể gộp an toàn phần mới với dữ liệu cũ.
            result["partial_key_check"] = {
                "status": "BLOCKED",
                "reason": "SOURCE_PRIMARY_KEY_REQUIRED_FOR_PARTIAL_PUBLICATION",
            }
        elif total_quarantined and requires_owner:
            result["partial_key_check"] = partial_key_evidence(
                cleaning, set(cleaned.quarantined_locators) | std_rejected
            )
        upload = context.get("upload_input") or {}
        result["quality_evidence"] = build_quality_evidence(
            [
                *result["issues"],
                *(result.get("partial_key_check", {}).get("blockers", []) if not pilot else []),
            ],
            version=upload.get("quality_policy_version", QUALITY_POLICY_VERSION),
            stage="SILVER_CLEANING",
            rows_read=counts["records_read"],
            rows_valid=total_passed,
            visible_fields=capability.isolatable_fields if capability else frozenset(),
            binding={
                "ingestion_job_id": ingestion_job_id,
                "mapping_revision": (upload.get("import_mapping_revision") or {}).get(
                    "revision", 0
                ),
                "contract_fingerprint": upload.get("business_import_contract_fingerprint"),
                "bronze_version": context.get("output", {}).get("version_id"),
                "batch_id": cleaning.batch.batch_id,
                "workbook_batch_id": (upload.get("workbook_batch") or {}).get("batch_id"),
            },
        )
        # Các bảng liên quan dùng chung phạm vi để kiểm tra liên kết trước khi công bố.
        scope = profile.scope
        storage = MinioSilverStore(silver_writer_client(), settings.minio_bucket_silver)
        data = json.dumps(result, sort_keys=True, ensure_ascii=False).encode()
        ref = storage.put(f"silver/reports/{run_id}/report-{checksum(data)}.json", data)
        storage.get(ref)  # Kiểm tra ghi thành công
        if pilot:
            repository.update(
                run_id,
                report_ref=asdict(ref),
                profile_evidence={
                    "profile_id": profile_id,
                    "fingerprint": profile.fingerprint,
                    "rule_version": profile.rule_version,
                    "definition": profile.model_dump(mode="json"),
                    "approval": approvals[0],
                    "quality_evidence": result["quality_evidence"],
                },
            )
        else:
            repository.update(
                run_id, report_ref=asdict(ref)
            )  # Lưu reference của report vào database
        if total_quarantined:
            # [SỬA - Vấn đề 1] Trả về tham chiếu báo cáo cách ly để người gọi/manifest đối chiếu được.
            result["quarantine_report"] = asdict(ref)

        # [SỬA - Vấn đề 2] Loại bỏ các dòng đã rớt ở S2/S3/S4 khỏi batch sạch trước khi đưa vào
        # SilverPublicationService, để lớp publication nhận tập 100% hợp lệ và giữ nguyên invariant.
        publishable_batch = (
            replace(
                cleaned.batch,
                records=tuple(
                    record
                    for record, locator in zip(
                        cleaned.batch.records, cleaned.batch.record_locators, strict=True
                    )
                    if locator not in std_rejected
                ),
                record_locators=tuple(
                    locator
                    for locator in cleaned.batch.record_locators
                    if locator not in std_rejected
                ),
            )
            if std_rejected
            else cleaned.batch
        )

        # [SỬA - Vấn đề 1 & 2] Chỉ chặn công bố khi:
        # 1) Có dòng bị cách ly (ở Cleaning hoặc Standardization) VÀ allow_partial_publication=False, HOẶC
        # 2) Có dòng bị cách ly VÀ không còn dòng sạch nào để công bố (toàn bộ tệp đều lỗi).
        key_blocked = result.get("partial_key_check", {}).get("status") == "BLOCKED"
        if key_blocked or (
            total_quarantined and (not allow_partial_publication or not publishable_batch.records)
        ):
            repository.update(
                run_id,
                publication_status="BLOCKED",
                finished_at=datetime.now(UTC),
                error_code=(
                    BUSINESS_ROWS_QUARANTINED
                    if result.get("partial_key_check", {}).get("reason")
                    == BUSINESS_ROWS_QUARANTINED
                    else "SILVER_PARTIAL_KEY_SAFETY_BLOCKED"
                    if key_blocked
                    else "PARTIAL_PUBLICATION_NOT_ALLOWED"
                    if pilot
                    else None
                ),
            )
            result["quality_evidence"].update(
                publication="BLOCKED",
                publication_reason=result.get("partial_key_check", {}).get("reason")
                or (
                    "QUALITY_INTEGRITY_BLOCKED"
                    if key_blocked
                    else "PARTIAL_PUBLICATION_NOT_ALLOWED"
                ),
            )
            result["status"] = "QUARANTINED"
            _log_report(requested_by, result)
            return result
        if not publishable_batch.records:
            repository.update(run_id, publication_status="SKIPPED", finished_at=datetime.now(UTC))
            result["status"] = "EMPTY"
            _log_report(requested_by, result)
            return result

        repository.update(run_id, publication_status="RUNNING")
        contracts = profile.contracts
        # [SỬA - Vấn đề 1 & 2] Phân biệt trạng thái công bố toàn phần ("PUBLISHED")
        # và công bố một phần dữ liệu sạch khi vẫn còn dòng bị cách ly ("PUBLISHED_WITH_QUARANTINE").
        quarantine_ref = ref if total_quarantined else None
        published_status = "PUBLISHED_WITH_QUARANTINE" if total_quarantined else "PUBLISHED"
        cleaning_run_id = run_id
        publication_recorded = False

        def record_publication(connection: Connection | None, snapshot_id: str) -> None:
            nonlocal publication_recorded
            if auto_context:
                if connection is None:
                    with engine.begin() as transaction:
                        record_publication(transaction, snapshot_id)
                    return
                # Xác nhận quyền trong chính giao dịch công bố; hết hạn thì không đổi Silver.
                AutoPipelineRepository.fence(
                    connection, auto_context["job_id"], auto_context["lease_token"]
                )
            if pilot:
                assert connection is not None
                if base:
                    synced = connection.execute(
                        text("""
                        SELECT EXISTS (
                            SELECT 1 FROM app.gold_job g JOIN app.gold_sync_job q
                              ON q.gold_job_id=g.job_id
                            WHERE g.silver_snapshot_id=:base AND g.scope=:scope AND q.status='SYNCED'
                        )
                    """),
                        {"base": base, "scope": f"production:{scope}"},
                    ).scalar_one()
                    if not synced:
                        raise ValueError("QUALITY_PARENT_SYNC_REQUIRED")
            if requires_owner:
                if connection is None:
                    with engine.begin() as transaction:
                        record_publication(transaction, snapshot_id)
                    return
                recheck_approvals(connection, approvals)
                for proof in sorted(approvals, key=lambda item: item["profile_id"]):
                    approved_evidence(
                        connection,
                        proof["profile_id"],
                        proof["fingerprint"],
                        partial=bool(total_quarantined) and proof["profile_id"] == profile_id,
                        expected=proof,
                    )
            repository.update(
                cleaning_run_id,
                connection=connection,
                publication_status=published_status,
                records_published=total_passed,
                silver_snapshot_id=snapshot_id,
                finished_at=datetime.now(UTC),
            )
            if auto_context:
                assert connection is not None
                AutoPipelineRepository.published(
                    connection,
                    auto_context["job_id"],
                    auto_context["lease_token"],
                    {
                        **result,
                        "status": published_status,
                        "publication": {
                            "snapshot_id": snapshot_id,
                            "scope": f"production:{scope}",
                            "mode": "production",
                            "records_published": total_passed,
                            "entity": profile.entity,
                        },
                    },
                )
            with suppress(Exception):
                record_pipeline_lineage_sync(
                    connection or engine,
                    source_layer="BRONZE",
                    source_name=str(context["output"]["uri"]),
                    target_layer="SILVER",
                    target_name=profile.entity,
                    metadata={
                        "cleaning_run_id": cleaning_run_id,
                        "silver_snapshot_id": snapshot_id,
                        "ingestion_job_id": ingestion_job_id,
                        "domain": profile.domain,
                        "entity": profile.entity,
                        "records_read": report.records_read,
                        "records_passed": total_passed,
                        "records_quarantined": total_quarantined,
                        "records_collapsed": report.records_collapsed,
                        "status": published_status,
                    },
                )
            publication_recorded = True

        publisher = SilverPublicationService(
            repository=SilverRepository(engine, on_published=record_publication),
            storage=storage,
            contracts=contracts,
            scope=scope,
            mode="production",
            profile_approvals=approvals,
            automatic_recipe=automatic_recipe,
            business_import=profile.business_import,
            business_fields=business_fields,
        )
        # Lựa chọn "active" dùng bộ dữ liệu hiện hành; mã cụ thể dùng đúng bộ dữ liệu đó.
        # Nếu không chọn bộ dữ liệu trước đó thì công bố một bộ mới độc lập.
        base = (
            publisher.repository.head(publisher.scope)
            if base_snapshot == "active"
            else base_snapshot
        )
        if requires_owner:
            if base:
                inherited = (
                    publisher.describe_snapshot(base).get("governance", {}).get("profile_approvals")
                )
                if not inherited:
                    reject("SILVER_PARENT_APPROVAL_REQUIRED")
                # Keep all contributing evidence; fail closed on mixed revisions.
                for proof in inherited:
                    if proof not in approvals:
                        approvals.append(proof)
            with engine.begin() as connection:
                recheck_approvals(connection, approvals)
                for proof in sorted(approvals, key=lambda item: item["profile_id"]):
                    approved_evidence(
                        connection,
                        proof["profile_id"],
                        proof["fingerprint"],
                        partial=bool(total_quarantined) and proof["profile_id"] == profile_id,
                        expected=proof,
                    )
            # Include the complete evidence in both manifest and idempotency hash.
            publisher = SilverPublicationService(
                repository=publisher.repository,
                storage=storage,
                contracts=contracts,
                scope=scope,
                mode="production",
                profile_approvals=approvals,
                business_fields=business_fields,
                business_import=profile.business_import if pilot else None,
                incremental_batch_id=publishable_batch.batch_id if pilot else None,
                quality_report=ref if pilot else None,
            )
        # Chuyển đúng các bản ghi đã qua làm sạch + chuẩn hóa và được thống kê trong báo cáo.
        # [SỬA - Vấn đề 1 & 2] Nếu có dòng bị cách ly, truyền kèm quarantine_report để merge giữ dữ liệu cũ
        # và gắn bằng chứng báo cáo cách ly vào manifest của snapshot mới.
        publication = SilverPipeline(publisher).run(
            (
                NormalizationTask(
                    batch=publishable_batch,
                    mapping=mapping,
                    identity=identity,
                    **profile.derivation_options(publishable_batch),
                ),
            ),
            base_snapshot=base,
            quarantine_report=quarantine_ref,
        )
        publication_committed = True
        result["quality_evidence"].update(
            publication=published_status, publication_reason="SILVER_CHECKS_PASSED"
        )
        # Khi dùng lại bộ dữ liệu đã công bố, cần lưu riêng kết quả vì không có lần công bố mới.
        if not publication_recorded:
            record_publication(None, publication.snapshot_id)
        result.update(
            status=published_status,
            publication={
                "status": published_status,
                "snapshot_id": publication.snapshot_id,
                "scope": publication.scope,
                "mode": publication.mode,
                "reused": publication.reused,
                "records_published": total_passed,
                "base_snapshot": base,
                "entity": profile.entity,
            },
        )
        _log_report(requested_by, result)
        return result
    except Exception as exc:
        # Không đánh dấu thất bại nếu Silver đã được công bố nhưng bước cập nhật thông tin cuối cùng bị lỗi.
        if run_id is not None and not publication_committed:
            error_code = (
                exc.code
                if isinstance(exc, AppException)
                else "PIPELINE_METADATA_UNAVAILABLE"
                if isinstance(exc, SQLAlchemyError)
                else "SILVER_PUBLICATION_REJECTED"
                if isinstance(exc, SilverError)
                else "CLEANING_PROCESSING_FAILED"
            )
            # Nếu PostgreSQL đang lỗi, giữ nguyên lỗi gốc trả về cho người gọi.
            with suppress(SQLAlchemyError):
                repository.update(
                    run_id,
                    cleaning_status="COMPLETED" if cleaning_completed else "FAILED",
                    publication_status="FAILED" if cleaning_completed else "NOT_STARTED",
                    error_code=error_code,
                    finished_at=datetime.now(UTC),
                )
        if isinstance(exc, SilverError):
            raise ValueError(f"SILVER_PUBLICATION_REJECTED:{exc}") from exc
        raise
    finally:
        if engine_override is None:
            engine.dispose()


def _log_report(requested_by: str, report: dict[str, Any]) -> None:
    issue_codes = sorted({issue["code"] for issue in report["issues"]})
    logger.info(
        "Manual cleaning report actor=%s job=%s domain=%s entity=%s status=%s "
        "read=%d passed=%d quarantined=%d collapsed=%d issue_codes=%s snapshot=%s",
        requested_by,
        report["ingestion_job_id"],
        report["domain"],
        report["entity"],
        report["status"],
        report["records_read"],
        report["records_passed"],
        report["records_quarantined"],
        report["records_collapsed"],
        issue_codes,
        (report["publication"] or {}).get("snapshot_id"),
    )


def preview_cleaning(
    engine: Any, ingestion_job_id: int, profile_id: str, limit: int
) -> dict[str, Any]:
    """Đọc và kiểm tra đầy đủ, chỉ trả một số dòng xem trước và không công bố dữ liệu."""
    profile = load_source_profile(engine, settings.silver_profiles_path, profile_id)
    context = _job_context(engine, ingestion_job_id)
    _bind_profile(context, profile)
    mapping, identity = _identity_service(engine, profile)
    cleaned = CleaningPipeline().clean(_read_bronze(context, profile))
    normalized = DuckDBStandardizationEngine().standardize(
        cleaned.batch, mapping, identity, **profile.derivation_options(cleaned.batch)
    )
    report = cleaned.report
    return {
        "preview": True,
        "ingestion_job_id": ingestion_job_id,
        "profile_id": profile_id,
        "profile_fingerprint": profile.fingerprint,
        "records_read": report.records_read,
        "records_passed_cleaning": report.records_passed,
        "records_quarantined": report.records_quarantined,
        "records_collapsed": report.records_collapsed,
        "records_normalized": len(normalized.accepted),
        "cleaning_issues": [asdict(issue) for issue in report.issues],
        "normalization_issues": [
            *[asdict(issue) for issue in normalized.mapping_issues],
            *[asdict(issue) for issue in normalized.type_issues],
            *[asdict(issue) for issue in normalized.issues],
        ],
        "cleaned_sample": list(cleaned.batch.records[:limit]),
        "normalized_sample": [row.values for row in normalized.accepted[:limit]],
        "publication_checked": False,
        "note": "Bản xem trước chưa kiểm tra liên kết với toàn bộ phiên bản Silver; bước công bố sẽ kiểm tra tiếp.",
    }
