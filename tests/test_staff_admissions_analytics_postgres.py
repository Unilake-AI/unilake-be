"""Exercise the Staff dashboard route against an isolated PostgreSQL schema."""

from __future__ import annotations

import os
from collections import Counter
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL

from app.core.config import settings
from app.core.deps import get_current_user
from app.core.exceptions import AppException, app_exception_handler
from app.dependencies import get_db
from app.infra.db.base import Base
from app.modules.admissions.models import EVENTS
from app.modules.auth.models import Role, UserRole
from app.modules.datasources.models import DataLayer, Dataset, SourceSystem
from app.modules.staff.router import router
from app.modules.users import models as m
from app.repositories.business_identity import IDENTITIES

pytestmark = pytest.mark.skipif(
    os.getenv("STAFF_API_INTEGRATION_TEST") != "1",
    reason="Requires an isolated PostgreSQL test schema",
)


@pytest.fixture(scope="module")
def engine():
    schema = f"test_admissions_{uuid4().hex}"
    engine = create_engine(
        URL.create(
            "postgresql+psycopg",
            username=settings.db_user,
            password=settings.db_password,
            host=settings.db_host,
            port=settings.db_port,
            database=settings.db_name,
        ),
        execution_options={"schema_translate_map": {"app": schema}},
    )

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def isolate_sql(_conn, _cur, statement, params, _context, _many):
        return statement.replace("app.", f'"{schema}".'), params

    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        models = (
            Role,
            UserRole,
            m.Department,
            m.Faculty,
            m.Major,
            m.Program,
            m.AdmissionYear,
            m.AdmissionMethod,
            m.Applicant,
            m.Admission,
            m.Employee,
            m.Position,
            m.Assignment,
            m.User,
            SourceSystem,
            Dataset,
            DataLayer,
        )
        Base.metadata.create_all(
            engine, tables=[*(model.__table__ for model in models), IDENTITIES, EVENTS]
        )
        with engine.begin() as conn:
            for statement in BASE_SQL:
                conn.execute(text(statement))
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


BASE_SQL = (
    "CREATE TABLE app.gold_job (job_id varchar(36) PRIMARY KEY, dataset_id bigint)",
    """INSERT INTO app.department (department_id,department_code,department_name,department_type)
        VALUES (1,'PTS','Tuyển sinh','Department'),(2,'PDT','Đào tạo','Department')""",
    """INSERT INTO app.employee (employee_id,employee_code,full_name,employee_status)
        VALUES (1,'QA','Staff QA','ACTIVE'),(2,'QA2','Staff QA 2','ACTIVE')""",
    "INSERT INTO app.position (position_id,position_code,position_name) VALUES (1,'QA','Staff')",
    """INSERT INTO app.assignment (employee_id,department_id,position_id,start_date,assignment_status)
        VALUES (1,1,1,'2020-01-01','ACTIVE'),(2,2,1,'2020-01-01','ACTIVE')""",
    """INSERT INTO app.app_user (app_user_id,username,password_hash,employee_id)
        VALUES (1,'qa','unused',1),(2,'qa2','unused',2)""",
    """INSERT INTO app.role (role_id,role_code,role_name)
        VALUES (1,'ADMISSIONS_STAFF','Tuyển sinh'),(2,'ACADEMIC_STAFF','Đào tạo')""",
    "INSERT INTO app.user_role (app_user_id,role_id) VALUES (1,1),(2,2)",
    "INSERT INTO app.data_layer (data_layer_id,layer_code,layer_name) VALUES (1,'BRONZE','Bronze')",
    """INSERT INTO app.source_system (source_system_id,source_code,source_name,source_type,is_active)
        VALUES (1,'source','QA','FILE',true),(2,'other','Khác','FILE',true)""",
    """INSERT INTO app.dataset (dataset_id,dataset_code,dataset_name,domain,source_system_id,data_layer_id,owner_department_id)
        VALUES (1,'main','QA','admissions',1,1,1),(2,'restricted','QA','admissions',1,1,2),
               (3,'other','Nguồn khác','admissions',2,1,1)""",
    "INSERT INTO app.gold_job VALUES ('allowed',1),('restricted',2),('other',3)",
    "INSERT INTO app.major (major_id,major_code,major_name) VALUES (1,'A','Ngành A'),(2,'B','Ngành B')",
    """INSERT INTO app.program (program_id,program_code,program_name,major_id,degree_level)
        SELECT i,'CT'||i,'Chương trình '||i,CASE WHEN i<=3 THEN 1 ELSE 2 END,'Bachelor'
        FROM generate_series(1,6) i""",
    """INSERT INTO app.admission_year (admission_year_id,year_label,start_date,end_date,status)
        VALUES (1,'2026','2026-01-01','2026-12-31','ACTIVE'),
               (2,'2025','2025-01-01','2025-12-31','ACTIVE')""",
    """INSERT INTO app.admission_method (admission_method_id,method_code,method_name,max_score)
        VALUES (1,'M1','Phương thức 1',30),(2,'M2','Phương thức 2',30),(3,'','Cũ',30)""",
)

