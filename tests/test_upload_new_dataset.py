"""Thử tải bộ dữ liệu mới qua API, lưu dữ liệu thật trong cơ sở dữ liệu kiểm thử riêng."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.exceptions import AppException, app_exception_handler
from app.dependencies import get_db
from app.modules.datasources.datasets_router import router as datasets_router
from app.modules.datasources.models import DataLayer, Dataset, DataSource, SourceSystem
from app.modules.ingestion.models import IngestionJob
from app.modules.ingestion.router import router
from app.modules.ingestion.services import uploads
from app.modules.users.models import Department
from tests.test_ingestion_uploads import MemoryStore


@pytest.fixture
def environment(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'uploads.db'}",
        execution_options={"schema_translate_map": {"app": None}},
    )
    # Chạy câu lệnh lưu và truy vấn thật; chỉ đổi cách khai báo bảng cho cơ sở dữ liệu kiểm thử.
    with engine.begin() as connection:
        for model in (Department, DataLayer, SourceSystem, Dataset, DataSource, IngestionJob):
            definitions = []
            for column in model.__table__.columns:
                if column.primary_key:
                    definition = "INTEGER PRIMARY KEY"
                elif column.name in {"created_at", "updated_at"}:
                    definition = "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                elif column.type.python_type is dict:
                    definition = "JSON"
                elif column.type.python_type in {int, bool}:
                    definition = "INTEGER"
                else:
                    definition = "TEXT"
                if column.unique:
                    definition += " UNIQUE"
                definitions.append(f'"{column.name}" {definition}')
            connection.execute(
                text(f'CREATE TABLE "{model.__tablename__}" ({", ".join(definitions)})')
            )
    with Session(engine) as session:
        session.add(DataLayer(layer_code="BRONZE", layer_name="Bronze"))
        for index, code in enumerate(("PNS", "PDT", "PTS"), 1):
            session.add(
                Department(
                    department_id=index,
                    department_code=code,
                    department_name=code,
                    department_type="ROOM",
                    status="ACTIVE",
                )
            )
        session.commit()

    async def database():
        with Session(engine, expire_on_commit=False) as session:
            db = SimpleNamespace(add=session.add)
            for method in ("scalar", "scalars", "get", "flush", "execute", "commit", "rollback"):
                setattr(db, method, AsyncMock(side_effect=getattr(session, method)))
            try:
                yield db
                session.commit()
            except Exception:
                session.rollback()
                raise

    store = MemoryStore()
    monkeypatch.setattr(uploads, "upload_writer_client", lambda: store)
    user = {"sub": "19", "roles": ["DATA_ADMIN"]}
    app = FastAPI()
    app.add_exception_handler(AppException, app_exception_handler)
    app.include_router(router)
    app.include_router(datasets_router)
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, engine=engine, user=user, store=store)
    engine.dispose()


def upload(environment, **data):
    return environment.client.post(
        "/ingestion/uploads",
        files={"file": ("employees.csv", b"employee_id,name\n1,Nguyen An\n")},
        data=data,
    )


@pytest.mark.parametrize("roles", [["DATA_ADMIN"], ["ADMIN", "DATA_ADMIN"]])
@pytest.mark.parametrize("domain", ["hr", "academic", "admissions"])
def test_data_admin_cannot_submit_new_business_files(environment, roles, domain):
    """Phòng ban sở hữu nạp tệp; quản trị dữ liệu chỉ nạp lại từ bản gốc (endpoint reimport)."""
    environment.user["roles"] = roles
    response = upload(environment, dataset_name="Nhân viên", domain=domain)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "UPLOAD_OWNER_REQUIRED"
    assert not environment.store.writes
    with Session(environment.engine) as session:
        for model in (SourceSystem, Dataset, DataSource, IngestionJob):
            assert not session.scalars(select(model)).all()


def test_account_with_data_admin_and_staff_roles_submits_only_its_department(environment):
    environment.user["roles"] = ["DATA_ADMIN", "HR_STAFF"]
    response = upload(environment, dataset_name="Nhân viên", domain="hr")
    # Nhân viên không được đăng ký bộ mới; bộ dữ liệu do quản trị tạo qua POST /datasets.
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "UPLOAD_DATASET_CREATION_FORBIDDEN"
    assert not environment.store.writes


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"dataset_name": "   "},
        {"dataset_name": "a" * 201},
        {"dataset_name": "Nhân viên", "description": "a" * 4001},
        {"dataset_id": "1", "dataset_name": "Nhân viên"},
        {"dataset_id": "1", "domain": "hr"},
        {"dataset_id": "1", "description": "Không sửa mô tả khi tải file"},
        {"dataset_name": "Nhân viên", "domain": "unknown"},
    ],
)
def test_invalid_destination_never_creates_metadata_or_stages_file(environment, data):
    environment.user["roles"] = ["HR_STAFF"]
    response = upload(environment, **data)
    assert response.status_code == 422, response.text
    assert not environment.store.writes
    with Session(environment.engine) as session:
        assert not session.scalars(select(Dataset)).all()
        assert not session.scalars(select(SourceSystem)).all()
        assert not session.scalars(select(IngestionJob)).all()


def test_staff_cannot_create_in_another_domain(environment):
    environment.user["roles"] = ["HR_STAFF"]
    forbidden = upload(environment, dataset_name="Nhân viên", domain="academic")
    assert forbidden.status_code == 403
    assert environment.client.get("/datasets").json() == []
    assert not environment.store.writes


@pytest.mark.parametrize(
    "role", ["VIEWER", "HR_MANAGER", "HR_STAFF", "ACADEMIC_STAFF", "ADMISSIONS_STAFF"]
)
def test_roles_without_upload_rights_cannot_create_dataset(environment, role):
    environment.user["roles"] = [role]
    response = upload(environment, dataset_name="Nhân viên", domain="hr")
    assert response.status_code == 403
    assert not environment.store.writes


def test_openapi_explains_both_choices_and_only_requires_file():
    spec = FastAPI()
    spec.include_router(router)
    schema = spec.openapi()
    operation = schema["paths"]["/ingestion/uploads"]["post"]
    reference = operation["requestBody"]["content"]["multipart/form-data"]["schema"]["$ref"]
    form = schema["components"]["schemas"][reference.rsplit("/", 1)[1]]
    assert form["required"] == ["file"]
    assert {"dataset_name", "description", "domain", "dataset_id"} <= form["properties"].keys()
    assert "dataset_name" in operation["description"]
