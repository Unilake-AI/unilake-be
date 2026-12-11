"""Dashboard phòng Nhân sự cho HR_STAFF: việc cần làm, hồ sơ thiếu, phân công cần rà soát."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.core.exceptions import AppException
from app.core.roles import DATA_WRITE_ROLES, RoleCode
from app.dependencies import get_db
from app.repositories import hr_dashboard_repo as repository
from app.repositories.department_access_repo import active_department_choices
from app.shared.hr_dashboard import HrAssignmentAlerts, HrDashboard, HrProfileQuality

router = APIRouter(prefix="/hr/dashboard", tags=["hr-dashboard"])
HR_DEPARTMENT = "PNS"


async def dashboard_db(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AsyncIterator[AsyncSession]:
    try:
        yield db
    except SQLAlchemyError:
        raise AppException(
            "Không thể đọc số liệu nhân sự", code="HR_DASHBOARD_UNAVAILABLE", status_code=503
        ) from None


DB = Annotated[AsyncSession, Depends(dashboard_db)]
User = Annotated[dict[str, Any], Depends(get_current_user)]


async def hr_departments(db: DB, user: User) -> tuple[int, ...] | None:
    """Phòng Nhân sự mà nhân viên đang được phân công; quản trị dữ liệu xem mọi phòng."""
    roles = set(user.get("roles", []))
    if not DATA_WRITE_ROLES.isdisjoint(roles):
        return None
    if RoleCode.HR_STAFF not in roles:
        raise AppException(
            "Chỉ nhân viên phòng Nhân sự được xem dashboard này",
            code="HR_DASHBOARD_SCOPE_REQUIRED",
            status_code=403,
        )
    rows = await active_department_choices(db, int(user["sub"]))
    departments = tuple(
        row["department_id"] for row in rows if row["department_code"] == HR_DEPARTMENT
    )
    if not departments:
        raise AppException(
            "Tài khoản chưa được phân công vào phòng Nhân sự",
            code="HR_DASHBOARD_SCOPE_REQUIRED",
            status_code=403,
        )
    return departments


Departments = Annotated[tuple[int, ...] | None, Depends(hr_departments)]


class StaffHrFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(
        default=None, gt=0, description="Chỉ tính nhân sự nạp từ bộ dữ liệu này."
    )


class StaffHrPageFilters(StaffHrFilters):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=100_000)


class StaffHrAlertFilters(StaffHrPageFilters):
    horizon_days: int = Field(
        default=60, ge=7, le=180, description="Cảnh báo phân công hết hạn trong số ngày này."
    )


@router.get(
    "/overview",
    response_model=HrDashboard,
    summary="Việc cần làm: hồ sơ cần bổ sung và phân công cần rà soát",
)
async def hr_staff_overview(
    db: DB,
    departments: Departments,
    filters: Annotated[StaffHrFilters, Query()],
    response: Response,
) -> HrDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await repository.staff_overview(db, departments, filters.dataset_id, repository.today())


@router.get(
    "/profile-quality",
    response_model=HrProfileQuality,
    summary="Hồ sơ thiếu thông tin: theo trường và danh sách người cần bổ sung",
)
async def hr_staff_profile_quality(
    db: DB,
    departments: Departments,
    filters: Annotated[StaffHrPageFilters, Query()],
    response: Response,
) -> HrProfileQuality:
    response.headers["Cache-Control"] = "no-store"
    return await repository.staff_profile_quality(
        db,
        departments,
        filters.dataset_id,
        repository.today(),
        limit=filters.limit,
        offset=filters.offset,
    )


@router.get(
    "/assignment-alerts",
    response_model=HrAssignmentAlerts,
    summary="Phân công cần rà soát, xếp theo mức khẩn cấp",
)
async def hr_staff_assignment_alerts(
    db: DB,
    departments: Departments,
    filters: Annotated[StaffHrAlertFilters, Query()],
    response: Response,
) -> HrAssignmentAlerts:
    response.headers["Cache-Control"] = "no-store"
    return await repository.staff_assignment_alerts(
        db,
        departments,
        filters.dataset_id,
        repository.today(),
        horizon_days=filters.horizon_days,
        limit=filters.limit,
        offset=filters.offset,
    )
