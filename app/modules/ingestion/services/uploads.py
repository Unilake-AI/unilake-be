"""Tiếp nhận file của người dùng và đưa vào hàng đợi sau khi đã lưu bền vững."""

from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal, Self
from uuid import uuid4

from minio.error import MinioException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.exc import SQLAlchemyError
from urllib3.exceptions import HTTPError

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import (
    ROW_VALUE_ISSUE_CODES,
    ImportOptions,
    ImportValidationError,
    contract_for,
    fingerprint,
)
from app.modules.ingestion.contracts.jobs import IngestionJobRead
from app.modules.ingestion.services.access import submit_domains, upload_domains
from app.modules.ingestion.services.dataset_policy import (
    require_upload_workflow,
    resolve_import_type,
)
from app.modules.ingestion.services.duplicate_keys import CONFLICT_CODE
from app.modules.ingestion.services.upload_parser import UploadParser, file_type, parse_options
from app.providers import upload_writer_client
from app.repositories.business_identity import text_column_lengths
from app.repositories.import_mapping_repo import MappingScope, revisions
from app.repositories.ingestion_repo import UPLOAD_JOB_TYPE, IngestionRepository
from app.repositories.upload_repo import create_upload_target, upload_target
from app.shared.async_io import run_io
from app.shared.publication_capabilities import CAPABILITY_VERSION, enabled_capability
from app.shared.quality_policy import (
    QUALITY_POLICY_VERSION,
    STRUCTURE_CODES,
    row_can_be_isolated,
    row_locator,
)

if TYPE_CHECKING:
    from fastapi import UploadFile
    from sqlalchemy.ext.asyncio import AsyncSession


UploadDomain = Literal["hr", "academic", "admissions"]


