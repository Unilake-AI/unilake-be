"""Các tuyến API ingestion."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, require_role
from app.core.roles import RoleCode
from app.dependencies import get_db
from app.modules.ingestion.business_imports import ImportOptions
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
        "Chọn bộ dữ liệu đã có bằng dataset_id, hoặc tạo bộ mới bằng dataset_name. "
        "Với bộ mới, nhân viên có một lĩnh vực không cần nhập domain; hệ thống lấy từ quyền. "
        "Quản trị hoặc tài khoản nhiều lĩnh vực cần chọn domain hợp lệ. "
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
        Form(
            description="Chỉ cần chọn khi tạo mới và tài khoản có nhiều lĩnh vực hoặc là quản trị"
        ),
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

    allowed = upload_domains(user)
    return [
        {**c.describe(), "context_fields": CONTEXT_FIELDS.get(c.name, ())}
        for c in CONTRACTS.values()
        if allowed is None or c.domain in allowed
    ]


class ImportLayoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: UploadDomain
    columns: list[str] = Field(min_length=1, max_length=500)
    dataset_id: int | None = Field(default=None, gt=0)
    options: ImportOptions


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


@router.post("/imports/file-layout", response_model=UploadFileLayout)
async def import_file_layout(
    user: User,
    file: Annotated[UploadFile, File()],
    domain: Annotated[UploadDomain, Form()],
    parser_options: Annotated[str, Form()] = "{}",
) -> UploadFileLayout:
    from app.modules.ingestion.services.upload_layout import inspect_upload_file

    return await inspect_upload_file(file, domain, parser_options, user)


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
    mapping, errors = inspect_layout(contract, request.columns, request.options)
    if errors:
        matches = [
            other.label
            for other in CONTRACTS.values()
            if other.domain == request.domain
            and other.enabled
            and other.name != contract.name
            and (dataset_policy is None or other.name in dataset_policy)
            and not inspect_layout(other, request.columns, ImportOptions(import_type=other.name))[1]
        ]
        report = ImportValidationError(errors).report()
        raise AppException(
            "Cần bổ sung hoặc xác nhận ánh xạ",
            code=report["code"],
            status_code=422,
            details={
                **report,
                "field_mapping": mapping,
                "suggested_workflow": matches[0] if len(matches) == 1 else None,
            },
        )
    return {
        "status": "MAPPED",
        "field_mapping": mapping,
        "contract": contract.describe(),
        "layout_fingerprint": fingerprint(request.model_dump(mode="json")),
    }
