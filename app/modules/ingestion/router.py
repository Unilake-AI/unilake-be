"""Các tuyến API ingestion."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, require_role
from app.core.roles import RoleCode
from app.dependencies import get_db
from app.modules.ingestion.business_imports import ROW_VALUE_ISSUE_CODES, ImportOptions
from app.modules.ingestion.schemas import (
    BusinessImportPreview,
    IngestionAttemptRead,
    IngestionJobMetrics,
    IngestionJobRead,
    IngestionJobStats,
    IngestionJobStatus,
    IngestionStart,
    IngestionWorkerRead,
    UploadFileLayout,
)
from app.modules.ingestion.services import jobs as ingestion_service
from app.modules.ingestion.services import uploads as uploads_service
from app.modules.ingestion.services.mapping_configuration import MappingSettings, SourceKind  # noqa: TC001
from app.modules.ingestion.services.value_mapping_requests import (
    ValueMappingProposal,
    ValueMappingReview,
    pending_value_mapping_scopes,
    value_mapping_requests,
)

if TYPE_CHECKING:
    from app.modules.ingestion.models import IngestionJob

UploadDomain = uploads_service.UploadDomain

router = APIRouter(prefix="/ingestion", tags=["ingestion"])

DB = Annotated[AsyncSession, Depends(get_db)]
User = Annotated[dict[str, Any], Depends(get_current_user)]
Admin = Annotated[dict[str, Any], Depends(require_role(RoleCode.DATA_ADMIN))]


@router.post("/jobs", response_model=IngestionJobRead, status_code=202)
async def start_ingestion(request: IngestionStart, db: DB, user: User) -> IngestionJob:
    return await ingestion_service.start_ingestion(request, db, user)


@router.get("/jobs", response_model=list[IngestionJobRead])
async def list_jobs(
    db: DB,
    user: User,
    data_source_id: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    dataset_id: Annotated[int | None, Query(gt=0)] = None,
    status: IngestionJobStatus | None = None,
    mine_only: bool = False,
) -> list[IngestionJobRead]:
    return await ingestion_service.list_jobs(
        db, user, data_source_id, limit, offset, dataset_id, status, mine_only
    )


@router.get("/jobs/stats", response_model=IngestionJobStats)
async def job_stats(db: DB, user: User) -> dict[str, int]:
    return await ingestion_service.job_stats(db, user)


@router.get("/jobs/metrics", response_model=IngestionJobMetrics)
async def job_metrics(db: DB, user: User) -> dict[str, float | None]:
    return await ingestion_service.job_metrics(db, user)


@router.get("/workers", response_model=list[IngestionWorkerRead])
async def list_workers(db: DB, _user: Admin) -> list[dict[str, object]]:
    return await ingestion_service.list_workers(db)


@router.post("/jobs/{job_id}/retry", response_model=IngestionJobRead, status_code=202)
async def retry_job(job_id: int, db: DB, user: Admin) -> IngestionJob:
    return await ingestion_service.retry_job(job_id, db, user)


@router.post("/jobs/{job_id}/reimport", response_model=IngestionJobRead, status_code=202)
async def reimport_job(
    job_id: int, options: ImportOptions, db: DB, user: Admin
) -> IngestionJobRead:
    from app.modules.ingestion.services.reimport import reimport_bronze

    return await reimport_bronze(db, user, job_id, options)


@router.get("/jobs/{job_id}/attempts", response_model=list[IngestionAttemptRead])
async def job_attempts(job_id: int, db: DB, user: User) -> list[IngestionAttemptRead]:
    return await ingestion_service.job_attempts(job_id, db, user)


@router.get("/jobs/{job_id}", response_model=IngestionJobRead)
async def get_job(job_id: int, db: DB, user: User) -> IngestionJobRead:
    return await ingestion_service.get_job(job_id, db, user)


@router.get("/jobs/{job_id}/business-import", summary="Trạng thái ghi DB và lỗi theo dòng/cột")
async def business_import_report(job_id: int, db: DB, user: User) -> dict[str, Any]:
    from app.modules.ingestion.services.business_imports import import_report

    return await import_report(job_id, db, user)


@router.get(
    "/jobs/{job_id}/business-import/preview",
    summary="Xem kế hoạch nhập nghiệp vụ và lỗi tham chiếu",
    response_model=BusinessImportPreview,
    response_model_exclude_none=True,
)
async def business_import_preview(job_id: int, db: DB, user: User) -> dict[str, Any]:
    from app.modules.ingestion.services.business_imports import import_preview

    return await import_preview(job_id, db, user)


@router.post(
    "/uploads",
    response_model=IngestionJobRead,
    status_code=202,
    summary="Tải file lên để kiểm tra và lưu vào Bronze",
    description=(
        "Nhân viên chọn bộ dữ liệu đã có bằng dataset_id. "
        "Data Admin có thể đăng ký bộ mới bằng dataset_name và domain. "
        "Không gửi thông tin tạo bộ mới khi đã chọn dataset_id."
    ),
)
async def upload_ingestion(
    db: DB,
    user: User,
    file: Annotated[UploadFile, File(description="File CSV, XLSX hoặc XLSM")],
    dataset_id: Annotated[
        int | None,
        Form(gt=0, description="Bộ dữ liệu đã chọn trên giao diện; bỏ trống khi tạo mới"),
    ] = None,
    parser_options: Annotated[str, Form(description="Tùy chọn đọc file dưới dạng JSON")] = "{}",
    dataset_name: Annotated[
        str | None, Form(min_length=1, max_length=200, description="Tên bộ dữ liệu mới")
    ] = None,
    description: Annotated[
        str | None, Form(max_length=4000, description="Mô tả bộ dữ liệu mới")
    ] = None,
    domain: Annotated[
        UploadDomain | None,
        Form(description="Lĩnh vực bắt buộc khi Data Admin đăng ký bộ mới"),
    ] = None,
    import_options: Annotated[
        str | None,
        Form(
            description="JSON nghiệp vụ: import_type, version, context, field_mapping, ignored_columns, date_format, blank_update"
        ),
    ] = None,
) -> IngestionJobRead:
    return await uploads_service.upload_file(
        db,
        user,
        file,
        dataset_id,
        parser_options,
        dataset_name,
        description,
        domain,
        import_options,
    )


@router.get("/import-types", summary="Quy định nhập file nghiệp vụ theo quyền")
async def import_types(user: User) -> list[dict[str, Any]]:
    from app.modules.ingestion.business_imports import CONTEXT_FIELDS, CONTRACTS
    from app.modules.ingestion.services.access import upload_domains
    from app.modules.ingestion.services.dataset_policy import workflow_target_available

    allowed = upload_domains(user)
    return [
        {
            **c.describe(include_validation=True),
            "enabled": c.enabled and workflow_target_available(c),
            "context_fields": CONTEXT_FIELDS.get(c.name, ()),
            "allowed_write_modes": c.allowed_write_modes,
            "default_write_mode": c.default_write_mode,
        }
        for c in CONTRACTS.values()
        if allowed is None or c.domain in allowed
    ]


class ImportLayoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: UploadDomain
    columns: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        min_length=1, max_length=500
    )
    dataset_id: int | None = Field(default=None, gt=0)
    options: ImportOptions
    source_type: SourceKind | None = None
    column_kinds: dict[str, str] = Field(default_factory=dict, max_length=500)


@router.post("/imports/academic-workbook", summary="Xem trước workbook Sinh viên, lớp và đăng ký")
async def academic_workbook(
    db: DB, user: User, file: Annotated[UploadFile, File()]
) -> dict[str, Any]:
    from app.modules.ingestion.services.academic_workbook import preview_workbook

    return await preview_workbook(file, db, user)


@router.post("/imports/academic-workbook/confirm", summary="Xác nhận tạo danh mục workbook Đào tạo")
async def confirm_academic_workbook(
    db: DB,
    user: User,
    file: Annotated[UploadFile, File()],
    destinations: Annotated[str, Form(max_length=1500)],
) -> dict[str, Any]:
    from app.modules.ingestion.services.academic_workbook import invalid, preview_workbook

    try:
        dataset_ids = TypeAdapter(
            dict[str, Annotated[int, Field(gt=0, strict=True)]]
        ).validate_json(destinations)
    except ValidationError:
        await file.close()
        raise invalid("Bộ dữ liệu tiếp nhận theo từng bước không hợp lệ.") from None
    return await preview_workbook(file, db, user, dataset_ids=dataset_ids)


@router.get("/imports/quality-review/{dataset_id}")
async def quality_review_availability(
    dataset_id: int, db: DB, user: User, workflow: str = "academic_course"
) -> dict[str, bool | list[str]]:
    from app.modules.ingestion.services.access import upload_domains
    from app.repositories.staff_dataset_repo import get_dataset
    from app.shared.publication_capabilities import enabled_capability

    domains = upload_domains(user)
    capability = enabled_capability(workflow, dataset_id)
    if capability is None:
        return {"eligible": False}
    dataset = await get_dataset(db, dataset_id, domains)
    eligible = (
        dataset is not None
        and dataset.domain == capability.domain
        and (dataset.upload_import_types is None or workflow in dataset.upload_import_types)
    )
    return (
        {"eligible": True, "isolatable_fields": sorted(capability.isolatable_fields)}
        if eligible
        else {"eligible": False}
    )


@router.post(
    "/imports/file-layout", response_model=UploadFileLayout, response_model_exclude_unset=True
)
async def import_file_layout(
    user: User,
    db: DB,
    file: Annotated[UploadFile, File()],
    domain: Annotated[UploadDomain, Form()],
    parser_options: Annotated[str, Form()] = "{}",
    import_options: Annotated[str | None, Form()] = None,
    dataset_id: Annotated[int | None, Form(gt=0)] = None,
) -> UploadFileLayout:
    from app.modules.ingestion.business_imports import (
        ImportValidationError,
        contract_for,
        fingerprint,
    )
    from app.modules.ingestion.services.access import upload_domains
    from app.modules.ingestion.services.dataset_policy import require_upload_workflow
    from app.modules.ingestion.services.mapping_configuration import (
        destination_scope,
        invalid_configuration,
    )
    from app.modules.ingestion.services.reference_preview import scan_import_issues
    from app.modules.ingestion.services.upload_layout import read_upload_layout
    from app.modules.ingestion.services.upload_parser import file_type, parse_options
    from app.modules.ingestion.services.value_issue_groups import ValueIssueGroups
    from app.repositories.import_mapping_repo import revisions
    from app.shared.async_io import run_io
    from app.shared.quality_policy import QualityEvidenceBuilder

    try:
        allowed = upload_domains(user)
        if allowed is not None and domain not in allowed:
            from app.core.exceptions import AppException

            raise AppException(
                "Bạn không có quyền trong lĩnh vực này",
                code="UPLOAD_DOMAIN_FORBIDDEN",
                status_code=403,
            )
        _, source_type = file_type(file.filename)
        parser = parse_options(parser_options, source_type)
        options = (
            ImportOptions.model_validate_json(import_options).intake_defaults()
            if import_options
            else None
        )
        contract = contract_for(options, domain) if options else None
        revision = None
        source_system_id = None
        if contract is not None:
            require_upload_workflow(contract)
        if dataset_id is not None and contract:
            scope, configured = await destination_scope(
                db, user, dataset_id, source_type, contract.name
            )
            if configured != contract:
                raise invalid_configuration()
            source_system_id = scope.source_system_id
            rows = await revisions(db, scope)
            revision = rows[0] if rows else None
        layout = await run_io(
            read_upload_layout,
            file.file,
            source_type,
            parser,
            contract=contract,
            import_options=options,
            mapping_revision=revision,
        )
        if contract is not None and options is not None and layout.columns:
            issues = []
            groups = ValueIssueGroups(contract)
            evidence = QualityEvidenceBuilder(
                stage="PREFLIGHT",
                visible_fields=frozenset(
                    field.name for field in contract.fields if not field.private
                ),
            )
            rows_seen = 0

            def count_record() -> None:
                nonlocal rows_seen
                rows_seen += 1

            def collect(item: dict[str, Any]) -> None:
                groups.add(item)
                evidence.add(item)
                if len(issues) < 200:
                    issues.append(item)

            returned_issues = await scan_import_issues(
                db,
                contract,
                options,
                layout,
                revision,
                stream=file.file,
                source_type=source_type,
                parser=parser,
                source_system_id=source_system_id,
                on_issue=collect,
                on_record=count_record,
                check_display_bounds=True,
            )
            for item in returned_issues:
                collect(item)
            layout.quality_evidence = evidence.report(
                rows_read=rows_seen if rows_seen else None,
                rows_valid=rows_seen - len(evidence.actions.get("QUARANTINE", set()))
                if rows_seen and not evidence.blocking_groups
                else None,
                binding={
                    "mapping_revision": revision.get("revision", 0) if revision else 0,
                    "contract_fingerprint": fingerprint(contract.describe()),
                },
            )
            layout.reference_issues = [
                item for item in issues if item["code"] not in ROW_VALUE_ISSUE_CODES
            ]
            layout.value_issues = [item for item in issues if item["code"] in ROW_VALUE_ISSUE_CODES]
            layout.value_issue_groups = groups.summaries()
            layout.value_issue_groups_truncated = groups.truncated
        return layout
    except (ValidationError, ImportValidationError):
        raise invalid_configuration() from None
    finally:
        await file.close()


@router.post("/imports/workbook-plan", summary="Nhận diện và lập kế hoạch nạp workbook")
async def import_workbook_plan(
    db: DB,
    user: User,
    file: Annotated[UploadFile, File()],
    parser_options: Annotated[str, Form()] = "{}",
    dataset_id: Annotated[int | None, Form(gt=0)] = None,
    selections: Annotated[str | None, Form()] = None,
    batch_id: Annotated[UUID | None, Form()] = None,
    plan_digest: Annotated[str | None, Form(pattern=r"^[0-9a-f]{64}$")] = None,
) -> dict[str, Any]:
    from app.modules.ingestion.business_imports import CONTRACTS, fingerprint
    from app.modules.ingestion.services.access import upload_domains
    from app.modules.ingestion.services.mapping_configuration import destination_scope
    from app.modules.ingestion.services.upload_parser import file_type, parse_options
    from app.modules.ingestion.services.workbook_batches import confirm_batch, prepare_batch
    from app.modules.ingestion.services.workbook_plan import (
        MAX_SHEETS,
        WorkbookSelection,
        discover_workbook,
        invalid_workbook_plan,
    )
    from app.repositories.import_mapping_repo import revisions, workbook_revisions
    from app.repositories.staff_dataset_repo import get_dataset
    from app.shared.async_io import run_io

    try:
        allowed = upload_domains(user)
        _, source_type = file_type(file.filename)
        parser = parse_options(parser_options, source_type)
        parser = {
            key: value for key, value in parser.items() if key not in {"sheet_name", "sheet_names"}
        }
        if selections is not None:
            if source_type != "EXCEL":
                raise invalid_workbook_plan("Hãy chọn tệp Excel để lập kế hoạch nhiều sheet.")
            try:
                choices = TypeAdapter(
                    Annotated[list[WorkbookSelection], Field(min_length=1, max_length=MAX_SHEETS)]
                ).validate_json(selections)
            except ValidationError:
                raise invalid_workbook_plan("Kế hoạch chọn sheet không hợp lệ.") from None
            if batch_id is not None or plan_digest is not None:
                if batch_id is None or plan_digest is None:
                    raise invalid_workbook_plan("Cần mã batch và xác nhận kế hoạch.")
                return await confirm_batch(db, user, file, parser, choices, batch_id, plan_digest)
            return await prepare_batch(db, user, file, parser, choices)
        if batch_id is not None or plan_digest is not None:
            raise invalid_workbook_plan("Cần danh sách sheet đã chọn.")
        contracts = [c for c in CONTRACTS.values() if allowed is None or c.domain in allowed]
        other_contracts = []
        configured = {}
        destination_revisions = None
        if dataset_id is not None:
            dataset = await get_dataset(db, dataset_id, allowed)
            if dataset is None:
                raise invalid_workbook_plan("Bộ dữ liệu tiếp nhận không khả dụng.")
            scoped_contracts = [
                c
                for c in contracts
                if c.domain == dataset.domain
                and (dataset.upload_import_types is None or c.name in dataset.upload_import_types)
            ]
            other_contracts = [c for c in contracts if c not in scoped_contracts]
            contracts = scoped_contracts
            for contract in contracts:
                if contract.enabled:
                    scope, _ = await destination_scope(
                        db, user, dataset_id, source_type, contract.name
                    )
                    rows = await revisions(db, scope, limit=1)
                    if rows:
                        configured[contract.name] = rows[0]
        else:
            destination_revisions = await workbook_revisions(
                db,
                allowed,
                {c.name: fingerprint(c.describe()) for c in contracts if c.enabled},
                source_type,
            )
        return await run_io(
            discover_workbook,
            file.file,
            parser,
            contracts,
            configured,
            destination_revisions,
            source_type,
            [c for c in CONTRACTS.values() if c.domain not in allowed]
            if allowed is not None
            else None,
            other_contracts,
            scoped_destination=dataset_id is not None,
        )
    finally:
        await file.close()


@router.get("/imports/workbook-batches/{batch_id}", summary="Tiến độ batch workbook")
async def import_workbook_batch_status(batch_id: UUID, db: DB, user: User) -> dict[str, Any]:
    from app.modules.ingestion.services.workbook_batches import batch_status

    return await batch_status(db, user, batch_id)


@router.get("/imports/faculties", summary="Danh mục khoa của luồng nạp Đào tạo")
async def list_faculties(
    db: DB,
    user: User,
    dataset_id: Annotated[int, Query(gt=0)],
    workflow: Annotated[Literal["academic_faculty", "academic_major"], Query()],
    q: Annotated[str, Query(max_length=150)] = "",
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[dict[str, str]]:
    from sqlalchemy import or_, select

    from app.modules.ingestion.services.mapping_configuration import destination_scope
    from app.modules.users.contracts import Faculty

    await destination_scope(db, user, dataset_id, "EXCEL", workflow)
    columns = (Faculty.faculty_code, Faculty.faculty_name, Faculty.status)
    term = q.strip()
    stmt = select(*columns).order_by(Faculty.faculty_code).offset(offset).limit(25)
    if term:
        stmt = stmt.where(
            or_(
                Faculty.faculty_code.icontains(term, autoescape=True),
                Faculty.faculty_name.icontains(term, autoescape=True),
            )
        )
    return [
        {"code": code, "name": name, "status": status}
        for code, name, status in await db.execute(stmt)
    ]


@router.get("/imports/references", summary="Tra cứu danh mục tham chiếu của bộ dữ liệu")
async def import_reference_catalog(
    user: User,
    db: DB,
    dataset_id: Annotated[int, Query(gt=0)],
    source_type: SourceKind,
    workflow: str,
    field: Annotated[str, Query(max_length=100)],
    q: Annotated[str, Query(min_length=1, max_length=150)],
) -> list[dict[str, str]]:
    from app.modules.ingestion.services.mapping_configuration import destination_scope
    from app.modules.ingestion.services.reference_preview import search_reference_catalog

    scope, contract = await destination_scope(db, user, dataset_id, source_type, workflow)
    return await search_reference_catalog(
        db, contract, field, q, source_system_id=scope.source_system_id
    )


@router.post("/imports/analyze", summary="Kiểm tra ánh xạ tiêu đề, chưa ghi dữ liệu")
async def analyze_import_layout(request: ImportLayoutRequest, user: User, db: DB) -> dict[str, Any]:
    from app.core.exceptions import AppException
    from app.modules.ingestion.business_imports import (
        CONTRACTS,
        ImportValidationError,
        contract_for,
        fingerprint,
        inspect_layout,
    )
    from app.modules.ingestion.services.access import upload_domains

    allowed = upload_domains(user)
    if allowed is not None and request.domain not in allowed:
        raise AppException(
            "Bạn không có quyền trong lĩnh vực này", code="UPLOAD_DOMAIN_FORBIDDEN", status_code=403
        )
    dataset_policy = None
    dataset = None
    if request.dataset_id is not None:
        from app.modules.ingestion.services.dataset_policy import resolve_import_type
        from app.repositories.staff_dataset_repo import get_dataset

        dataset = await get_dataset(db, request.dataset_id, allowed)
        if dataset is None or dataset.domain != request.domain:
            raise AppException(
                "Bộ dữ liệu tiếp nhận không khả dụng.",
                code="UPLOAD_DATASET_INVALID",
                status_code=422,
            )
        dataset_policy = dataset.upload_import_types
        resolve_import_type(dataset_policy, request.options.import_type)
    try:
        contract = contract_for(request.options, request.domain)
    except ImportValidationError as exc:
        raise AppException(
            "Cần bổ sung hoặc xác nhận ánh xạ", code=str(exc), status_code=422, details=exc.report()
        ) from None
    from app.modules.ingestion.mapping_engine import resolve
    from app.modules.ingestion.reference_lookup import reference_workflow_mismatch
    from app.modules.ingestion.services.dataset_policy import require_upload_workflow
    from app.modules.ingestion.services.mapping_configuration import selected_configuration
    from app.repositories.import_mapping_repo import MappingScope, revisions

    require_upload_workflow(contract)
    config = {}
    if dataset is not None and request.source_type:
        scope = MappingScope.from_dataset(
            dataset, request.source_type, contract.name, fingerprint(contract.describe())
        )
        rows = await revisions(db, scope)
        config = selected_configuration(rows[0] if rows else None, request.columns)
    layout = resolve(
        contract, request.columns, request.options.intake_defaults(), config, request.column_kinds
    )
    mapping, errors = layout.mapping, layout.issues
    if request.options.processing_mode != "bronze_only":
        supplied = (
            mapping.keys() | request.options.context.keys() | dict(contract.fixed_values).keys()
        )
        errors.extend(
            {"code": "IMPORT_COLUMN_REQUIRED", "field": field}
            for field in contract.required_on_intake
            if field not in supplied and not any(item.get("field") == field for item in errors)
        )
    if request.options.processing_mode != "bronze_only":
        mismatch = reference_workflow_mismatch(contract, request.columns, mapping)
        if mismatch is not None:
            report = ImportValidationError([mismatch]).report()
            raise AppException(
                "Cấu trúc tệp phù hợp với một công việc nghiệp vụ khác.",
                code=report["code"],
                status_code=422,
                details={
                    **report,
                    "field_mapping": mapping,
                    "suggested_workflow": mismatch["suggested_workflow_label"],
                },
            )
    if errors or layout.bronze_only:
        matches = [
            other.label
            for other in CONTRACTS.values()
            if other.domain == request.domain
            and other.enabled
            and other.name != contract.name
            and (dataset_policy is None or other.name in dataset_policy)
            and not inspect_layout(other, request.columns, ImportOptions(import_type=other.name))[1]
        ]
        if not errors and len(matches) == 1:
            errors.extend(
                {"code": "IMPORT_MAPPING_REQUIRED", "field": None, "column": name}
                for name in layout.bronze_only
            )
        if errors:
            report = ImportValidationError(errors).report()
            raise AppException(
                "Cần bổ sung hoặc xác nhận ánh xạ",
                code=report["code"],
                status_code=422,
                details={
                    **report,
                    "field_mapping": mapping,
                    "suggestions": layout.suggestions,
                    "mapping_revision": config.get("revision"),
                    "extensions": layout.extensions,
                    "bronze_only": layout.bronze_only,
                    "suggested_workflow": matches[0] if len(matches) == 1 else None,
                },
            )
    return {
        "status": "MAPPED",
        "field_mapping": mapping,
        "contract": contract.describe(include_validation=True),
        "extensions": layout.extensions,
        "bronze_only": layout.bronze_only,
        "mapping_revision": config.get("revision"),
        "layout_fingerprint": fingerprint(request.model_dump(mode="json")),
    }


class ConfirmMappingProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    columns: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        min_length=1, max_length=500
    )
    options: ImportOptions
    revision: int = Field(ge=0)


@router.get("/mapping/{dataset_id}/{source_type}/{workflow}", summary="Lịch sử cấu hình ánh xạ")
async def mapping_history(
    dataset_id: int,
    source_type: SourceKind,
    workflow: str,
    db: DB,
    user: Admin,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[dict[str, Any]]:
    from app.modules.ingestion.services.mapping_configuration import destination_scope
    from app.repositories.import_mapping_repo import revisions

    scope, _ = await destination_scope(db, user, dataset_id, source_type, workflow)
    return await revisions(db, scope, limit=20, offset=offset)


@router.get("/mapping/value-requests")
async def list_pending_value_mapping_scopes(
    db: DB, user: Admin, offset: Annotated[int, Query(ge=0)] = 0
) -> list[dict[str, Any]]:
    return await pending_value_mapping_scopes(db, offset)


@router.get("/mapping/{dataset_id}/{source_type}/{workflow}/value-requests")
async def list_value_mapping_requests(
    dataset_id: int, source_type: SourceKind, workflow: str, db: DB, user: Admin
) -> list[dict[str, Any]]:
    return await value_mapping_requests(db, user, dataset_id, source_type, workflow)


@router.post("/mapping/{dataset_id}/{source_type}/{workflow}/value-requests", status_code=201)
async def propose_value_mapping(
    dataset_id: int,
    source_type: SourceKind,
    workflow: str,
    request: ValueMappingProposal,
    db: DB,
    user: User,
) -> dict[str, Any]:
    return await value_mapping_requests(
        db, user, dataset_id, source_type, workflow, proposal=request
    )


@router.patch("/mapping/{dataset_id}/{source_type}/{workflow}/value-requests/{request_id}")
async def review_value_mapping(
    dataset_id: int,
    source_type: SourceKind,
    workflow: str,
    request_id: int,
    request: ValueMappingReview,
    db: DB,
    user: Admin,
) -> dict[str, Any]:
    return await value_mapping_requests(
        db, user, dataset_id, source_type, workflow, review=request, request_id=request_id
    )


@router.put("/mapping/{dataset_id}/{source_type}/{workflow}", summary="Quản trị cấu hình ánh xạ")
async def update_mapping(
    dataset_id: int,
    source_type: SourceKind,
    workflow: str,
    request: MappingSettings,
    db: DB,
    user: Admin,
) -> dict[str, int]:
    from app.modules.ingestion.services.mapping_configuration import (
        destination_scope,
        validate_settings,
    )
    from app.repositories import import_mapping_repo as repository

    scope, contract = await destination_scope(db, user, dataset_id, source_type, workflow)
    await repository.lock_configuration(db, scope)
    rows = await repository.revisions(db, scope)
    previous = rows[0] if rows else {}
    check_mapping_revision(request.revision, previous)
    settings = validate_settings(contract, request, previous.get("configuration", {}))
    revision = await repository.append_revision(
        db, scope, settings, str(user["sub"]), request.reason
    )
    await db.commit()
    return {"revision": revision}


@router.post(
    "/mapping/{dataset_id}/{source_type}/{workflow}/profiles",
    summary="Xác nhận tái sử dụng ánh xạ cột",
)
async def confirm_mapping_profile(
    dataset_id: int,
    source_type: SourceKind,
    workflow: str,
    request: ConfirmMappingProfile,
    db: DB,
    user: User,
) -> dict[str, int]:
    from app.modules.ingestion.business_imports import (
        ImportValidationError,
        contract_for,
    )
    from app.modules.ingestion.mapping_engine import (
        layout_fingerprint,
        layout_key,
        normalized_name,
        resolve,
    )
    from app.modules.ingestion.services.mapping_configuration import (
        destination_scope,
        invalid_configuration,
        selected_configuration,
    )
    from app.repositories import import_mapping_repo as repository

    scope, contract = await destination_scope(db, user, dataset_id, source_type, workflow)
    try:
        if contract_for(request.options, scope.domain) != contract:
            raise invalid_configuration()
    except ImportValidationError:
        raise invalid_configuration() from None
    keys = layout_key(request.columns)
    if not all(keys) or len(keys) != len(set(keys)):
        raise invalid_configuration()
    await repository.lock_configuration(db, scope)
    rows = await repository.revisions(db, scope)
    previous = rows[0] if rows else {}
    check_mapping_revision(request.revision, previous)
    config = selected_configuration(previous, request.columns)
    layout = resolve(contract, request.columns, request.options, config)
    if layout.issues:
        raise invalid_configuration()
    settings = dict(previous.get("configuration", {}))
    profiles = dict(settings.get("profiles", {}))
    key = layout_fingerprint(request.columns)
    ignored = set(config.get("profile_ignored", []))
    ignored.update(normalized_name(column) for column in request.options.ignored_columns)
    profiles[key] = {
        "columns": request.columns,
        "fields": layout.mapping,
        "ignored": [
            column
            for column in request.columns
            if normalized_name(column) in ignored and column not in layout.mapping.values()
        ],
    }
    settings["profiles"] = profiles
    revision = await repository.append_revision(
        db, scope, settings, str(user["sub"]), "PROFILE_CONFIRMED"
    )
    await db.commit()
    return {"revision": revision}


def check_mapping_revision(expected: int, previous: dict[str, Any]) -> None:
    from app.core.exceptions import AppException

    if expected != previous.get("revision", 0):
        raise AppException(
            "Cấu hình đã thay đổi. Hãy kiểm tra lại.",
            code="IMPORT_CONFIGURATION_STALE",
            status_code=409,
        )