class UploadDestination(BaseModel):
    """Người dùng chọn một bộ đã có hoặc đặt tên cho một bộ mới, không làm cả hai."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dataset_id: int | None = Field(default=None, gt=0)
    dataset_name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    domain: UploadDomain | None = None

    @model_validator(mode="after")
    def check_choice(self) -> Self:
        if self.dataset_id is not None:
            if any(
                value is not None for value in (self.dataset_name, self.description, self.domain)
            ):
                raise ValueError("EXISTING_DATASET_CANNOT_BE_REDEFINED")
        elif self.dataset_name is None:
            raise ValueError("DATASET_NAME_REQUIRED")
        return self


def new_upload_domain(requested: str | None, allowed: frozenset[str] | None) -> str:
    """Chỉ Data Admin được đăng ký bộ tiếp nhận qua API upload cũ."""
    if allowed is not None:
        raise AppException(
            "Chỉ Data Admin được đăng ký bộ dữ liệu. Hãy chọn bộ tiếp nhận đã được cấu hình.",
            code="UPLOAD_DATASET_CREATION_FORBIDDEN",
            status_code=403,
        )
    if requested is not None:
        return requested
    raise AppException(
        "Hãy chọn lĩnh vực cho bộ dữ liệu mới",
        code="UPLOAD_DOMAIN_REQUIRED",
        status_code=422,
    )


def is_row_issue(item: dict[str, Any]) -> bool:
    """Lỗi nghiệp vụ gắn với một dòng cụ thể; Silver cách ly được nên không chặn nạp Bronze."""
    return row_locator(item) is not None and item.get("code") not in STRUCTURE_CODES


def stage_file(
    path: Path, *, dataset_id: int, sha256: str, options: dict[str, Any]
) -> dict[str, Any]:
    storage = upload_writer_client()
    bucket = settings.minio_bucket_uploads
    if bucket in {
        settings.minio_bucket_bronze,
        settings.minio_bucket_silver,
        settings.minio_bucket_gold,
    }:
        raise ValueError("UPLOAD_BUCKET_MUST_BE_SEPARATE")
    if storage.get_bucket_versioning(bucket).status != "Enabled":
        raise ValueError("UPLOAD_VERSIONING_REQUIRED")
    key = f"incoming/{dataset_id}/{uuid4().hex}/{path.name}"
    result = storage.fput_object(bucket, key, str(path), metadata={"sha256": sha256})
    if not result.version_id or result.version_id == "null":
        raise ValueError("UPLOAD_VERSION_REQUIRED")
    stat = storage.stat_object(bucket, key, version_id=result.version_id)
    stored_size = stat.size
    if (
        stat.version_id != result.version_id
        or stored_size is None
        or stored_size != path.stat().st_size
    ):
        raise ValueError("UPLOAD_STORAGE_MISMATCH")
    # Đọc lại đúng phiên bản để chỉ tạo job khi nội dung đã được lưu đầy đủ.
    response = storage.get_object(bucket, key, version_id=result.version_id)
    try:
        digest, count, started = hashlib.sha256(), 0, monotonic()
        for chunk in response.stream(1024 * 1024):
            count += len(chunk)
            if count > stored_size or monotonic() - started > settings.upload_timeout_seconds:
                raise ValueError("UPLOAD_STORAGE_LIMIT_EXCEEDED")
            digest.update(chunk)
        if (
            count != stored_size
            or response.headers.get("x-amz-version-id") != result.version_id
            or digest.hexdigest() != sha256
        ):
            raise ValueError("UPLOAD_CHECKSUM_MISMATCH")
    finally:
        response.close()
        response.release_conn()
    return {
        "uri": f"s3://{bucket}/{key}",
        "version_id": result.version_id,
        "sha256": sha256,
        "size_bytes": stored_size,
        "filename": path.name,
        "parser_options": options,
    }


async def receive_upload(
    db: AsyncSession,
    file: UploadFile,
    dataset_id: int | None,
    parser_options: str,
    user: dict[str, Any],
    *,
    dataset_name: str | None = None,
    description: str | None = None,
    domain: UploadDomain | None = None,
    quality_issue_id: str | None = None,
    import_options: str | None = None,
    replay_of_job_id: int | None = None,
    replay_source_system_id: int | None = None,
    workbook_batch: dict[str, Any] | None = None,
    close_file: bool = True,
) -> IngestionJobRead:
    # Nạp lại từ bản gốc là việc vận hành của quản trị dữ liệu; tệp mới chỉ do phòng ban nộp.
    allowed_domains = upload_domains(user) if replay_of_job_id else submit_domains(user)
    try:
        destination = UploadDestination(
            dataset_id=dataset_id, dataset_name=dataset_name, description=description, domain=domain
        )
    except ValidationError:
        raise AppException(
            "Hãy chọn bộ dữ liệu đã có hoặc nhập tên bộ mới; không gửi cả hai",
            code="UPLOAD_DESTINATION_INVALID",
            status_code=422,
        ) from None
    # Tài khoản một lĩnh vực không phải tự khai báo phòng ban hay nhập mã nội bộ.
    new_domain = (
        new_upload_domain(destination.domain, allowed_domains) if dataset_id is None else None
    )
    filename, source_type = file_type(file.filename)
    options = parse_options(parser_options, source_type)
    import_selection = None
    contract = None
    contract_fingerprint = None
    mapping_revision = None
    quality_review = False
    business_row_issues = 0
    if import_options is not None:
        try:
            import_selection = ImportOptions.model_validate_json(import_options).intake_defaults()
            import_selection = import_selection.model_copy(update={"reference_confirmations": {}})
        except (ValueError, TypeError):
            raise AppException(
                "Cấu hình nhập nghiệp vụ không hợp lệ",
                code="IMPORT_OPTIONS_INVALID",
                status_code=422,
            ) from None
    actor = str(user.get("sub", ""))[:100]
    try:
        with TemporaryDirectory(prefix="unilake_upload_") as directory:
            path = Path(directory) / filename
            digest, size = hashlib.sha256(), 0
            # Đọc từng phần để không giữ toàn bộ file trong bộ nhớ; dừng ngay khi vượt giới hạn.
            with path.open("wb") as output:
                while chunk := await file.read(1024 * 1024):
                    size += len(chunk)
                    if size > settings.upload_max_bytes:
                        raise AppException(
                            "File vượt dung lượng cho phép",
                            code="UPLOAD_TOO_LARGE",
                            status_code=413,
                        )
                    digest.update(chunk)
                    output.write(chunk)
            if size == 0:
                raise AppException("File không có nội dung", code="UPLOAD_EMPTY", status_code=422)

            # Chưa tạo đăng ký nào trước khi biết file có nội dung và nằm trong giới hạn.
            if dataset_id is not None:
                source, dataset = await upload_target(
                    db, dataset_id, source_type, actor, allowed_domains=allowed_domains
                )
            else:
                assert destination.dataset_name is not None
                assert new_domain is not None
                source, dataset = await create_upload_target(
                    db,
                    destination.dataset_name,
                    source_type,
                    actor,
                    domain=new_domain,
                    description=destination.description,
                )
            if (
                replay_source_system_id is not None
                and source.source_system_id != replay_source_system_id
            ):
                raise AppException(
                    "Hệ thống nguồn của bộ dữ liệu đã thay đổi.",
                    code="IMPORT_REPLAY_SOURCE_CHANGED",
                    status_code=409,
                )
            dataset_id = dataset.dataset_id
            resolved_type = resolve_import_type(
                getattr(dataset, "upload_import_types", None),
                import_selection.import_type if import_selection else None,
            )
            if resolved_type is not None:
                try:
                    import_selection = (
                        import_selection
                        or ImportOptions(import_type=resolved_type).intake_defaults()
                    )
                    contract = contract_for(import_selection, dataset.domain)
                    quality_review = import_selection.processing_mode == "quality_review"
                    review_capability = enabled_capability(contract.name, dataset_id)
                    if quality_review and (
                        destination.dataset_id is None
                        or review_capability is None
                        or (
                            (workbook_batch is not None or import_selection.workbook_step)
                            and not (
                                settings.workbook_key_proof_enabled
                                and workbook_batch
                                and workbook_batch.get("proof_version") == 1
                                and import_selection.workbook_step
                            )
                        )
                        or len(options.get("sheet_names") or ()) > 1
                        or quality_issue_id is not None
                        or replay_of_job_id is not None
                    ):
                        raise AppException(
                            "Chế độ kiểm tra chất lượng chưa khả dụng cho lần nạp này.",
                            code="QUALITY_REVIEW_UNAVAILABLE",
                            status_code=422,
                        )
                    if import_selection.processing_mode != "bronze_only":
                        require_upload_workflow(contract)
                    contract_fingerprint = fingerprint(contract.describe())

                    if destination.dataset_id is not None:
                        scope = MappingScope.from_dataset(
                            dataset, source_type, contract.name, contract_fingerprint
                        )
                        saved = await revisions(db, scope)
                        if saved:
                            mapping_revision = {
                                key: saved[0][key] for key in ("revision", "configuration")
                            }
                    expected_revision = import_selection.mapping_revision
                    current_revision = mapping_revision["revision"] if mapping_revision else 0
                    if expected_revision is not None and expected_revision != current_revision:
                        raise AppException(
                            "Cấu hình ánh xạ đã thay đổi. Hãy kiểm tra lại tệp.",
                            code="IMPORT_CONFIGURATION_STALE",
                            status_code=409,
                        )
                except ImportValidationError as exc:
                    raise AppException(
                        "Nghiệp vụ chưa được phép nhập trong lĩnh vực này",
                        code=str(exc),
                        status_code=422,
                        details=exc.report(),
                    ) from None
            if (
                import_selection
                and import_selection.workbook_step
                and (
                    source_type != "EXCEL"
                    or not (options.get("sheet_name") or options.get("sheet_names"))
                )
            ):
                raise AppException(
                    "Hãy chọn sheet Excel cho bước nạp workbook.",
                    code="IMPORT_WORKBOOK_PLAN_INVALID",
                    status_code=422,
                )
            if options.get("sheet_names") and contract is None:
                raise AppException(
                    "Hãy chọn công việc cho nhóm sheet",
                    code="IMPORT_TYPE_REQUIRED",
                    status_code=422,
                )
            if contract is not None and import_selection is not None:
                from app.modules.ingestion.services.reference_preview import scan_import_issues
                from app.modules.ingestion.services.upload_layout import read_upload_layout

                if (
                    source_type == "EXCEL"
                    and import_selection.processing_mode != "bronze_only"
                    and workbook_batch is None
                ):
                    from app.modules.ingestion.services.workbook_sheets import (
                        validate_upload_sheets,
                    )

                    with path.open("rb") as stream:
                        chosen = await run_io(
                            validate_upload_sheets,
                            stream,
                            options,
                            contract,
                            import_selection,
                            mapping_revision,
                            allowed_domains,
                        )
                    if chosen is not None:
                        options["sheet_name"] = chosen
                with path.open("rb") as stream:
                    layout = await run_io(
                        read_upload_layout,
                        stream,
                        source_type,
                        options,
                        contract=contract,
                        import_options=import_selection,
                        mapping_revision=mapping_revision,
                        discover_groups=False,
                    )
                if options.get("sheet_names"):
                    options["sheet_layouts"] = layout.sheet_layouts
                if import_selection.processing_mode != "bronze_only" and workbook_batch is None:
                    blocking_issues: list[dict[str, Any]] = []

                    def record_blocker(item: dict[str, Any]) -> None:
                        # Silver của chế độ kiểm tra chất lượng có khóa chính nên tự cách ly
                        # các dòng trùng mã; không chặn tệp ở đây.
                        if item["code"] == CONFLICT_CODE:
                            return
                        if (
                            review_capability is None
                            or not row_can_be_isolated(item, review_capability.isolatable_fields)
                        ) and len(blocking_issues) < 200:
                            blocking_issues.append(item)

                    if quality_review:
                        from app.modules.ingestion.mapping_engine import (
                            resolve,
                            selected_configuration,
                        )

                        resolved = resolve(
                            contract,
                            layout.columns,
                            import_selection,
                            selected_configuration(mapping_revision, layout.columns),
                        )
                        if resolved.issues:
                            raise AppException(
                                "Cần xác nhận ánh xạ trước khi gửi kiểm tra chất lượng.",
                                code=resolved.issues[0]["code"],
                                status_code=422,
                                details=ImportValidationError(resolved.issues).report(),
                            )
                    with path.open("rb") as stream:
                        issues = await scan_import_issues(
                            db,
                            contract,
                            import_selection,
                            layout,
                            mapping_revision,
                            stream=stream,
                            source_type=source_type,
                            parser=options,
                            source_system_id=source.source_system_id,
                            require_layout=True,
                            **(
                                {
                                    "on_issue": record_blocker,
                                    "check_display_bounds": True,
                                    "text_limits": text_column_lengths(review_capability.target),
                                }
                                if quality_review and review_capability
                                else {}
                            ),
                        )
                    if quality_review:
                        issues = issues or blocking_issues
                    elif issues:
                        # Bronze chỉ chặn lỗi định dạng và cấu trúc. Lỗi nghiệp vụ theo dòng
                        # (giá trị, tham chiếu, trùng mã...) để Silver cách ly rồi trả về người
                        # nạp; ở đây chỉ ghi nhận để màn hình theo dõi biết trước.
                        structural = [item for item in issues if not is_row_issue(item)]
                        if not structural:
                            business_row_issues = len(issues)
                        issues = structural
                    if issues:
                        if issues[0]["code"] == "IMPORT_COLUMN_REQUIRED":
                            raise AppException(
                                "Cần xác nhận ánh xạ cho các trường bắt buộc.",
                                code=issues[0]["code"],
                                status_code=422,
                                details=ImportValidationError(issues).report(),
                            )
                        if issues[0]["code"] == "IMPORT_WORKFLOW_LAYOUT_MISMATCH":
                            raise AppException(
                                "Cấu trúc tệp phù hợp với một công việc nghiệp vụ khác.",
                                code=issues[0]["code"],
                                status_code=422,
                                details=ImportValidationError(issues).report(),
                            )
                        raise AppException(
                            "Cần xử lý giá trị chưa hợp lệ trước khi đồng bộ nghiệp vụ.",
                            code=(
                                "IMPORT_VALUE_VALIDATION_FAILED"
                                if any(item["code"] in ROW_VALUE_ISSUE_CODES for item in issues)
                                else "IMPORT_REFERENCE_VALIDATION_FAILED"
                            ),
                            status_code=422,
                            details=ImportValidationError(issues).report(),
                        )
            reference = await run_io(
                stage_file, path, dataset_id=dataset_id, sha256=digest.hexdigest(), options=options
            )
        # Lưu bộ dữ liệu, nguồn và job cùng một lần sau khi file đã được xác minh.
        # Worker chỉ nhìn thấy job khi toàn bộ phần tiếp nhận này đã thành công.
        reference.update(
            source_type=source_type,
            source_system_id=source.source_system_id,
            data_source_id=source.data_source_id,
            dataset_id=dataset_id,
            domain=dataset.domain,
            limits={
                "max_file_bytes": settings.upload_max_bytes,
                "max_columns": settings.upload_max_columns,
                "max_records": settings.upload_max_records,
                "max_cell_chars": settings.upload_max_cell_chars,
                "timeout_seconds": settings.upload_timeout_seconds,
                "memory_limit_bytes": 256 * 1024 * 1024,
            },
            max_expanded_bytes=settings.upload_max_expanded_bytes,
        )
        if quality_issue_id is not None:
            # Chỉ luồng sửa lỗi đã kiểm tra người phụ trách mới được gắn yêu cầu vào file.
            reference["quality_issue_id"] = quality_issue_id
        reference["import_reference_guard_version"] = 1
        reference["quality_policy_version"] = QUALITY_POLICY_VERSION
        if business_row_issues:
            # Số lỗi nghiệp vụ theo dòng thấy lúc nạp; Silver sẽ cách ly và trả lại người nạp.
            reference["preflight_row_issues"] = business_row_issues
        if quality_review:
            reference["quality_review"] = True
            reference["publication_capability_version"] = CAPABILITY_VERSION
        if replay_of_job_id is not None:
            reference["replay_of_job_id"] = replay_of_job_id
        if workbook_batch is not None:
            reference["workbook_batch"] = workbook_batch
        if import_selection is not None:
            if import_selection.processing_mode == "bronze_only":
                reference["bronze_only"] = True
            reference["business_import"] = import_selection.metadata()
            reference["import_header_version"] = 2
            reference["import_source_binding_version"] = 1
            reference["business_import_contract_fingerprint"] = contract_fingerprint
            if mapping_revision:
                reference["import_mapping_revision"] = mapping_revision
        job = await IngestionRepository(db).create(
            **({"commit": False} if workbook_batch is not None else {}),
            job_type=UPLOAD_JOB_TYPE,
            data_source_id=source.data_source_id,
            dataset_id=dataset_id,
            target_layer_id=dataset.data_layer_id,
            source_table=filename,
            requested_by=actor,
            status="QUEUED",
            stage="QUEUED",
            upload_input=reference,
        )
        return IngestionJobRead.model_validate(job)
    finally:
        if close_file:
            await file.close()


async def upload_file(
    db: AsyncSession,
    user: dict[str, Any],
    file: UploadFile,
    dataset_id: int | None = None,
    parser_options: str = "{}",
    dataset_name: str | None = None,
    description: str | None = None,
    domain: UploadDomain | None = None,
    import_options: str | None = None,
    *,
    replay_of_job_id: int | None = None,
    replay_source_system_id: int | None = None,
) -> IngestionJobRead:
    """Tiếp nhận file và hoàn tác đăng ký khi bước lưu không thành công."""
    try:
        return await receive_upload(
            db,
            file,
            dataset_id,
            parser_options,
            user,
            dataset_name=dataset_name,
            description=description,
            domain=domain,
            import_options=import_options,
            replay_of_job_id=replay_of_job_id,
            replay_source_system_id=replay_source_system_id,
        )
    except SQLAlchemyError:
        await db.rollback()
        raise AppException(
            "Không thể tạo job tải file", code="INGESTION_QUEUE_UNAVAILABLE", status_code=503
        ) from None
    except AppException:
        await db.rollback()
        raise
    except (MinioException, HTTPError, OSError, ValueError):
        await db.rollback()
        raise AppException(
            "Không thể lưu file tiếp nhận", code="UPLOAD_STORAGE_UNAVAILABLE", status_code=503
        ) from None
    finally:
        await file.close()


def safe_upload_filename(filename: str | None) -> str:
    return file_type(filename)[0]


def supported_parser_options(options: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in options.items() if key in UploadParser.model_fields}


async def receive_issue_upload(
    db: AsyncSession,
    file: UploadFile,
    dataset_id: int,
    parser_options: str,
    user: dict[str, Any],
    *,
    quality_issue_id: str,
) -> IngestionJobRead:
    return await receive_upload(
        db, file, dataset_id, parser_options, user, quality_issue_id=quality_issue_id
    )