SEED_SQL = (
    """INSERT INTO app.applicant (applicant_id,full_name)
        SELECT i,'Applicant '||i FROM generate_series(1, (:size + 5) / 6) i""",
    """INSERT INTO app.admission (
            admission_id,applicant_id,program_id,preference_rank,admission_method_id,admission_year_id,
            application_date,admission_status,enrollment_status)
        SELECT i,(i-1)/6+1,(i-1)%6+1,1,(i-1)%3+1,CASE WHEN i%2=0 THEN 1 ELSE 2 END,
               CASE WHEN i%5=0 THEN NULL ELSE DATE '2026-01-01'+(i%70) END,
               (ARRAY['APPLIED','WAITLISTED','ACCEPTED','ACCEPTED','REJECTED','ACCEPTED'])[i%6+1],
               (ARRAY[NULL,NULL,'CONFIRMED','PENDING',NULL,'CONFIRMED'])[i%6+1]
        FROM generate_series(1, :size) i""",
    """INSERT INTO app.gold_record_identity (namespace,entity,source_key,target_key,target_fingerprint,last_gold_job_id)
        SELECT '1','applicant',jsonb_build_array('AP'||applicant_id)::text,jsonb_build_object('applicant_id', applicant_id),'qa','allowed'
        FROM app.applicant
        UNION ALL
        SELECT '1','admission',jsonb_build_array('AD'||admission_id)::text,jsonb_build_object('admission_id',admission_id),'qa','allowed'
        FROM app.admission
        UNION ALL
        SELECT '1','applicant','["DUPLICATE-ALIAS"]',jsonb_build_object('applicant_id',applicant_id),'qa','allowed'
        FROM app.applicant WHERE applicant_id=1
        UNION ALL
        SELECT '1','admission','["DUPLICATE-ALIAS"]',jsonb_build_object('admission_id',admission_id),'qa','allowed'
        FROM app.admission WHERE admission_id=1""",
    """INSERT INTO app.applicant (applicant_id,full_name) VALUES (90001,'Restricted'),(90002,'Other namespace')""",
    """INSERT INTO app.admission (admission_id, applicant_id,program_id,preference_rank,admission_method_id,admission_year_id,admission_status)
        VALUES (90001,90001,1,1,1,1,'REJECTED'),(90002,90002,1,1,1,1,'APPLIED')""",
    """INSERT INTO app.gold_record_identity (namespace,entity,source_key,target_key,target_fingerprint,last_gold_job_id)
        VALUES ('1','applicant','["R"]',jsonb_build_object('applicant_id',90001),'qa','restricted'),
               ('1','admission','["R"]',jsonb_build_object('admission_id',90001),'qa','restricted'),
               ('2','applicant','["O"]',jsonb_build_object('applicant_id',90002),'qa','other'),
               ('2','admission','["O"]',jsonb_build_object('admission_id',90002),'qa','other')""",
)


@pytest.fixture
def client(engine, size):
    with engine.connect() as conn, conn.begin() as transaction:
        for statement in SEED_SQL:
            conn.execute(text(statement), {"size": size})

        async def execute(*args, **kwargs):
            return conn.execute(*args, **kwargs)

        async def scalar(*args, **kwargs):
            return conn.scalar(*args, **kwargs)

        async def run_sync(callback):
            return callback(SimpleNamespace(connection=lambda: conn))

        def test_db():
            return SimpleNamespace(execute=execute, scalar=scalar, run_sync=run_sync)

        app = FastAPI()
        app.include_router(router)
        app.add_exception_handler(AppException, app_exception_handler)
        app.dependency_overrides[get_db] = test_db
        user = {"sub": "1", "roles": ["ADMISSIONS_STAFF"]}
        app.dependency_overrides[get_current_user] = lambda: user
        with TestClient(app) as client:
            yield client, user
        transaction.rollback()


def dashboard(client, **params):
    response = client.get("/staff/dashboard", params={"domain": "admissions", **params})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("size", [0, 20, 100, 101, 1200])
