"""Nhận yêu cầu lấy quyền và lựa chọn cho màn hình nhân viên."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.core.roles import MANAGER_SCOPES
from app.dependencies import get_db
from app.modules.staff.schemas import StaffContext, StaffFileDetail, StaffFilePage, StaffFileStatus
from app.modules.staff.services import context
from app.repositories import staff_business_repo as business_data
from app.repositories import staff_file_repo as files

router = APIRouter(prefix="/staff", tags=["staff"])


@router.get("/context", response_model=StaffContext, summary="Quyền và lựa chọn cho màn hình STAFF")
async def staff_context(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> StaffContext:
    return await context.get_context(db, user)


DB = Annotated[AsyncSession, Depends(get_db)]
User = Annotated[dict[str, Any], Depends(get_current_user)]
Domain = Literal["hr", "academic", "admissions"]


def reader(user: dict, supervise: bool):
    return (
        {**user, "roles": [r for r in user["roles"] if r in MANAGER_SCOPES]} if supervise else user
    )


class WorkspaceFilters(BaseModel):
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    search: str | None = Field(default=None, max_length=150)
    status: str | None = Field(default=None, max_length=50)
    sort: str | None = Field(default=None, max_length=50)
    descending: bool = False
    quality_only: bool = False
    dataset_id: int | None = Field(default=None, gt=0)
    supervise: bool = False


Filters = Annotated[WorkspaceFilters, Query()]


@router.get("/business/{domain}")
async def business_overview(
    domain: Domain,
    db: DB,
    user: User,
    dataset_id: Annotated[int | None, Query(gt=0)] = None,
    supervise: bool = False,
):
    return await business_data.overview(db, reader(user, supervise), domain, dataset_id)


@router.get("/business/{domain}/{entity}")
async def business_page(domain: Domain, entity: str, db: DB, user: User, filters: Filters):
    return await business_data.page(db, reader(user, filters.supervise), domain, entity, filters)


@router.get("/business/{domain}/{entity}/{key}")
async def business_record(
    domain: Domain, entity: str, key: str, db: DB, user: User, filters: Filters
):
    return await business_data.page(
        db, reader(user, filters.supervise), domain, entity, filters, key=key
    )


@router.get("/business/{domain}/{entity}/{key}/relations/{related}")
async def business_relation(
    domain: Domain, entity: str, key: str, related: str, db: DB, user: User, filters: Filters
):
    return await business_data.page(
        db,
        reader(user, filters.supervise),
        domain,
        entity,
        filters,
        key=key,
        related=related,
    )


class FileFilters(WorkspaceFilters):
    processing_status: StaffFileStatus | None = None
    include_attempts: bool = False
    uploader: str | None = Field(default=None, max_length=100)
    uploaded_from: AwareDatetime | None = None
    uploaded_before: AwareDatetime | None = None


@router.get("/files/{domain}", response_model=StaffFilePage)
async def file_page(domain: Domain, db: DB, user: User, filters: Annotated[FileFilters, Query()]):
    return await files.page(db, reader(user, filters.supervise), domain, filters)


@router.get("/files/{domain}/{job_id}", response_model=StaffFileDetail)
async def file_detail(
    domain: Domain,
    job_id: Annotated[int, Path(gt=0)],
    db: DB,
    user: User,
    supervise: bool = False,
):
    return await files.detail(db, reader(user, supervise), domain, job_id)


@router.get("/files/{domain}/{job_id}/download")
async def file_download(domain: Domain, job_id: Annotated[int, Path(gt=0)], db: DB, user: User):
    return await files.download(db, user, domain, job_id)


@router.get("/batches/{domain}")
async def workbook_batches(domain: Domain, db: DB, user: User, filters: Filters):
    return await files.batches(db, user, domain, filters)
