"""Chọn bộ dữ liệu khi tải file và đăng ký bộ dữ liệu Bronze mới."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, require_role
from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.dependencies import get_db
from app.modules.datasources.models import DataLayer, Dataset, SourceSystem
from app.modules.datasources.schemas import DatasetRead, SourceSystemRead
from app.modules.staff.contracts import datasets as datasets_service
from app.repositories import dataset_health_repo, staff_dataset_repo
from app.repositories.dataset_health_repo import DatasetHealthResponse
from app.repositories.dataset_ownership_repo import default_dataset_owner, set_dataset_owner
from app.repositories.department_access_repo import active_departments

router = APIRouter(tags=["datasets"])
DB = Annotated[AsyncSession, Depends(get_db)]
User = Annotated[dict[str, Any], Depends(get_current_user)]
Admin = Annotated[dict[str, Any], Depends(require_role(RoleCode.DATA_ADMIN))]


class DatasetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    dataset_code: str = Field(min_length=1, max_length=100)
    dataset_name: str = Field(min_length=1, max_length=200)
    domain: Literal["hr", "academic", "admissions"]
    source_system_id: int = Field(gt=0)
    description: str | None = Field(default=None, max_length=4000)


@router.get("/source-systems", response_model=list[SourceSystemRead], summary="Chọn hệ thống nguồn")
async def list_source_systems(db: DB, _admin: Admin) -> list[SourceSystem]:
    return list(await db.scalars(select(SourceSystem).where(SourceSystem.is_active.is_(True))))


@router.get("/datasets", response_model=list[DatasetRead], summary="Chọn bộ dữ liệu để tải file")
async def list_datasets(
    db: DB,
    user: User,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    search: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    domain: Literal["hr", "academic", "admissions"] | None = None,
) -> list[DatasetRead]:
    return await datasets_service.list_datasets(db, user, limit, offset, search, domain)


class DatasetStats(BaseModel):
    active: int


@router.get("/datasets/stats", response_model=DatasetStats)
async def dataset_stats(db: DB, _admin: Admin) -> DatasetStats:
    return DatasetStats(active=await staff_dataset_repo.count_active_datasets(db))


@router.get(
    "/datasets/health",
    response_model=DatasetHealthResponse,
    summary="Tình trạng mọi bộ dữ liệu: lần nạp, số dòng, lỗi mở",
)
async def dataset_health(db: DB, _admin: Admin) -> DatasetHealthResponse:
    """Bộ cần chú ý đứng trước: có lỗi, lâu chưa cập nhật, chưa từng có dữ liệu."""
    return await dataset_health_repo.dataset_health(db)


@router.get(
    "/datasets/{dataset_id}",
    response_model=DatasetRead,
    summary="Chi tiết bộ dữ liệu được phép tải file",
)
async def get_dataset(dataset_id: Annotated[int, Path(gt=0)], db: DB, user: User) -> DatasetRead:
    return await datasets_service.get_dataset(dataset_id, db, user)


@router.post(
    "/datasets", response_model=DatasetRead, status_code=201, summary="Đăng ký bộ dữ liệu Bronze"
)
async def create_dataset(request: DatasetCreate, db: DB, _admin: Admin) -> Dataset:
    source = await db.get(SourceSystem, request.source_system_id)
    layer = await db.scalar(select(DataLayer).where(DataLayer.layer_code == "BRONZE"))
    if source is None or not source.is_active or layer is None:
        raise AppException(
            "Hệ thống nguồn hoặc tầng Bronze chưa sẵn sàng",
            code="DATASET_SOURCE_INVALID",
            status_code=422,
        )
    dataset = Dataset(
        **request.model_dump(),
        data_layer_id=layer.data_layer_id,
        owner_department_id=await default_dataset_owner(
            db, request.domain, source.owner_department_id
        ),
        status="ACTIVE",
    )
    db.add(dataset)
    try:
        await db.commit()
        await db.refresh(dataset)
    except IntegrityError:
        await db.rollback()
        raise AppException(
            "Mã bộ dữ liệu đã tồn tại hoặc thông tin không hợp lệ",
            code="DATASET_CONFLICT",
            status_code=409,
        ) from None
    return dataset


class DatasetOwnership(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_department_id: int = Field(gt=0)
    expected_owner_department_id: int | None


@router.get("/dataset-owner-departments")
async def owner_departments(db: DB, _admin: Admin) -> list[dict[str, Any]]:
    return await active_departments(db)


@router.patch("/datasets/{dataset_id}/ownership", response_model=DatasetRead)
async def update_ownership(
    dataset_id: Annotated[int, Path(gt=0)], request: DatasetOwnership, db: DB, _admin: Admin
) -> Dataset:
    return await set_dataset_owner(
        db, dataset_id, request.owner_department_id, request.expected_owner_department_id
    )


class DatasetMetadataUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    description: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] | None
    ) = None
    expected_dataset_name: str
    expected_description: str | None
    upload_import_types: list[str] | None = Field(default=None, max_length=50)
    expected_upload_import_types: list[str] | None = Field(default=None, max_length=50)

    @model_validator(mode="after")
    def check_policy_revision(self):
        if ("upload_import_types" in self.model_fields_set) != (
            "expected_upload_import_types" in self.model_fields_set
        ):
            raise ValueError("Cần gửi cùng cấu hình nhập liệu trước và sau khi sửa")
        return self


@router.patch("/datasets/{dataset_id}", response_model=DatasetRead)
async def update_dataset_metadata(
    dataset_id: Annotated[int, Path(gt=0)],
    request: DatasetMetadataUpdate,
    db: DB,
    _admin: Admin,
) -> Dataset:
    dataset = await db.scalar(
        select(Dataset)
        .join(DataLayer, DataLayer.data_layer_id == Dataset.data_layer_id)
        .where(
            Dataset.dataset_id == dataset_id,
            Dataset.domain.in_(("hr", "academic", "admissions")),
            DataLayer.layer_code == "BRONZE",
        )
        .with_for_update(of=Dataset)
    )
    if dataset is None:
        raise AppException("Không tìm thấy bộ dữ liệu", code="DATASET_NOT_FOUND", status_code=404)
    if (dataset.dataset_name, dataset.description) != (
        request.expected_dataset_name,
        request.expected_description,
    ):
        raise AppException(
            "Thông tin bộ dữ liệu đã thay đổi. Hãy tải lại và kiểm tra trước khi lưu.",
            code="DATASET_METADATA_CONFLICT",
            status_code=409,
        )
    if "upload_import_types" in request.model_fields_set:
        from app.modules.ingestion.contracts.business_imports import available_workflows

        if dataset.upload_import_types != request.expected_upload_import_types:
            raise AppException(
                "Cấu hình nhập liệu đã thay đổi. Hãy tải lại trước khi lưu.",
                code="DATASET_METADATA_CONFLICT",
                status_code=409,
            )
        requested = request.upload_import_types
        if requested is not None and (
            len(requested) != len(set(requested))
            or not set(requested).issubset(available_workflows(dataset.domain))
        ):
            raise AppException(
                "Có loại dữ liệu không được hỗ trợ trong lĩnh vực này.",
                code="DATASET_WORKFLOW_MISMATCH",
                status_code=422,
            )
        dataset.upload_import_types = requested
    dataset.dataset_name = request.dataset_name
    dataset.description = request.description
    dataset.updated_at = func.now()
    await db.flush()
    await db.refresh(dataset, attribute_names=["updated_at"])
    return dataset
