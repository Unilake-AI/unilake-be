from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.deps import get_current_user
from app.core.exceptions import AppException, app_exception_handler
from app.dependencies import get_db
from app.modules.manager.report_exports import excel, pdf
from app.modules.manager.router import router


def test_exports_keep_vietnamese_dates_numbers_and_literal_formula_text():
    report = {
        "report": {"title": "Chất lượng dữ liệu Đào tạo", "chart": True},
        "department": "Phòng Đào tạo",
        "created_at": datetime.fromisoformat("2026-12-07T10:01:00+07:00"),
        "filters": {"Mốc thời gian": "Ngày kiểm tra"},
        "columns": ["Tên bộ dữ liệu", "Dòng hợp lệ"],
        "rows": [["=1+1", 0], ["Học phần", None], ["Lớp sinh hoạt", 4]],
        "total": 3,
        "summary": [("Tổng số dòng báo cáo", 3)],
        "note": None,
    }
    workbook = load_workbook(BytesIO(excel(report)))
    assert workbook.sheetnames == ["Tổng quan", "Chi tiết dữ liệu", "Thông tin báo cáo"]
    sheet = workbook["Chi tiết dữ liệu"]
    assert sheet["A2"].value == "=1+1"
    assert sheet["A2"].data_type == "s"
    assert sheet["B2"].value == 0
    assert sheet["B3"].value is None
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == "A1:B4"
    assert workbook["Thông tin báo cáo"]["B4"].is_date
    content = pdf(report)
    assert content.startswith(b"%PDF-")
    assert b"/FontFile2" in content


@contextmanager
def report_client(domain):
    if url := os.getenv("STAFF_WORKSPACE_QA_API"):
        with httpx.Client(base_url=url, timeout=30) as client:
            auth = client.post(
                "auth/login",
                json={
                    "username": f"{domain}_manager",
                    "password": os.environ["GOVERNANCE_QA_PASSWORD"],
                },
            )
            auth.raise_for_status()
            client.headers["Authorization"] = "Bearer " + auth.json()["access_token"]
            yield client
        return
    if os.getenv("MANAGER_REPORT_LOCAL") != "1":
        pytest.skip("Requires QA API or the local PostgreSQL integration fixture")
    assert settings.db_host in {"localhost", "127.0.0.1", "::1"}
    app = FastAPI()
    app.add_exception_handler(AppException, app_exception_handler)
    app.include_router(router)
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine)
    role = domain.upper() + "_MANAGER"

    async def db_session():
        async with factory() as db:
            yield db

    async def local_actor():
        async with factory() as db:
            user_id = await db.scalar(
                text("""
                SELECT ur.app_user_id FROM app.user_role ur
                JOIN app.role r USING (role_id) JOIN app.app_user u USING (app_user_id)
                WHERE r.role_code=:role AND u.is_active ORDER BY ur.app_user_id LIMIT 1
            """),
                {"role": role},
            )
            assert user_id is not None, f"Missing local fixture for {role}"
            return {"sub": str(user_id), "roles": [role]}

    app.dependency_overrides[get_db] = db_session
    app.dependency_overrides[get_current_user] = local_actor
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("domain", ["hr", "academic", "admissions"])
def test_report_registry_and_exports_live(domain):
    with report_client(domain) as client:
        root = f"manager/reports/{domain}"
        catalog = client.get(root)
        assert catalog.status_code == 200, catalog.text
        reports = catalog.json()["reports"]
        analysis = client.get(root, params={"analysis": True})
        assert analysis.status_code == 200, analysis.text
        topics = analysis.json()["reports"]
        titles = [topic["title"] for topic in topics]
        assert len(titles) == len(set(titles))
        assert {row["code"] for row in reports} >= {
            "overview",
            "uploads",
            "quality",
            "corrections",
            "activity",
            "processing",
        }
        for report in reports:
            params = {"start": "2000-01-01", "end": "2100-01-01", "limit": 3}
            path = f"{root}/{report['code']}"
            response = client.get(path, params=params)
            assert response.status_code == 200, (path, response.text[:400])
            preview = response.json()
            assert len(preview["rows"]) <= 3
            assert all(len(row) == len(preview["columns"]) for row in preview["rows"])
            assert "Checksum" not in str(preview["columns"])
            if report["category"] == "Số liệu đã tổng hợp":
                assert all(row[0] and not row[0].startswith("Nhóm #") for row in preview["rows"])
                assert all(row[2] for row in preview["rows"])
                exported = client.get(path, params={**params, "format": "xlsx"})
                assert exported.status_code == 200
                sheet = load_workbook(BytesIO(exported.content))["Chi tiết dữ liệu"]
                exported_rows = list(sheet.values)[1:]
                assert len(exported_rows) == preview["total"]
                assert [list(row[:4]) for row in exported_rows[:3]] == [
                    row[:4] for row in preview["rows"]
                ]
        for format in ("pdf", "xlsx"):
            response = client.get(f"{root}/overview", params={"format": format})
            assert response.status_code == 200, response.text[:400]
            assert response.headers["cache-control"] == "no-store"
            if format == "pdf":
                assert response.content.startswith(b"%PDF-")
            else:
                workbook = load_workbook(BytesIO(response.content))
                assert workbook["Chi tiết dữ liệu"].max_row >= 2
            if output := os.getenv("MANAGER_REPORT_SAMPLE_DIR"):
                Path(output).mkdir(parents=True, exist_ok=True)
                (Path(output) / f"{domain}.{format}").write_bytes(response.content)
        if domain == "hr":
            overview = client.get(f"{root}/overview").json()
            employees = client.get(f"{root}/employees").json()
            assert employees["total"] == next(
                count for label, count in overview["rows"] if label == "Nhân sự"
            )
            detail_pdf = client.get(f"{root}/employees", params={"format": "pdf"})
            assert detail_pdf.status_code == 200
            assert detail_pdf.content.startswith(b"%PDF-")
            if output := os.getenv("MANAGER_REPORT_SAMPLE_DIR"):
                (Path(output) / "hr-detail.pdf").write_bytes(detail_pdf.content)
        other = "hr" if domain != "hr" else "academic"
        for format in ("preview", "pdf", "xlsx"):
            forbidden = client.get(f"manager/reports/{other}/overview", params={"format": format})
            assert forbidden.status_code == 403
            unknown = client.get(f"{root}/secret", params={"format": format})
            assert unknown.status_code == 404
            bad_filter = client.get(
                f"{root}/overview", params={"department_id": 99, "format": format}
            )
            assert bad_filter.status_code == 422
            dataset = client.get(
                f"{root}/overview", params={"dataset_id": 999999999, "format": format}
            )
            assert dataset.status_code == 404
        if not any(report["code"] == "approvals" for report in reports):
            assert client.get(f"{root}/approvals", params={"format": "xlsx"}).status_code == 403
