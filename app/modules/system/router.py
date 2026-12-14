"""API tình trạng hệ thống cho admin (chỉ đọc)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_role
from app.core.roles import DATA_WRITE_ROLES, RoleCode
from app.dependencies import get_db
from app.repositories.system_status_repo import (
    IngestionStatus,
    SystemStatus,
    ingestion_status,
    system_status,
)

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/status", summary="Tình trạng dịch vụ nền, Hỏi AI, nạp dữ liệu và phiên đăng nhập")
async def status(
    db: Annotated[AsyncSession, Depends(get_db)],
    _admin: Annotated[dict[str, Any], Depends(require_role(RoleCode.ADMIN))],
) -> SystemStatus:
    return await system_status(db)


@router.get(
    "/ingestion-status",
    summary="Hàng chờ, lỗi 24 giờ và lượt nạp theo ngày cho quản trị dữ liệu",
)
async def ingestion(
    db: Annotated[AsyncSession, Depends(get_db)],
    _data_admin: Annotated[dict[str, Any], Depends(require_role(*DATA_WRITE_ROLES))],
) -> IngestionStatus:
    return await ingestion_status(db)