def test_dashboard_aggregates_the_entire_scope(client, size):
    http, _ = client
    data = dashboard(http, dataset_id=1)
    metrics = {metric["key"]: metric for metric in data["metrics"]}
    charts = {chart["label"]: chart["points"] for chart in data["charts"]}
    result = data["admissions_analytics"]
    assert set(data) == {
        "domain",
        "dataset_id",
        "sources",
        "filters",
        "metrics",
        "charts",
        "checks",
        "admissions_analytics",
    }
    assert result["application_count"] == size
    assert result["unit"] == "application"
    assert result["confirmed_applicant_unit"] == "applicant"
    assert metrics["applications"]["unit"] == "hồ sơ"
    assert metrics["applications"]["unit_kind"] == "application"
    assert metrics["applicants"]["unit_kind"] == "applicant"
    assert sum(entry["application_count"] for entry in result["by_major"]) == size
    assert sum(entry["application_count"] for entry in result["by_method"]) == size
    assert result["registration_trend"]["missing_application_date_count"] == size // 5
    assert (
        sum(point["application_count"] for point in result["registration_trend"]["points"])
        == size - size // 5
    )
    assert sum(point["value"] for point in charts["Hồ sơ theo ngành"]) == size
    assert sum(point["value"] for point in charts["Hồ sơ theo phương thức"]) == size
    assert (
        sum(point["value"] for point in charts["Xu hướng đăng ký theo thời gian"])
        == size - size // 5
    )
    if size == 0:
        assert result["state"] == "NO_DATA"
        assert result["by_method"] == []
        assert metrics["applications"]["value"] is None
        return

    assert result["state"] == "AVAILABLE"
    assert metrics["applicants"]["value"] == (size + 5) // 6
    assert metrics["applications"]["value"] == size
    expected = Counter(i % 6 for i in range(1, size + 1))
    assert metrics["pending-result"]["value"] == expected[0] + expected[1]
    assert metrics["rejected"]["value"] == expected[4]
    assert metrics["accepted"]["value"] == expected[2] + expected[3] + expected[5]
    assert metrics["confirmed"]["value"] == expected[2] + expected[5]
    assert metrics["pending-confirmation"]["value"] == expected[3]
    assert result["confirmed_applicant_count"] == len(
        {(i - 1) // 6 for i in range(1, size + 1) if i % 6 in {2, 5}}
    )
    assert result["confirmed_applicant_count"] < metrics["confirmed"]["value"]
    for row in result["by_major"]:
        assert row["finalized_count"] == row["admitted_count"] + row["rejected_count"]
        assert row["application_count"] == row["finalized_count"] + row["pending_result_count"]
        assert row["confirmed_count"] <= row["admitted_count"]
    for row in result["by_method"]:
        assert row["share_pct"] == pytest.approx(100 * row["application_count"] / size, abs=0.00501)
    unknown = next(row for row in result["by_method"] if row["method_code"] is None)
    assert result["unknown_method_count"] == unknown["application_count"]
    unknown_point = next(
        point
        for point in charts["Hồ sơ theo phương thức"]
        if point["drilldown"]["params"].get("subset") == "unknown-method"
    )
    assert (
        http.get(
            "/staff/business/admissions/applications",
            params={"limit": 1, **unknown_point["drilldown"]["params"]},
        ).json()["total"]
        == unknown["application_count"]
    )
    listing = http.get(
        "/staff/business/admissions/applications", params={"dataset_id": 1, "limit": 100}
    ).json()
    assert listing["total"] == size
    assert len(listing["items"]) == min(100, size)


@pytest.mark.parametrize("size", [1200])
def test_combined_filters_dates_drilldown_and_rbac(client):
    http, user = client
    base_filters = {
        "dataset_id": 1,
        "year_label": "2026",
        "major_code": "A",
        "method_code": "M2",
        "admission_status": "ACCEPTED",
    }
    for grain in ("day", "week", "month"):
        data = dashboard(http, granularity=grain, **base_filters)
        result = data["admissions_analytics"]
        metrics = {metric["key"]: metric["value"] for metric in data["metrics"]}
        assert metrics["applications"] == result["application_count"] == 200
        assert metrics["applicants"] == result["confirmed_applicant_count"] == 200
        assert metrics["confirmed"] == 200
        assert result["by_major"][0]["major_code"] == "A"
        assert result["by_major"][0]["confirmed_count"] == 200
        assert result["by_method"][0]["method_code"] == "M2"
        assert result["by_method"][0]["share_pct"] == 100
        assert result["registration_trend"]["missing_application_date_count"] == 40
        points = result["registration_trend"]["points"]
        assert sum(w["application_count"] for w in points) == 160
        for point in points:
            start, end = map(date.fromisoformat, (point["period_start"], point["period_end"]))
            if grain == "day":
                assert start == end
            elif grain == "week":
                assert start.weekday() == 0
                assert end - start == timedelta(days=6)
            else:
                assert start.day == 1
                assert (end + timedelta(days=1)).day == 1
        trend_chart = next(
            chart for chart in data["charts"] if chart["label"] == "Xu hướng đăng ký theo thời gian"
        )
        first = trend_chart["points"][0]
        listing = http.get(
            "/staff/business/admissions/applications",
            params={**first["drilldown"]["params"], "limit": 1},
        )
        assert listing.status_code == 200
        assert listing.json()["total"] == first["value"]

    assert dashboard(http, dataset_id=3)["admissions_analytics"]["application_count"] == 1
    assert (
        http.get("/staff/dashboard", params={"domain": "admissions", "dataset_id": 2}).status_code
        == 404
    )
    assert (
        http.get(
            "/staff/dashboard", params={"domain": "admissions", "granularity": "year"}
        ).status_code
        == 422
    )
    assert http.get("/staff/dashboard", params={"domain": "academic"}).status_code == 404
    user.update(sub="2", roles=["ACADEMIC_STAFF"])
    assert http.get("/staff/dashboard", params={"domain": "admissions"}).status_code == 404
