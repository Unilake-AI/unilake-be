"""Dashboard phòng Nhân sự cho HR_MANAGER: cơ cấu, phân bổ, đội ngũ giảng viên."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app.modules.manager.dependencies import DB as DB  # noqa: TC001
from app.modules.manager.dependencies import Manager as Manager  # noqa: TC001
from app.repositories import hr_dashboard_detail_repo as detail
from app.repositories import hr_dashboard_repo as repository
from app.shared.hr_dashboard import (
    HrAssignmentAlerts,
    HrDashboard,
    HrLecturerPage,
    HrTeachingLoad,
)

router = APIRouter(prefix="/hr/dashboard", tags=["hr-dashboard"])


class ManagerHrFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: int | None = Field(
        default=None, gt=0, description="Chỉ tính nhân sự nạp từ bộ dữ liệu này."
    )


class LecturerFilters(ManagerHrFilters):
    semester_code: str | None = Field(
        default=None,
        min_length=1,
        max_length=30,
        description="Học kỳ để đếm số lớp giảng dạy; mặc định học kỳ đang diễn ra.",
    )


class LecturerListFilters(LecturerFilters):
    search: str | None = Field(default=None, max_length=100, description="Tìm theo mã hoặc họ tên.")
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=100_000)


class AlertFilters(ManagerHrFilters):
    horizon_days: int = Field(
        default=60, ge=7, le=180, description="Cảnh báo phân công hết hạn trong số ngày này."
    )
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=100_000)


class TeachingLoadFilters(LecturerFilters):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=100_000)


class TimelineFilters(ManagerHrFilters):
    months: int = Field(default=12, ge=3, le=24, description="Số tháng nhìn lại và nhìn tới.")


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
    summary="Đội ngũ giảng viên: học vị, học hàm, lĩnh vực nghiên cứu, đứng lớp",
)
async def hr_lecturers(
    db: DB,
    manager: Manager,
    filters: Annotated[LecturerFilters, Query()],
    response: Response,
) -> HrDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await repository.manager_lecturers(
        db, _departments(manager), filters.dataset_id, repository.today(), filters.semester_code
    )


@router.get(
    "/lecturers/list",
    response_model=HrLecturerPage,
    summary="Danh sách giảng viên đang công tác kèm học vị, học hàm, số lớp trong học kỳ",
)
async def hr_lecturer_list(
    db: DB,
    manager: Manager,
    filters: Annotated[LecturerListFilters, Query()],
    response: Response,
) -> HrLecturerPage:
    response.headers["Cache-Control"] = "no-store"
    return await repository.manager_lecturer_list(
        db,
        _departments(manager),
        filters.dataset_id,
        repository.today(),
        semester_code=filters.semester_code,
        search=filters.search,
        limit=filters.limit,
        offset=filters.offset,
    )


@router.get(
    "/assignment-alerts",
    response_model=HrAssignmentAlerts,
    summary="Phân công cần rà soát (chỉ xem), xếp theo mức khẩn cấp",
)
async def hr_assignment_alerts(
    db: DB,
    manager: Manager,
    filters: Annotated[AlertFilters, Query()],
    response: Response,
) -> HrAssignmentAlerts:
    response.headers["Cache-Control"] = "no-store"
    return await repository.assignment_alerts(
        db,
        _departments(manager),
        filters.dataset_id,
        repository.today(),
        horizon_days=filters.horizon_days,
        limit=filters.limit,
        offset=filters.offset,
        audience="manager",
    )


# --- Phân tích chi tiết ---------------------------------------------------------------------


@router.get(
    "/workforce/age-gender",
    response_model=HrDashboard,
    summary="Tháp tuổi: nhóm tuổi 5 năm theo giới tính và theo loại nhân sự, tuổi trung bình",
)
async def hr_workforce_age_gender(
    db: DB, manager: Manager, filters: Filters, response: Response
) -> HrDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await detail.workforce_age_gender(
        db, _departments(manager), filters.dataset_id, repository.today()
    )


@router.get(
    "/workforce/qualification-mix",
    response_model=HrDashboard,
    summary="Trình độ cao nhất theo loại nhân sự và theo giới tính",
)
async def hr_workforce_qualification_mix(
    db: DB, manager: Manager, filters: Filters, response: Response
) -> HrDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await detail.workforce_qualification_mix(
        db, _departments(manager), filters.dataset_id, repository.today()
    )


@router.get(
    "/lecturers/teaching-load",
    response_model=HrTeachingLoad,
    summary="Khối lượng giảng dạy từng giảng viên trong học kỳ: lớp, tín chỉ, sinh viên",
)
async def hr_lecturer_teaching_load(
    db: DB,
    manager: Manager,
    filters: Annotated[TeachingLoadFilters, Query()],
    response: Response,
) -> HrTeachingLoad:
    response.headers["Cache-Control"] = "no-store"
    return await detail.lecturer_teaching_load(
        db,
        _departments(manager),
        filters.dataset_id,
        repository.today(),
        semester_code=filters.semester_code,
        limit=filters.limit,
        offset=filters.offset,
    )


@router.get(
    "/organization/matrix",
    response_model=HrDashboard,
    summary="Ma trận đơn vị theo cấp chức vụ, kèm tỷ lệ nữ, tuổi trung bình, tỷ lệ Tiến sĩ",
)
async def hr_organization_matrix(
    db: DB, manager: Manager, filters: Filters, response: Response
) -> HrDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await detail.organization_matrix(
        db, _departments(manager), filters.dataset_id, repository.today()
    )


@router.get(
    "/organization/timeline",
    response_model=HrDashboard,
    summary="Phân công bắt đầu / kết thúc theo tháng và lịch hết hạn các tháng tới",
)
async def hr_organization_timeline(
    db: DB,
    manager: Manager,
    filters: Annotated[TimelineFilters, Query()],
    response: Response,
) -> HrDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await detail.organization_timeline(
        db,
        _departments(manager),
        filters.dataset_id,
        repository.today(),
        months=filters.months,
    )
