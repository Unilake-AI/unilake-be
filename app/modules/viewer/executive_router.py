"""Dashboard điều hành của VIEWER: KPI, cảnh báo và phân tích gộp 3 phòng."""

from __future__ import annotations

from fastapi import APIRouter, Response

from app.modules.viewer import executive
from app.modules.viewer.dependencies import DB, Viewer  # noqa: TC001
from app.shared.executive_dashboard import ExecutiveAlerts, ExecutiveDashboard

router = APIRouter(prefix="/executive", tags=["viewer-executive"])


@router.get(
    "/overview",
    response_model=ExecutiveDashboard,
    summary="KPI toàn trường gộp Đào tạo, Tuyển sinh, Nhân sự và mức công bố dữ liệu",
)
async def executive_overview(_viewer: Viewer, db: DB, response: Response) -> ExecutiveDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await executive.overview(db)


@router.get(
    "/alerts",
    response_model=ExecutiveAlerts,
    summary="Cảnh báo điều hành gộp 3 phòng, kèm luật sinh cảnh báo và số liệu dẫn chứng",
)
async def executive_alerts(_viewer: Viewer, db: DB, response: Response) -> ExecutiveAlerts:
    response.headers["Cache-Control"] = "no-store"
    return await executive.alerts(db)


@router.get(
    "/admissions",
    response_model=ExecutiveDashboard,
    summary="Tuyển sinh toàn trường: phễu đến sinh viên, phương thức, ngành, tỉnh, các năm",
)
async def executive_admissions(_viewer: Viewer, db: DB, response: Response) -> ExecutiveDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await executive.admissions(db)


@router.get(
    "/academic",
    response_model=ExecutiveDashboard,
    summary="Đào tạo toàn trường: quy mô, trạng thái, kết quả học tập theo khoa, điểm chữ",
)
async def executive_academic(_viewer: Viewer, db: DB, response: Response) -> ExecutiveDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await executive.academic(db)


@router.get(
    "/workforce",
    response_model=ExecutiveDashboard,
    summary="Nhân sự toàn trường: đội ngũ, trình độ, độ tuổi, tỷ lệ sinh viên/giảng viên",
)
async def executive_workforce(_viewer: Viewer, db: DB, response: Response) -> ExecutiveDashboard:
    response.headers["Cache-Control"] = "no-store"
    return await executive.workforce(db)
