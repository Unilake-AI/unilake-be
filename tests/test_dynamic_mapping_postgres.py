"""API integration against a disposable, migrated PostgreSQL database."""

from __future__ import annotations

import asyncio
import csv
import json
import os
from io import StringIO
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.deps import get_current_user
from app.core.exceptions import AppException, app_exception_handler
from app.dependencies import get_db
from app.modules.ingestion.router import router
from tests.test_dynamic_import_mapping import WORKFLOWS

DSN = os.environ.get("UNILAKE_MAPPING_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="Requires a disposable PostgreSQL database")


@pytest.fixture
def api():
    assert DSN
    engine = create_async_engine(DSN, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    user = {"sub": "79", "roles": ["DATA_ADMIN"]}
    application = FastAPI()
    application.include_router(router)
    application.add_exception_handler(AppException, app_exception_handler)
    application.dependency_overrides[get_current_user] = lambda: user

    async def database():
        async with sessions() as db:
            yield db

    application.dependency_overrides[get_db] = database
    with TestClient(application) as client:
        yield client, user, engine
    asyncio.run(engine.dispose())


@pytest.mark.parametrize(("workflow", "columns", "values"), WORKFLOWS)
def test_scoped_revisions_use_real_postgresql(api, monkeypatch, workflow, columns, values):
    from app.modules.ingestion.business_imports import CONTRACTS
    from app.modules.ingestion.services import uploads

    client, user, engine = api
    domain = CONTRACTS[workflow].domain
    field = CONTRACTS[workflow].anchors[0]
    test_code = "TEST_MAPPING_" + uuid4().hex[:16]

    async def prepare():
        async with engine.begin() as conn:
            user["sub"] = str(
                await conn.scalar(
                    text("""INSERT INTO app.app_user(username, password_hash)
                        VALUES (:username, 'unused') RETURNING app_user_id"""),
                    {"username": test_code.lower()},
                )
            )
            department = await conn.scalar(
                text("SELECT department_id FROM app.department WHERE department_code = :code"),
                {"code": {"hr": "PNS", "academic": "PDT", "admissions": "PTS"}[domain]},
            )
            assert department is not None
            layer = await conn.scalar(
                text("""
                INSERT INTO app.data_layer(layer_code, layer_name)
                VALUES ('BRONZE', 'Bronze') ON CONFLICT (layer_code)
                DO UPDATE SET layer_name = EXCLUDED.layer_name RETURNING data_layer_id
            """)
            )
            source = await conn.scalar(
                text("""
                INSERT INTO app.source_system(source_code, source_name, source_type)
                VALUES (:code, :code, 'UPLOAD') RETURNING source_system_id
            """),
                {"code": test_code},
            )
            return await conn.scalar(
                text("""
                INSERT INTO app.dataset(
                    dataset_code, dataset_name, domain, source_system_id,
                    data_layer_id, owner_department_id, upload_import_types
                ) VALUES (:code, :code, :domain, :source, :layer, :department,
                    jsonb_build_array(CAST(:workflow AS text)))
                RETURNING dataset_id
            """),
                {
                    "code": test_code,
                    "domain": domain,
                    "source": source,
                    "layer": layer,
                    "department": department,
                    "workflow": workflow,
                },
            )

    dataset_id = asyncio.run(prepare())
    path = f"/ingestion/mapping/{dataset_id}/CSV/{workflow}"
    write = {"revision": 0, "reason": "Bổ sung alias", "aliases": {"Mã hồ sơ nguồn": field}}
    response = client.put(path, json=write)
    assert response.status_code == 200, response.text
    assert response.json() == {"revision": 1}
    assert client.put(path, json=write).status_code == 409

    user["roles"] = [
        {"academic": "ACADEMIC_STAFF", "admissions": "ADMISSIONS_STAFF", "hr": "HR_STAFF"}[domain]
    ]
    assert client.get(path).status_code == 403
    assert client.put(path, json={**write, "revision": 1}).status_code == 403
    request = {
        "domain": domain,
        "columns": ["Mã hồ sơ nguồn", *columns[1:]],
        "dataset_id": dataset_id,
        "source_type": "CSV",
        "options": {"import_type": workflow},
    }
    analysis = client.post("/ingestion/imports/analyze", json=request)
    assert analysis.status_code == 200, analysis.text
    assert analysis.json()["field_mapping"][field] == "Mã hồ sơ nguồn"
    assert analysis.json()["mapping_revision"] == 1
    assert (
        client.post(
            "/ingestion/imports/analyze", json={**request, "source_type": "EXCEL"}
        ).status_code
        == 422
    )

    confirm = {
        "columns": ["Mã của đơn vị", *columns[1:]],
        "options": {"import_type": workflow, "field_mapping": {field: "Mã của đơn vị"}},
        "revision": 1,
    }
    response = client.post(f"{path}/profiles", json=confirm)
    assert response.status_code == 200, response.text
    assert response.json() == {"revision": 2}
    analysis = client.post(
        "/ingestion/imports/analyze", json={**request, "columns": confirm["columns"]}
    )
    assert analysis.status_code == 200, analysis.text
    assert analysis.json()["field_mapping"][field] == "Mã của đơn vị"

    def stage_file(path, *, dataset_id, sha256, options):
        return {"filename": path.name, "sha256": sha256, "parser_options": options}

    monkeypatch.setattr(uploads, "stage_file", stage_file)
    stream = StringIO()
    csv.writer(stream).writerows((confirm["columns"], values))
    file = {"file": ("mapped.csv", stream.getvalue().encode())}

    def submit(revision):
        return client.post(
            "/ingestion/uploads",
            data={
                "dataset_id": dataset_id,
                "import_options": json.dumps(
                    {
                        "import_type": workflow,
                        "mapping_revision": revision,
                    }
                ),
            },
            files=file,
        )

    assert submit(1).status_code == 409
    queued = submit(2)
    assert queued.status_code == 202, queued.text
    job_id = queued.json()["ingestion_job_id"]

    async def pinned_input():
        async with engine.connect() as conn:
            return await conn.scalar(
                text("SELECT upload_input FROM app.ingestion_job WHERE ingestion_job_id = :job_id"),
                {"job_id": job_id},
            )

    evidence = asyncio.run(pinned_input())
    assert evidence["import_mapping_revision"]["revision"] == 2
    assert evidence["import_mapping_revision"]["configuration"]["profiles"]

    user["roles"] = ["ACADEMIC_STAFF" if domain != "academic" else "HR_STAFF"]
    assert client.post(f"{path}/profiles", json={**confirm, "revision": 2}).status_code == 422

    user["roles"] = ["DATA_ADMIN"]
    history = client.get(path).json()
    assert [item["revision"] for item in history] == [2, 1]
    assert history[0]["changed_by"] == user["sub"]
    assert history[0]["change_reason"] == "PROFILE_CONFIRMED"
    assert history[0]["configuration"]["aliases"] == history[1]["configuration"]["aliases"]
    assert not history[1]["configuration"]["profiles"]
