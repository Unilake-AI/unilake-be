"""Nhận yêu cầu lấy quyền và lựa chọn cho màn hình nhân viên."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.core.roles import MANAGER_SCOPES
from app.dependencies import get_db
from app.modules.staff.academic_summaries import CurriculumSummary, GradeSummary
from app.modules.staff.dashboard_schema import StaffDashboard
from app.modules.staff.file_previews import (
    NormalizedPreview,
    NormalizedPreviewQuery,
    PreviewErrorResponse,
    SourcePreview,
    SourcePreviewQuery,
)
from app.modules.staff.hr_dashboard_router import router as hr_dashboard_router
from app.modules.staff.schemas import (
    StaffContext,
    StaffFileDetail,
    StaffFileErrors,
    StaffFilePage,
    StaffFileStatus,
)
from app.modules.staff.services import context
from app.modules.staff.services.file_preview_audit import audit_preview
from app.modules.staff.student_summary import StudentSummary
from app.modules.staff.workboard import StaffWorkboard
from app.repositories import staff_academic_summary_repo as academic_summary
from app.repositories import staff_business_repo as business_data
from app.repositories import staff_dashboard_repo as dashboard
from app.repositories import staff_file_preview_repo as previews
from app.repositories import staff_file_repo as files
from app.repositories import staff_student_summary_repo as student_summary
from app.repositories import staff_workboard_repo as workboard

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


class BusinessDimensions(BaseModel):
    department_code: str | None = Field(default=None, max_length=50)
    position_code: str | None = Field(default=None, max_length=50)
    employee_status: str | None = Field(default=None, max_length=50)
    qualification_type: str | None = Field(default=None, max_length=100)
    faculty_code: str | None = Field(default=None, max_length=50)
    major_code: str | None = Field(default=None, max_length=50)
    academic_year: str | None = Field(default=None, max_length=50)
    semester_code: str | None = Field(default=None, max_length=50)
    year_label: str | None = Field(default=None, max_length=50)
    cohort_code: str | None = Field(default=None, max_length=50)  # lớp sinh hoạt (Sinh viên)
    method_code: str | None = Field(default=None, max_length=50)
    admission_status: str | None = Field(default=None, max_length=50)
    dataset_id: int | None = Field(default=None, gt=0)


class DashboardFilters(BusinessDimensions):
    domain: Domain | None = None
    granularity: Literal["day", "week", "month"] = "month"


@router.get(
    "/dashboard",
    response_model=StaffDashboard,
    response_model_exclude_unset=True,
    summary="Chỉ số và biểu đồ nghiệp vụ trong phạm vi Staff",
)
async def staff_dashboard(db: DB, user: User, filters: Annotated[DashboardFilters, Query()]):
    return await dashboard.read_dashboard(db, user, filters, filters.domain)


@router.get(
    "/workboard/{domain}",
    response_model=StaffWorkboard,
    summary="Việc cần làm của nhân viên: lần nạp lỗi, phiếu lỗi, chỗ thiếu dữ liệu, từng bộ dữ liệu",
)
async def staff_workboard(domain: Domain, db: DB, user: User) -> StaffWorkboard:
    return await workboard.read_workboard(db, user, domain)


@router.get(
    "/academic/students/summary",
    response_model=StudentSummary,
    summary="Tóm tắt trang Sinh viên: chỉ số, số sinh viên theo từng lựa chọn lọc, hồ sơ còn thiếu",
)
async def staff_student_summary(db: DB, user: User) -> StudentSummary:
    return await student_summary.read_student_summary(db, user)


@router.get(
    "/academic/grades/summary",
    response_model=GradeSummary,
    summary="Tóm tắt trang Kết quả học tập: phân bố điểm chữ theo học phần/lớp, điểm còn thiếu",
)
async def staff_grade_summary(db: DB, user: User, semester_code: str | None = None) -> GradeSummary:
    return await academic_summary.read_grade_summary(db, user, semester_code)


@router.get(
    "/academic/curriculum/summary",
    response_model=CurriculumSummary,
    summary="Tóm tắt trang Chương trình đào tạo: học phần trong khung, đăng ký ngoài khung",
)
async def staff_curriculum_summary(db: DB, user: User) -> CurriculumSummary:
    return await academic_summary.read_curriculum_summary(db, user)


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


class BusinessFilters(WorkspaceFilters, BusinessDimensions):
    application_from: date | None = None
    application_through: date | None = None
    subset: str | None = Field(default=None, max_length=50)


Filters = Annotated[WorkspaceFilters, Query()]
RecordFilters = Annotated[BusinessFilters, Query()]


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
async def business_page(domain: Domain, entity: str, db: DB, user: User, filters: RecordFilters):
    return await business_data.page(db, reader(user, filters.supervise), domain, entity, filters)


@router.get("/business/{domain}/{entity}/{key}")
async def business_record(
    domain: Domain, entity: str, key: str, db: DB, user: User, filters: RecordFilters
):
    return await business_data.page(
        db, reader(user, filters.supervise), domain, entity, filters, key=key
    )


@router.get("/business/{domain}/{entity}/{key}/relations/{related}")
async def business_relation(
    domain: Domain, entity: str, key: str, related: str, db: DB, user: User, filters: RecordFilters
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


@router.get("/files/{domain}/{job_id}/errors", response_model=StaffFileErrors)
async def file_errors(
    domain: Domain,
    job_id: Annotated[int, Path(gt=0)],
    db: DB,
    user: User,
    supervise: bool = False,
):
    """Lỗi chi tiết của lần nạp: vì sao tệp hỏng, các dòng lỗi và đề xuất cách sửa."""
    return await files.errors(db, reader(user, supervise), domain, job_id)


@router.get("/files/{domain}/{job_id}/download")
async def file_download(domain: Domain, job_id: Annotated[int, Path(gt=0)], db: DB, user: User):
    return await files.download(db, user, domain, job_id)


PREVIEW_ERRORS = {
    401: {"model": PreviewErrorResponse, "description": "Phiên xác thực không hợp lệ"},
    403: {"model": PreviewErrorResponse, "description": "Tài khoản bị khóa hoặc bị từ chối"},
    404: {
        "model": PreviewErrorResponse,
        "description": "Không có lần nạp, tệp, trang tính hoặc quyền xem",
    },
    409: {"model": PreviewErrorResponse, "description": "Phiên bản hoặc bằng chứng không khớp"},
    413: {"model": PreviewErrorResponse, "description": "Vượt giới hạn tài nguyên xem trước"},
    503: {
        "model": PreviewErrorResponse,
        "description": "Kho lưu trữ hoặc bộ đọc đang không khả dụng",
    },
}


@router.get(
    "/files/{domain}/{job_id}/preview",
    response_model=SourcePreview,
    summary="Xem nội dung tệp nguồn của lần nạp",
    responses={
        **PREVIEW_ERRORS,
        415: {"model": PreviewErrorResponse, "description": "Định dạng tệp chưa được hỗ trợ"},
        422: {"description": "Tham số không hợp lệ hoặc cấu trúc tệp không đọc được"},
    },
)
async def file_source_preview(
    domain: Domain,
    job_id: Annotated[int, Path(gt=0)],
    db: DB,
    user: User,
    request: Request,
    response: Response,
    filters: Annotated[SourcePreviewQuery, Query()],
):
    response.headers["Cache-Control"] = "private, no-store"
    return await audit_preview(
        "source_preview",
        domain,
        job_id,
        user["sub"],
        getattr(request.state, "request_id", None),
        lambda: previews.preview_source(db, user, domain, job_id, filters),
    )


@router.get(
    "/files/{domain}/{job_id}/normalized",
    response_model=NormalizedPreview,
    summary="Xem bản ghi chuẩn hóa và bằng chứng của lần nạp",
    responses=PREVIEW_ERRORS,
)
async def file_normalized_preview(
    domain: Domain,
    job_id: Annotated[int, Path(gt=0)],
    db: DB,
    user: User,
    request: Request,
    response: Response,
    filters: Annotated[NormalizedPreviewQuery, Query()],
):
    response.headers["Cache-Control"] = "private, no-store"
    return await audit_preview(
        "normalized_preview",
        domain,
        job_id,
        user["sub"],
        getattr(request.state, "request_id", None),
        lambda: previews.preview_normalized(db, user, domain, job_id, filters),
    )


@router.get("/batches/{domain}")
async def workbook_batches(domain: Domain, db: DB, user: User, filters: Filters):
    return await files.batches(db, user, domain, filters)


# Dashboard phòng Nhân sự: /staff/hr/dashboard/*
router.include_router(hr_dashboard_router)
