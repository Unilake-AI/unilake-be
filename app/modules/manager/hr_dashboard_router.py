"""Dashboard phòng Nhân sự cho HR_MANAGER: cơ cấu, phân bổ, đội ngũ giảng viên."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app.modules.manager.dependencies import DB as DB  # noqa: TC001
from app.modules.manager.dependencies import Manager as Manager  # noqa: TC001
from app.repositories import hr_dashboard_repo as repository
from app.shared.hr_dashboard import HrDashboard

router = APIRouter(prefix="/hr/dashboard", tags=["hr-dashboard"])


class ManagerHrFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(
        default=None, gt=0, description="Chỉ tính nhân sự nạp từ bộ dữ liệu này."
    )


Filters = Annotated[ManagerHrFilters, Query()]


def _departments(manager: Manager) -> tuple[int, ...]:
    manager.require_scope("hr")
    return tuple(department for area, department in manager.scopes if area == "hr")


@router.get(
    "/workforce",
    response_model=HrDashboard,
    summary="Cơ cấu nhân sự: quy mô, trạng thái, giới tính, độ tuổi, thâm niên, tuyển mới",
)
async def hr_workforce(
    db: DB, manager: Manager, filters: Filters, response: Response
) -> HrDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await repository.manager_workforce(
        db, _departments(manager), filters.dataset_id, repository.today()
    )


@router.get(
    "/organization",
    response_model=HrDashboard,
    summary="Phân bổ nhân sự: đơn vị, cấp chức vụ, kiêm nhiệm, phân công sắp hết hạn",
)
async def hr_organization(
    db: DB, manager: Manager, filters: Filters, response: Response
) -> HrDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await repository.manager_organization(
        db, _departments(manager), filters.dataset_id, repository.today()
    )


@router.get(
    "/lecturers",
    response_model=HrDashboard,
    summary="Đội ngũ giảng viên: học vị, học hàm, lĩnh vực nghiên cứu, văn bằng",
)
async def hr_lecturers(
    db: DB, manager: Manager, filters: Filters, response: Response
) -> HrDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await repository.manager_lecturers(
        db, _departments(manager), filters.dataset_id, repository.today()
    )
