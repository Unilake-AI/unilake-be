"""Real API/worker imports; the shared fixture creates a separate PostgreSQL database."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import text

from app.core.config import settings
from app.infra.minio.bronze import client as bronze_client
from app.modules.pipeline.repositories.silver import SilverRepository
from app.modules.pipeline.repositories.silver_storage import MinioSilverStore
from app.modules.pipeline.services import gold_business_sync, gold_worker
from app.modules.pipeline.silver.publication import SilverPublicationService
from app.providers import silver_writer_client
from tests.test_auto_pipeline_live import system as system
from tests.test_default_silver_live import automatic as automatic
from tests.test_default_silver_live import process

pytestmark = pytest.mark.skipif(
    os.getenv("AUTO_PIPELINE_LIVE_TEST") != "1", reason="Local PostgreSQL and MinIO required"
)


@pytest.fixture(autouse=True)
def import_actor(automatic, monkeypatch, tmp_path):
    from app.modules.ingestion.services import worker as ingestion_worker
    from app.modules.pipeline.routers import gold as gold_api
    from app.modules.pipeline.services import silver_worker

    application = automatic["app"]
    application.include_router(gold_api.router)
    application.dependency_overrides[gold_api.gold_engine] = lambda: automatic["engine"]
    for worker in (ingestion_worker, silver_worker, gold_worker):
        monkeypatch.setattr(worker, "HEALTH_FILE", tmp_path / worker.HEALTH_FILE.name)
    with automatic["engine"].begin() as conn:
        role_id = conn.execute(
            text("""
                INSERT INTO app.role(role_code, role_name) VALUES ('DATA_ADMIN','Data Admin')
                ON CONFLICT (role_code) DO UPDATE SET role_code=EXCLUDED.role_code
                RETURNING role_id
            """)
        ).scalar_one()
        user_id = conn.execute(
            text("""
                INSERT INTO app.app_user(username,password_hash)
                VALUES ('stage_two_actor','unused') RETURNING app_user_id
            """)
        ).scalar_one()
        conn.execute(
            text("INSERT INTO app.user_role(app_user_id,role_id) VALUES (:user,:role)"),
            {"user": user_id, "role": role_id},
        )
    automatic["user"]["sub"] = str(user_id)


def upload(system, content, *, options=None, filename="staff.csv"):
    data = {"dataset_id": "31"}
    if options is not None:
        data["import_options"] = json.dumps(options)
    response = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/uploads",
            data=data,
            files={"file": (filename, content.encode() if isinstance(content, str) else content)},
        )
    )
    assert response.status_code == 202, response.text
    system["ingestion"]()
    return response.json()["ingestion_job_id"]


def publish(system, job_id):
    profile, silver = process(system, job_id)
    assert silver["status"] == "SUCCESS", (
        silver.get("error_code"),
        (silver.get("result") or {}).get("error_report"),
    )
    assert gold_worker.run_once(system["engine"], "import-gold-test")
    assert gold_business_sync.run_once(system["engine"])
    with system["engine"].connect() as conn:
        result = dict(
            conn.execute(text("SELECT * FROM app.gold_sync_job ORDER BY created_at DESC LIMIT 1"))
            .mappings()
            .one()
        )
    return profile, silver, result


def import_csv(system, kind, content):
    job = upload(system, content, filename=f"{kind}.csv", options={"import_type": kind})
    return publish(system, job)[2]


def test_workbook_guide_and_blank_stay_in_bronze_only(automatic):
    from uuid import uuid4

    system = automatic
    filename = "07_Sheet_huong_dan.xlsx"
    content = (Path(__file__).parent / "fixtures" / "academic" / filename).read_bytes()
    workflow = "academic_course"
    with system["engine"].begin() as conn:
        conn.execute(text("UPDATE app.dataset SET domain='academic' WHERE dataset_id=31"))

    def request(method, path, **kwargs):
        return asyncio.run(system["request"](method, path, **kwargs))

    files = {"file": (filename, content)}
    revision_response = request(
        "PUT",
        f"/ingestion/mapping/31/EXCEL/{workflow}",
        json={"revision": 0, "reason": "Kiểm thử workbook"},
    )
    assert revision_response.status_code == 200, revision_response.text
    revision = revision_response.json()["revision"]
    path = "/ingestion/imports/workbook-plan"
    discovery = request("POST", path, files=files, data={"dataset_id": 31})
    assert discovery.status_code == 200, discovery.text
    assert discovery.json()["summary"] == {
        "recognized": 1,
        "skipped": 2,
        "requires_confirmation": 0,
    }
    assert discovery.json()["kind"] == "single"
    selections = [
        {"dataset_id": 31, "sheet": sheet["name"], "import_type": workflow}
        for sheet in discovery.json()["sheets"]
        if sheet["status"] == "recognized"
    ]
    assert [choice["sheet"] for choice in selections] == ["Học phần"]

    for name in ("Hướng dẫn", "Sheet trống"):
        bad = {**selections[0], "sheet": name}
        rejected = request(
            "POST", path, files=files, data={"selections": json.dumps([*selections, bad])}
        )
        assert rejected.status_code == 422, rejected.text
        rejected_upload = request(
            "POST",
            "/ingestion/uploads",
            files=files,
            data={
                "dataset_id": 31,
                "import_options": json.dumps({"import_type": workflow}),
                "parser_options": json.dumps({"sheet_name": name}),
            },
        )
        assert rejected_upload.status_code == 422, rejected_upload.text
    with system["engine"].connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM app.ingestion_job")) == 0

    data = {"selections": json.dumps(selections)}
    plan = request("POST", path, files=files, data=data).json()
    assert plan["can_confirm"], plan
    assert plan["kind"] == "single"
    batch_id = str(uuid4())
    confirmation = request(
        "POST",
        path,
        files=files,
        data={
            **data,
            "batch_id": batch_id,
            "plan_digest": plan["plan_digest"],
        },
    )
    assert confirmation.status_code == 200, confirmation.text
    (step,) = confirmation.json()["steps"]
    job_id = step["job_id"]
    system["ingestion"]()
    profile, _, synced = publish(system, job_id)
    assert synced["status"] == "SYNCED", synced
    assert synced["result"]["entities"] == {"course": 12}
    assert profile.business_import["workbook_batch"]["batch_id"] == batch_id
    assert profile.business_import["mapping_revision"] == revision
    assert profile.business_import["source_binding"]["sheet_names"] == ["Học phần"]
    operations = synced["preparation"]["preview"]["operations"]
    assert {location for item in operations for location in item["source_rows"]} == {
        f"sheet:Học phần:row:{number}" for number in range(2, 14)
    }
    with system["engine"].connect() as conn:
        evidence = conn.scalar(
            text("SELECT bronze_output FROM app.ingestion_job WHERE ingestion_job_id=:job"),
            {"job": job_id},
        )
    uri = urlsplit(evidence["uri"])
    obj = bronze_client().get_object(
        uri.netloc, uri.path.lstrip("/"), version_id=evidence["version_id"]
    )
    try:
        assert obj.read() == content
    finally:
        obj.close()
        obj.release_conn()


def test_unrecognized_workbook_sheet_can_be_mapped_explicitly(automatic):
    from tests.test_workbook_plan import workbook

    system = automatic
    filename = "custom-course.xlsx"
    content = workbook(
        [
            (
                "Chưa đặt tên",
                (("Mã nội bộ", "Tên hiển thị", "Khối lượng"), ("HP-MANUAL", "Học phần QA", 3)),
            ),
            ("Thông tin", (("Ghi chú",), ("Cách đọc tệp",))),
            ("Dữ liệu khác", (("Mã NV", "Là giảng viên"), ("NV001", True))),
        ]
    ).getvalue()
    with system["engine"].begin() as conn:
        conn.execute(
            text("""
            UPDATE app.dataset SET domain='academic',
            owner_department_id=(SELECT department_id FROM app.department WHERE department_code='PDT')
            WHERE dataset_id=31
        """)
        )
    system["user"]["roles"] = ["ACADEMIC_STAFF"]
    options = {
        "import_type": "academic_course",
        "field_mapping": {
            "course_code": "Mã nội bộ",
            "course_name": "Tên hiển thị",
            "credit_hours": "Khối lượng",
        },
    }
    files = {"file": (filename, content)}
    discovery = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/imports/workbook-plan",
            files=files,
            data={"dataset_id": 31},
        )
    ).json()
    assert [sheet["status"] for sheet in discovery["sheets"]] == [
        "manual",
        "skipped",
        "forbidden_domain",
    ]
    for sheet_name in ("Dữ liệu khác", "Chưa đặt tên"):
        response = asyncio.run(
            system["request"](
                "POST",
                "/ingestion/uploads",
                files=files,
                data={
                    "dataset_id": 31,
                    "import_options": json.dumps(options),
                    "parser_options": json.dumps({"sheet_name": sheet_name}),
                },
            )
        )
        assert response.status_code == (403 if sheet_name == "Dữ liệu khác" else 202), response.text
    job_id = response.json()["ingestion_job_id"]
    system["ingestion"]()
    profile, _, synced = publish(system, job_id)
    assert synced["status"] == "SYNCED", synced
    assert synced["result"]["entities"] == {"course": 1}
    assert profile.business_import["source_binding"]["sheet_names"] == ["Chưa đặt tên"]


def test_course_alias_workbook_and_staff_header_approval(automatic):
    system = automatic
    filename = "06_Alias_va_cot_bo_sung.xlsx"
    content = (Path(__file__).parent / "fixtures" / "academic" / filename).read_bytes()
    workflow = "academic_course"
    base = f"/ingestion/mapping/31/EXCEL/{workflow}"
    with system["engine"].begin() as conn:
        conn.execute(
            text("""
            UPDATE app.dataset SET domain='academic',
                owner_department_id=(SELECT department_id FROM app.department WHERE department_code='PDT')
            WHERE dataset_id=31
        """)
        )

    def request(method, path, **kwargs):
        return asyncio.run(system["request"](method, path, **kwargs))

    def check(data, options):
        result = request(
            "POST",
            "/ingestion/imports/file-layout",
            data={"domain": "academic", "dataset_id": 31, "import_options": json.dumps(options)},
            files={"file": (filename, data)},
        )
        assert result.status_code == 200, result.text
        layout = result.json()
        assert "sample" not in layout
        return request(
            "POST",
            "/ingestion/imports/analyze",
            json={
                "domain": "academic",
                "dataset_id": 31,
                "source_type": "EXCEL",
                "columns": layout["columns"],
                "column_kinds": layout["column_kinds"],
                "options": options,
            },
        )

    options = {"import_type": workflow}
    configured = request(
        "PUT", base, json={"revision": 0, "reason": "Kiểm thử", "extensions": ["Ghi chú QA"]}
    )
    assert configured.status_code == 200, configured.text
    first_revision = configured.json()["revision"]
    system["user"]["roles"] = ["ACADEMIC_STAFF"]
    verified = check(content, options)
    assert verified.status_code == 200, verified.text
    assert verified.json()["field_mapping"]["course_code"] == "Mã HP"
    assert verified.json()["extensions"] == ["Ghi chú QA"]
    assert set(verified.json()["bronze_only"]) == {"Mã khoa", "Khoa quản lý"}
    old_job = upload(
        system, content, filename=filename, options={**options, "mapping_revision": first_revision}
    )

    workbook = load_workbook(BytesIO(content))
    workbook.active["A1"] = "Mã HP nội bộ"
    changed = BytesIO()
    workbook.save(changed)
    workbook.close()
    custom = changed.getvalue()
    missing = check(custom, options)
    assert missing.status_code == 422, missing.text
    details = missing.json()["error"]["details"]
    assert details["issues"][0]["field"] == "course_code"
    assert details["suggestions"]["Mã HP nội bộ"][0]["field"] == "course_code"
    blocked = request(
        "POST",
        "/ingestion/uploads",
        data={"dataset_id": 31, "import_options": json.dumps(options)},
        files={"file": (filename, custom)},
    )
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "IMPORT_COLUMN_REQUIRED"
    supplied = {**options, "field_mapping": {"course_code": "Mã HP nội bộ"}}
    confirmed = check(custom, supplied)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["field_mapping"]["course_code"] == "Mã HP nội bộ"
    assert confirmed.json()["extensions"] == ["Ghi chú QA"]
    assert "Mã HP nội bộ" not in confirmed.json()["bronze_only"]

    proposal = {
        "kind": "HEADER",
        "field": "course_code",
        "target_value": "course_code",
        "source_value": "Mã HP nội bộ",
    }
    submitted = request("POST", f"{base}/value-requests", json=proposal)
    assert submitted.status_code == 201, submitted.text
    assert check(custom, options).status_code == 422
    request_id = submitted.json()["request_id"]
    review = {"decision": "APPROVED", "reason": "Xác nhận tiêu đề của nguồn"}
    review_path = f"{base}/value-requests/{request_id}"
    assert request("PATCH", review_path, json=review).status_code == 403
    system["user"]["roles"] = ["DATA_ADMIN"]
    approved = request("PATCH", review_path, json=review)
    assert approved.status_code == 200, approved.text
    revision = approved.json()["revision"]
    assert revision > first_revision
    final = check(custom, options)
    assert final.status_code == 200, final.text
    assert final.json()["field_mapping"]["course_code"] == "Mã HP nội bộ"

    profile, _, synced = publish(system, old_job)
    assert synced["status"] == "SYNCED", synced
    assert profile.business_import["mapping_revision"] == first_revision
    assert profile.business_import["field_mapping"]["course_code"] == "Mã HP"
    assert profile.business_import["extension_columns"] == ["Ghi chú QA"]
    with system["engine"].connect() as conn:
        evidence = conn.scalar(
            text("SELECT bronze_output FROM app.ingestion_job WHERE ingestion_job_id=:id"),
            {"id": old_job},
        )
    uri = urlsplit(evidence["uri"])
    response = bronze_client().get_object(
        uri.netloc, uri.path.lstrip("/"), version_id=evidence["version_id"]
    )
    try:
        assert response.read() == content
    finally:
        response.close()
        response.release_conn()


@pytest.fixture
def missing_admissions_program(automatic):
    filename = "Negative_Thieu_chuong_trinh.xlsx"
    content = (Path(__file__).parent / "fixtures" / "admissions" / "2026" / filename).read_bytes()
    with automatic["engine"].begin() as conn:
        conn.execute(text("UPDATE app.dataset SET domain='admissions' WHERE dataset_id=31"))
        conn.execute(
            text("""
            INSERT INTO app.admission_year(year_label,start_date,end_date,status)
            VALUES ('2026-2027','2026-01-01','2026-12-31','OPEN');
            INSERT INTO app.admission_method(method_code,method_name,max_score)
            VALUES ('QA-THPT','Điểm thi THPT',30)
        """)
        )
        assert conn.scalar(text("SELECT count(*) FROM app.program")) == 0
    return automatic, filename, content


def test_registration_file_cannot_be_imported_as_method_catalog(missing_admissions_program):
    system, filename, content = missing_admissions_program
    with system["engine"].begin() as conn:
        conn.execute(
            text("""
            UPDATE app.dataset SET upload_import_types='["admissions_method_catalog"]'::jsonb
            WHERE dataset_id=31
        """)
        )
    files = {"file": (filename, content)}
    options = {"import_type": "admissions_method_catalog"}
    preview = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/imports/file-layout",
            files=files,
            data={"domain": "admissions", "dataset_id": 31, "import_options": json.dumps(options)},
        )
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["reference_issues"][0]["suggested_workflow"] == "admissions_registration"

    # A dataset with one configured workflow also selects it when the client omits options.
    result = asyncio.run(
        system["request"]("POST", "/ingestion/uploads", files=files, data={"dataset_id": 31})
    )
    assert result.status_code == 422, result.text
    assert result.json()["error"]["code"] == "IMPORT_WORKFLOW_LAYOUT_MISMATCH"
    with system["engine"].connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM app.ingestion_job")) == 0

    result = import_csv(
        system, "admissions_method_catalog", "Mã phương thức,Thang điểm\nQA-THPT,40\n"
    )
    assert result["status"] == "SYNCED", result


@pytest.mark.parametrize("mode", ["INSERT", "UPDATE", "UPSERT"])
def test_registration_missing_program_is_blocked_in_every_write_mode(
    missing_admissions_program, mode
):
    system, filename, content = missing_admissions_program
    options = {"import_type": "admissions_registration", "write_mode": mode}
    data = {"dataset_id": 31, "import_options": json.dumps(options)}
    files = {"file": (filename, content)}
    preview = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/imports/file-layout",
            data={**data, "domain": "admissions"},
            files=files,
        )
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["value_issues"] == []
    (reference,) = preview.json()["reference_issues"]
    assert reference["field"] == "program_code"
    assert reference["column"] == "Mã chương trình"
    assert reference["value"] == "QA-NOT-FOUND"
    assert reference["locator"] == "sheet:Hồ sơ đăng ký:row:2"

    blocked = asyncio.run(system["request"]("POST", "/ingestion/uploads", data=data, files=files))
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["error"]["code"] == "IMPORT_REFERENCE_VALIDATION_FAILED"
    with system["engine"].connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM app.ingestion_job")) == 0

    if mode == "UPSERT":
        job_id = upload(
            system,
            content,
            filename=filename,
            options={**options, "processing_mode": "bronze_only"},
        )
        status = asyncio.run(
            system["request"]("GET", f"/ingestion/jobs/{job_id}/business-import")
        ).json()
        assert status["bronze_only"] is True
        assert status["bronze_status"] == "SUCCESS"
        with system["engine"].connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM app.auto_pipeline_job")) == 0
            evidence = conn.scalar(text("SELECT bronze_output FROM app.ingestion_job"))
        uri = urlsplit(evidence["uri"])
        assert (
            bronze_client()
            .stat_object(uri.netloc, uri.path.lstrip("/"), version_id=evidence["version_id"])
            .size
            > 0
        )

    # A valid reference at intake can disappear before the Gold transaction.
    with system["engine"].begin() as conn:
        conn.execute(
            text("""
            WITH major AS (
                INSERT INTO app.major(major_code,major_name,department_id)
                SELECT 'QA-MAJOR','QA',department_id FROM app.department WHERE department_code='PDT'
                RETURNING major_id
            )
            INSERT INTO app.program(program_code,program_name,major_id,degree_level)
            SELECT 'QA-VALID','QA',major_id,'BACHELOR' FROM major
        """)
        )
    workbook = load_workbook(BytesIO(content))
    workbook.active["F2"] = "QA-VALID"
    valid = BytesIO()
    workbook.save(valid)
    workbook.close()
    job_id = upload(system, valid.getvalue(), filename=filename, options=options)
    with system["engine"].begin() as conn:
        conn.execute(text("DELETE FROM app.program WHERE program_code='QA-VALID'"))
    profile, _, blocked = publish(system, job_id)
    assert profile.business_import["field_mapping"]["program_code"] == "Mã chương trình"
    assert blocked["status"] == "BLOCKED", blocked
    assert blocked["error_code"] == "IMPORT_REFERENCE_MISSING"
    assert blocked["error_report"]["issues"][0]["field"] == "program_code"
    with system["engine"].connect() as conn:
        for table in ("program", "applicant", "admission", "business_import_change"):
            assert conn.scalar(text(f"SELECT count(*) FROM app.{table}")) == 0


def test_position_value_mapping_request_approval_and_recheck(automatic):
    from tests.test_workbook_plan import workbook

    system = automatic
    base = "/ingestion/mapping/31/EXCEL/hr_position_catalog"
    file = workbook(
        [
            (
                "Chức vụ",
                (
                    ("Mã chức vụ", "Tên chức vụ", "Cấp chức vụ"),
                    ("CV-01", "Chuyên viên A", "Chuyên viên"),
                    ("CV-02", "Chuyên viên B", "chuyen   vien"),
                ),
            )
        ]
    ).getvalue()

    def request(method, path, **kwargs):
        return asyncio.run(system["request"](method, path, **kwargs))

    def preview():
        response = request(
            "POST",
            "/ingestion/imports/file-layout",
            data={
                "dataset_id": "31",
                "domain": "hr",
                "import_options": json.dumps({"import_type": "hr_position_catalog"}),
            },
            files={"file": ("positions.xlsx", file)},
        )
        assert response.status_code == 200, response.text
        return response.json()

    system["user"]["roles"] = ["HR_STAFF"]
    original = preview()
    (group,) = original["value_issue_groups"]
    assert group["affected_rows"] == 2
    assert [loc["row_number"] for loc in group["locations"]] == [2, 3]
    assert {choice["value"] for choice in group["choices"]} == {"Staff", "Management", "Leadership"}
    payload = {"field": "position_level", "source_value": "Chuyên viên", "target_value": "Staff"}
    requests = f"{base}/value-requests"
    assert (
        request("POST", requests, json={**payload, "target_value": "Specialist"}).status_code == 422
    )
    proposal = request("POST", requests, json=payload)
    assert proposal.status_code == 201, proposal.text
    request_id = proposal.json()["request_id"]
    assert request("POST", requests, json=payload).json()["request_id"] == request_id
    assert len(preview()["value_issues"]) == 2
    approval = {"decision": "APPROVED", "reason": "Nhân sự xác nhận cấp chuyên viên"}
    assert request("PATCH", f"{requests}/{request_id}", json=approval).status_code == 403
    assert request("GET", requests).status_code == 403
    assert request("GET", "/ingestion/mapping/value-requests").status_code == 403
    system["user"]["roles"] = ["ACADEMIC_STAFF"]
    assert request("POST", requests, json=payload).status_code in (403, 422)
    system["user"]["roles"] = ["DATA_ADMIN"]
    assert request("GET", requests).json()[0]["request_id"] == request_id
    assert request("GET", "/ingestion/mapping/value-requests").json()[0]["pending_count"] == 1
    reviewed = request("PATCH", f"{requests}/{request_id}", json=approval)
    assert reviewed.status_code == 200, reviewed.text
    revision = reviewed.json()["revision"]
    assert revision > 0
    assert request("PATCH", f"{requests}/{request_id}", json=approval).status_code == 409
    assert request("GET", base).json()[0]["configuration"]["value_aliases"]["position_level"] == {
        "Chuyên viên": "Staff"
    }
    system["user"]["roles"] = ["HR_STAFF"]
    assert preview()["value_issue_groups"] == []
    system["user"]["roles"] = ["DATA_ADMIN"]
    job = upload(
        system,
        file,
        filename="positions.xlsx",
        options={"import_type": "hr_position_catalog", "mapping_revision": revision},
    )
    profile, _, result = publish(system, job)
    assert result["status"] == "SYNCED", result
    assert profile.business_import["mapping_revision"] == revision
    with system["engine"].connect() as conn:
        assert conn.execute(
            text(
                "SELECT position_level FROM app.position WHERE position_code IN ('CV-01','CV-02') ORDER BY position_code"
            )
        ).scalars().all() == ["Staff", "Staff"]


def test_staff_vietnamese_file_to_employee_and_lecturer_reimport(automatic):
    system = automatic
    content = "Mã NV,Họ Và Tên,Là giảng viên,Trạng thái nhân viên,Học vị,Email,Số điện thoại\n NV001 ,Nguyễn An,Có,AcTiVe,Tiến sĩ,an@example.test,0012345\n"
    for _ in range(2):
        job = upload(system, content)
        profile, silver, synced = publish(system, job)
        assert profile.entity == "import_hr_employee_v1"
        assert synced["status"] == "SYNCED", synced
        assert synced["result"]["entities"] == {"employee": 1, "lecturer": 1}
        publisher = SilverPublicationService(
            repository=SilverRepository(system["engine"]),
            storage=MinioSilverStore(silver_writer_client(), settings.minio_bucket_silver),
            contracts=profile.contracts,
            scope=profile.scope,
        )
        snapshot = silver["result"]["publication"]["snapshot_id"]
        analytic = publisher.read_snapshot(snapshot)[profile.entity][0]
        assert analytic["employee_code"] == "NV001"
        assert analytic["employee_status"] == "ACTIVE"
        assert analytic["academic_degree"] == "Ph.D."
        assert not {"full_name", "email", "phone", "_business_import_row"} & analytic.keys()
    with system["engine"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM app.employee")).scalar_one() == 1
        result = conn.execute(
            text(
                "SELECT e.full_name,e.phone,l.academic_degree FROM app.employee e JOIN app.lecturer l USING(employee_id)"
            )
        ).one()
        assert result == ("Nguyễn An", "0012345", "Ph.D.")
        assert (
            conn.execute(text("SELECT count(*) FROM app.business_import_change")).scalar_one() == 4
        )
    system["user"]["roles"] = ["HR_STAFF"]
    response = asyncio.run(system["request"]("GET", f"/ingestion/jobs/{job}/business-import"))
    assert response.status_code == 200, response.text
    assert response.json()["database_committed"] is True
    assert response.json()["database_result"]["tables"]["lecturer"]["unchanged"] == 1
    url = f"/ingestion/jobs/{job}/business-import/preview"
    preview = asyncio.run(system["request"]("GET", url))
    assert preview.status_code == 200, preview.text
    assert preview.json()["status"] == "READY"
    assert preview.json()["tables"]["lecturer"]["unchanged"] == 1
    assert "Nguyễn An" not in preview.text
    assert "plan_ref" not in preview.json()
    system["user"]["roles"] = ["ACADEMIC_STAFF"]
    response = asyncio.run(system["request"]("GET", f"/ingestion/jobs/{job}/business-import"))
    assert response.status_code in {403, 404}
    assert asyncio.run(system["request"]("GET", url)).status_code in {403, 404}


def test_real_excel_file_with_explicit_header_mapping(automatic):
    book = Workbook()
    book.active.append(
        ["Mã nội bộ", "Tên cán bộ", "Là giảng viên", "employee_status", "Ghi chú", "Học vị"]
    )
    book.active.append(["0007", "Trần Bình", True, "ACTIVE", "Giữ trong Bronze", None])
    output = BytesIO()
    book.save(output)
    job = upload(
        automatic,
        output.getvalue(),
        filename="staff.xlsx",
        options={
            "import_type": "hr_employee",
            "field_mapping": {"employee_code": "Mã nội bộ", "full_name": "Tên cán bộ"},
            "ignored_columns": ["Ghi chú"],
        },
    )
    _, _, result = publish(automatic, job)
    assert result["status"] == "SYNCED", result
    with automatic["engine"].connect() as conn:
        assert conn.execute(text("SELECT employee_code,full_name FROM app.employee")).one() == (
            "0007",
            "Trần Bình",
        )


def test_alias_conflicts_saved_to_job_report_and_no_business_writes(automatic):
    job = upload(
        automatic, "Mã NV,Họ Tên,Họ Và Tên,Là giảng viên,employee_status\nNV001,A,B,Có,ACTIVE\n"
    )
    from app.modules.pipeline.services import silver_worker

    assert silver_worker.run_once(automatic["engine"], "import-mapping-test")
    with automatic["engine"].connect() as conn:
        result = conn.execute(
            text(
                "SELECT status,error_code,result FROM app.auto_pipeline_job WHERE ingestion_job_id=:id"
            ),
            {"id": job},
        ).one()
        assert result[0] == "FAILED"
        assert result[1] == "IMPORT_MAPPING_AMBIGUOUS"
        assert result[2]["error_report"]["issues"][0]["columns"] == ["Họ Tên", "Họ Và Tên"]
        assert conn.execute(text("SELECT count(*) FROM app.employee")).scalar_one() == 0


def test_api_contracts_and_mapping_follow_staff_domain(automatic):
    system = automatic
    system["user"]["roles"] = ["HR_STAFF"]
    response = asyncio.run(system["request"]("GET", "/ingestion/import-types"))
    assert response.status_code == 200
    assert {c["domain"] for c in response.json()} == {"hr"}
    assert {c["import_type"] for c in response.json()} >= {
        "hr_position_catalog",
        "hr_qualification_catalog",
    }
    response = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/imports/analyze",
            json={
                "domain": "hr",
                "columns": ["Mã NV", "Họ Tên", "Là giảng viên"],
                "options": {"import_type": "hr_employee"},
            },
        )
    )
    assert response.status_code == 200, response.text
    assert response.json()["field_mapping"]["full_name"] == "Họ Tên"
    response = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/imports/analyze",
            json={
                "domain": "admissions",
                "columns": ["Mã thí sinh"],
                "options": {"import_type": "admissions_registration"},
            },
        )
    )
    assert response.status_code == 403


def test_last_table_database_constraint_rolls_back_employee_identity_and_audit(automatic):
    with automatic["engine"].begin() as conn:
        conn.execute(
            text(
                "CREATE FUNCTION app.reject_test_lecturer() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE check_violation USING MESSAGE='test constraint'; END $$"
            )
        )
        conn.execute(
            text(
                "CREATE TRIGGER reject_test_lecturer BEFORE INSERT ON app.lecturer FOR EACH ROW EXECUTE FUNCTION app.reject_test_lecturer()"
            )
        )
    job = upload(automatic, "Mã NV,Họ Tên,Là giảng viên,employee_status\nNV001,An,Có,ACTIVE\n")
    _, _, result = publish(automatic, job)
    assert result["status"] == "BLOCKED", result
    with automatic["engine"].connect() as conn:
        for entity in ("employee", "lecturer", "gold_record_identity", "business_import_change"):
            assert conn.execute(text(f"SELECT count(*) FROM app.{entity}")).scalar_one() == 0


@pytest.mark.parametrize(
    ("workflow", "domain", "content", "expected_columns"),
    [
        (
            "hr_assignment",
            "hr",
            "Mã phân công,Mã NV,Mã phòng,Mã chức vụ,Ngày bắt đầu,Trạng thái phân công\nPC001,NV001,PNS,GV,2026-01-01,ACTIVE\n",
            {"Mã NV", "Mã chức vụ"},
        ),
        (
            "academic_curriculum",
            "academic",
            "Mã chương trình,Phiên bản,Mã khung,Tên khung,Mã học phần\nCNTT,2026,K26,Khung,CS001\n",
            {"Mã chương trình", "Mã học phần"},
        ),
    ],
)
def test_unresolved_catalog_blocks_upload_even_with_old_confirmation(
    automatic, workflow, domain, content, expected_columns
):
    with automatic["engine"].begin() as conn:
        conn.execute(
            text("UPDATE app.dataset SET domain=:domain WHERE dataset_id=31"), {"domain": domain}
        )
    options = {
        "import_type": workflow,
        "reference_confirmations": {
            "employee_code": "Mã NV",
            "position_code": "Mã chức vụ",
            "program_code": "Mã chương trình",
            "course_code": "Mã học phần",
        },
    }
    response = asyncio.run(
        automatic["request"](
            "POST",
            "/ingestion/uploads",
            data={"dataset_id": 31, "import_options": json.dumps(options)},
            files={"file": ("reference.csv", content.encode())},
        )
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "IMPORT_REFERENCE_VALIDATION_FAILED"
    issues = error["details"]["issues"]
    assert {issue["column"] for issue in issues} == expected_columns
    assert all(issue["value"] and issue["catalog"] and issue["row_number"] == 2 for issue in issues)
    with automatic["engine"].connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM app.ingestion_job")) == 0


def test_preparation_checks_uploader_account_again(automatic):
    job = upload(
        automatic,
        "Mã NV,Họ Tên,Là giảng viên,Trạng thái nhân viên\nNV001,Nguyễn An,Có,ACTIVE\n",
    )
    with automatic["engine"].begin() as conn:
        conn.execute(
            text("UPDATE app.app_user SET is_active=false WHERE app_user_id=:id"),
            {"id": int(automatic["user"]["sub"])},
        )
    _, _, result = publish(automatic, job)
    assert result["status"] == "BLOCKED"
    assert result["preparation"]["preview"]["error_report"]["code"] == "IMPORT_ACTOR_FORBIDDEN"
    with automatic["engine"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM app.employee")).scalar_one() == 0


def test_retry_replans_when_postgres_changes_after_preview(automatic, monkeypatch):
    job = upload(
        automatic,
        "Mã NV,Họ Tên,Là giảng viên,Trạng thái nhân viên\nNV001,Nguyễn An,Có,ACTIVE\n",
    )
    prepare = gold_business_sync._prepare_import

    def add_employee_after_preview(*args, **kwargs):
        fingerprint = prepare(*args, **kwargs)
        with automatic["engine"].begin() as conn:
            conn.execute(
                text("""
                INSERT INTO app.employee(employee_code,full_name,employee_status)
                VALUES ('NV001','Bản ghi đến song song','ACTIVE')
            """)
            )
        return fingerprint

    with monkeypatch.context() as patch:
        patch.setattr(gold_business_sync, "_prepare_import", add_employee_after_preview)
        _, _, result = publish(automatic, job)
    assert result["status"] == "BLOCKED"
    assert result["error_code"] == "IMPORT_PLAN_STALE"
    assert result["preparation"]["preview"]["tables"]["employee"]["inserted"] == 1
    with automatic["engine"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM app.lecturer")).scalar_one() == 0

    url = f"/pipeline/gold/jobs/{result['gold_job_id']}/database-sync/retry"
    response = asyncio.run(automatic["request"]("POST", url))
    assert response.status_code == 202, response.text
    assert gold_business_sync.run_once(automatic["engine"])
    with automatic["engine"].connect() as conn:
        status, preparation = conn.execute(
            text("SELECT status,preparation FROM app.gold_sync_job WHERE gold_job_id=:id"),
            {"id": result["gold_job_id"]},
        ).one()
        assert status == "SYNCED"
        assert preparation["preview"]["tables"]["employee"]["updated"] == 1
        assert conn.execute(text("SELECT count(*) FROM app.lecturer")).scalar_one() == 1


@pytest.mark.parametrize(
    ("domain", "kind", "content", "counts"),
    [
        (
            "academic",
            "academic_curriculum_catalog",
            "Mã chương trình,Phiên bản,Mã khung chương trình,Tên khung chương trình,Trạng thái\nCNTT,2026,K26,Khung 2026,ACTIVE\n",
            {"curriculum": 1},
        ),
        (
            "academic",
            "academic_curriculum",
            "Mã chương trình,Phiên bản,Mã khung,Tên khung,Mã học phần\nCNTT,2026,K26,Khung 2026,CS001\nCNTT,2026,K26,Khung 2026,CS002\n",
            {"curriculum": 1, "curriculum_course": 2},
        ),
        (
            "admissions",
            "admissions_registration",
            "Mã TS,Họ Tên,Mã chương trình,Nguyện vọng,Trạng thái đăng ký\nTS001,Trần An,CNTT,1,APPLIED\nTS001,Trần An,QTKD,2,APPLIED\n",
            {"applicant": 1, "admission": 2},
        ),
    ],
)
def test_department_multi_table_file_and_reimport(automatic, domain, kind, content, counts):
    system = automatic
    with system["engine"].begin() as conn:
        conn.execute(
            text("UPDATE app.dataset SET domain=:domain WHERE dataset_id=31"), {"domain": domain}
        )
        conn.execute(
            text(
                "INSERT INTO app.major(major_code,major_name,department_id) VALUES('CNTT','CNTT',(SELECT department_id FROM app.department WHERE department_code='PDT'))"
            )
        )
        conn.execute(
            text(
                "INSERT INTO app.program(program_code,program_name,major_id,degree_level) SELECT code,code,major_id,'BACHELOR' FROM app.major CROSS JOIN (VALUES ('CNTT'),('QTKD')) p(code)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO app.course(course_code,course_name,credit_hours) VALUES('CS001','CS001',3),('CS002','CS002',3)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO app.admission_year(year_label,start_date,end_date,status) VALUES('2026','2026-01-01','2026-12-31','OPEN')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO app.admission_method(method_code,method_name,max_score) VALUES('THPT','THPT',30)"
            )
        )
    context = {"year_label": "2026", "method_code": "THPT"} if domain == "admissions" else {}
    for attempt in range(2):
        job = upload(system, content, options={"import_type": kind, "context": context})
        _, _, synced = publish(system, job)
        assert synced["status"] == "SYNCED", synced
        assert synced["result"]["entities"] == counts
        preview = synced["preparation"]["preview"]
        assert preview["context"] == context
        action = "inserted" if attempt == 0 else "unchanged"
        assert {table: entries[action] for table, entries in preview["tables"].items()} == counts
    with system["engine"].connect() as conn:
        for entity, expected in counts.items():
            assert conn.execute(text(f"SELECT count(*) FROM app.{entity}")).scalar_one() == expected
        assert conn.execute(text("SELECT count(*) FROM app.program")).scalar_one() == 2
        assert conn.execute(text("SELECT count(*) FROM app.course")).scalar_one() == 2
        if kind == "academic_curriculum_catalog":
            assert conn.scalar(text("SELECT count(*) FROM app.curriculum_course")) == 0
        if domain == "admissions":
            metrics = dict(
                conn.execute(
                    text(
                        "SELECT metric,value FROM gold.current_metrics WHERE metric IN ('distinct_applicant_count','registration_count')"
                    )
                ).all()
            )
            assert metrics == {"distinct_applicant_count": 1, "registration_count": 2}


def test_academic_records_import_in_dependency_order_and_reuse_database_keys(automatic):
    system = automatic
    with system["engine"].begin() as conn:
        conn.execute(text("UPDATE app.dataset SET domain='academic' WHERE dataset_id=31"))
        conn.execute(
            text("""
                WITH major AS (
                    INSERT INTO app.major(major_code,major_name,department_id)
                    SELECT 'CNTT','CNTT',department_id FROM app.department WHERE department_code='PDT'
                    RETURNING major_id
                )
                INSERT INTO app.program(program_code,program_name,major_id,degree_level)
                SELECT 'CNTT','Công nghệ thông tin',major_id,'BACHELOR' FROM major
            """)
        )
        conn.execute(
            text("""
                INSERT INTO app.admission_year(year_label,start_date,end_date,status)
                VALUES ('2026','2026-01-01','2026-12-31','OPEN');
                INSERT INTO app.course(course_code,course_name,credit_hours) VALUES ('CS001','Cơ sở',3);
                INSERT INTO app.semester(semester_code,academic_year,start_date,end_date,status)
                VALUES ('2026-1','2026-2027','2026-09-01','2026-12-31','Completed')
            """)
        )

    def import_file(kind, content):
        return import_csv(system, kind, content)

    students = (
        "MSSV,Họ và tên,Mã chương trình,Năm nhập học,Trạng thái sinh viên\n"
        "2026010001,Nguyễn An,CNTT,2026,Đang học\n"
        "2026010002,Trần Bình,CNTT,2026,Đang học\n"
    )
    classes = (
        "Mã lớp học phần,Mã môn,Mã học kỳ,Sĩ số tối đa,Trạng thái lớp\n"
        "CS001-2026-1-01,CS001,2026-1,40,Đã hoàn thành\n"
    )
    enrollment = (
        "Mã SV,Mã lớp,Ngày đăng ký,Trạng thái\n"
        "2026010001,CS001-2026-1-01,2026-08-21,Đã hoàn thành\n"
        "2026010002,CS001-2026-1-01,2026-08-22,REGISTERED\n"
    )
    grades = (
        "Mã SV,Mã lớp,Điểm giữa kỳ,Điểm tổng kết,Điểm hệ 4,Điểm chữ,Ngày đăng ký\n"
        "2026010001,CS001-2026-1-01,7,8.2,3.5,b+,2026-08-21\n"
        "2026010002,CS001-2026-1-01,0,4.9,1,D,\n"
    )
    for kind, content, table, total in (
        ("academic_student", students, "student", 2),
        ("academic_class", classes, "class", 1),
    ):
        result = import_file(kind, content)
        assert result["status"] == "SYNCED", result
        assert result["result"]["entities"] == {table: total}

    missing_status = "Mã SV,Mã lớp,Ngày đăng ký\n" + "2026010002,CS001-2026-1-01,2026-08-22\n" * 300

    def enrollment_preflight(mode):
        response = asyncio.run(
            system["request"](
                "POST",
                "/ingestion/imports/file-layout",
                files={"file": ("enrollment.csv", missing_status.encode())},
                data={
                    "domain": "academic",
                    "dataset_id": "31",
                    "import_options": json.dumps(
                        {
                            "import_type": "academic_enrollment",
                            "write_mode": mode,
                        }
                    ),
                },
            )
        )
        assert response.status_code == 200, response.text
        return response.json()["value_issue_groups"]

    for mode in ("INSERT", "UPSERT"):
        (group,) = enrollment_preflight(mode)
        assert (group["field"], group["code"], group["affected_rows"]) == (
            "enrollment_status",
            "IMPORT_VALUE_REQUIRED",
            300,
        )
        assert group["locations"][0]["row_number"] == 2

    before_enrollment = import_file("academic_enrollment_grade", grades)
    assert before_enrollment["status"] == "BLOCKED", before_enrollment
    assert before_enrollment["error_code"] == "IMPORT_ACADEMIC_ENROLLMENT_REQUIRED"
    assert [item["column"] for item in before_enrollment["error_report"]["issues"]] == [
        "Mã lớp"
    ] * 2

    late_enrollment = import_file(
        "academic_enrollment", enrollment.replace("2026-08-22", "2027-01-01")
    )
    assert late_enrollment["status"] == "BLOCKED", late_enrollment
    assert late_enrollment["error_code"] == "IMPORT_DATE_RANGE_INVALID"
    with system["engine"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM app.enrollment")).scalar_one() == 0

    result = import_file("academic_enrollment", enrollment)
    assert result["status"] == "SYNCED", result
    assert result["result"]["entities"] == {"enrollment": 2}
    assert enrollment_preflight("UPSERT") == enrollment_preflight("UPDATE") == []
    assert enrollment_preflight("INSERT")[0]["affected_rows"] == 300
    for mode in ("UPSERT", "UPDATE"):
        job = upload(
            system,
            "Mã SV,Mã lớp\n2026010002,CS001-2026-1-01\n",
            options={
                "import_type": "academic_enrollment",
                "write_mode": mode,
            },
        )
        assert publish(system, job)[2]["status"] == "SYNCED"

    invalid_grades = import_file(
        "academic_enrollment_grade",
        grades.replace("2026-08-21", "2026-08-22").replace("4.9,1,D", "4.9,5,D"),
    )
    assert invalid_grades["status"] == "BLOCKED", invalid_grades
    assert {
        issue["code"]: issue["column"] for issue in invalid_grades["error_report"]["issues"]
    } == {
        "IMPORT_GRADE_REGISTRATION_DATE_MISMATCH": "Ngày đăng ký",
        "IMPORT_VALUE_OUT_OF_RANGE": "Điểm hệ 4",
    }
    with system["engine"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM app.enrollment_grade")).scalar_one() == 0

    result = import_file("academic_enrollment_grade", grades)
    assert result["status"] == "SYNCED", result
    assert result["result"]["entities"] == {"enrollment_grade": 2}
    repeated = import_file("academic_enrollment_grade", grades)
    assert repeated["status"] == "SYNCED", repeated
    assert repeated["preparation"]["preview"]["tables"]["enrollment_grade"]["unchanged"] == 2
    correction = import_file(
        "academic_enrollment_grade", grades.replace(",7,8.2,3.5,b+", ",,8.7,4,A")
    )
    assert correction["status"] == "SYNCED", correction
    assert correction["preparation"]["preview"]["tables"]["enrollment_grade"]["updated"] == 1

    with system["engine"].connect() as conn:
        records = conn.execute(
            text("""
                SELECT s.student_code, s.student_status, s.admission_id, s.applicant_id,
                       c.class_status, e.enrollment_status, g.midterm_score, g.total_score,
                       g.letter_grade, g.registration_date
                FROM app.enrollment_grade g
                JOIN app.enrollment e USING (enrollment_id)
                JOIN app.student s USING (student_id)
                JOIN app.class c USING (class_id)
                ORDER BY s.student_code
            """)
        ).all()
    assert records == [
        (
            "2026010001",
            "Active",
            None,
            None,
            "Completed",
            "Completed",
            7,
            Decimal("8.7"),
            "A",
            date(2026, 8, 21),
        ),
        (
            "2026010002",
            "Active",
            None,
            None,
            "Completed",
            "Registered",
            0,
            Decimal("4.9"),
            "D",
            None,
        ),
    ]


def test_hr_catalogs_are_reused_by_assignment_and_employee_qualification(automatic):
    system = automatic
    positions = "Mã chức vụ,Tên chức vụ,Cấp chức vụ\nCV-QT,Chuyên viên quản trị,Nhân viên\n"
    qualifications = "Tên văn bằng,Loại văn bằng\nChứng chỉ Kiểm thử,Chứng chỉ\n"
    for kind, table, content in (
        ("hr_position_catalog", "position", positions),
        ("hr_qualification_catalog", "qualification", qualifications),
    ):
        result = import_csv(system, kind, content)
        assert result["status"] == "SYNCED", result
        assert result["result"]["entities"] == {table: 1}
        replay = import_csv(system, kind, content)
        assert replay["status"] == "SYNCED", replay
        assert replay["preparation"]["preview"]["tables"][table]["unchanged"] == 1

    for kind, content in (
        (
            "hr_employee",
            "Mã NV,Họ Tên,Là giảng viên,Trạng thái nhân viên\nNV-CAT,Nguyễn An,Không,ACTIVE\n",
        ),
        (
            "hr_assignment",
            "Mã phân công,Mã NV,Mã phòng,Mã chức vụ,Ngày bắt đầu,Trạng thái phân công\n"
            "PC-CAT,NV-CAT,PNS,CV-QT,2026-01-01,ACTIVE\n",
        ),
        (
            "hr_qualification",
            "Mã NV,Tên chứng chỉ,Loại chứng chỉ,Cơ sở cấp,Năm cấp\n"
            "NV-CAT,Chứng chỉ Kiểm thử,Chứng chỉ,Trường A,2026\n",
        ),
    ):
        result = import_csv(system, kind, content)
        assert result["status"] == "SYNCED", result

    change = import_csv(
        system, "hr_qualification_catalog", qualifications.replace(",Chứng chỉ\n", ",Bằng cấp\n")
    )
    assert change["status"] == "BLOCKED", change
    assert change["error_code"] == "IMPORT_QUALIFICATION_TYPE_IN_USE"
    assert change["error_report"]["issues"][0]["column"] == "Loại văn bằng"
    with system["engine"].connect() as conn:
        linked = conn.execute(
            text("""
            SELECT p.position_code, p.position_level, q.qualification_name, q.qualification_type
            FROM app.assignment a JOIN app.position p USING (position_id)
            JOIN app.employee_qualification eq USING (employee_id)
            JOIN app.qualification q USING (qualification_id)
        """)
        ).all()
    assert linked == [("CV-QT", "Staff", "Chứng chỉ Kiểm thử", "Certificate")]


def test_dedicated_admissions_datasets_share_identity_and_publish_all_workflows(automatic):
    from pathlib import Path

    from app.modules.admissions.router import router as admissions_router
    from app.modules.datasources.datasets_router import router as datasets_router
    from app.modules.viewer.router import router as viewer_router
    from tests.test_workbook_plan import workbook

    system = automatic
    for router in (admissions_router, datasets_router, viewer_router):
        system["app"].include_router(router)
    migration = (
        Path(__file__).resolve().parents[1]
        / "infra/postgres/migrations/20261204_dynamic_mapping_tuyen_sinh.sql"
    ).read_text()
    with system["engine"].begin() as conn:
        conn.execute(
            text("""
            UPDATE app.dataset SET domain='admissions', dataset_code='PTS_DANG_KY_XET_TUYEN',
                owner_department_id=(SELECT department_id FROM app.department WHERE department_code='PTS')
            WHERE dataset_id=31
        """)
        )
        conn.execute(
            text("""
            INSERT INTO app.dataset(dataset_code,dataset_name,domain,source_system_id,data_layer_id,status)
            VALUES ('OTHER_DOM','Đào tạo','academic',17,1,'ACTIVE')
        """)
        )
        conn.execute(
            text("""
            INSERT INTO app.role(role_code,role_name) VALUES ('ADMISSIONS_STAFF','Staff'),('ADMISSIONS_MANAGER','Manager')
            ON CONFLICT (role_code) DO NOTHING
        """)
        )
        conn.execute(
            text("""
            INSERT INTO app.user_role(app_user_id,role_id) SELECT :actor,role_id FROM app.role
               WHERE role_code IN ('ADMISSIONS_STAFF','ADMISSIONS_MANAGER') ON CONFLICT DO NOTHING
        """),
            {"actor": int(system["user"]["sub"])},
        )
        major = conn.scalar(
            text(
                "INSERT INTO app.major(major_code,major_name) VALUES ('QA-M','Ngành QA') RETURNING major_id"
            )
        )
        conn.execute(
            text(
                "INSERT INTO app.program(program_code,program_name,major_id,degree_level) VALUES ('QA-CT1','Chương trình QA',:major,'Bachelor')"
            ),
            {"major": major},
        )
    with system["engine"].connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(migration)
        conn.exec_driver_sql(migration)

    def request(method, path, **kwargs):
        return asyncio.run(system["request"](method, path, **kwargs))

    system["user"]["roles"] = ["ADMISSIONS_STAFF"]
    datasets = request("GET", "/datasets").json()
    assert len(datasets) == 5
    assert {row["domain"] for row in datasets} == {"admissions"}
    targets = {d["upload_import_types"][0]: d["dataset_id"] for d in datasets}
    assert len({d["source_system_id"] for d in datasets}) == 1
    assert request("GET", "/datasets?domain=academic").json() == []
    sheets = [
        (
            "Đăng ký",
            "admissions_registration",
            (
                (
                    "applicant_code",
                    "full_name",
                    "program_code",
                    "year_label",
                    "method_code",
                    "preference_rank",
                    "admission_status",
                ),
                ("QA-TS1", "Nguyễn Kiểm Thử", "QA-CT1", "QA-2026", "QA-THPT", 1, "APPLIED"),
            ),
        ),
        (
            "Năm",
            "admissions_year_catalog",
            (
                ("year_label", "start_date", "end_date", "status"),
                ("QA-2026", "2026-01-01", "2026-12-31", "OPEN"),
            ),
        ),
        (
            "Phương thức",
            "admissions_method_catalog",
            (
                ("method_code", "method_name", "max_score", "is_active"),
                ("QA-THPT", "Điểm thi", 30, True),
            ),
        ),
    ]
    inspection = request(
        "POST",
        "/ingestion/imports/workbook-plan",
        data={
            "selections": json.dumps(
                [
                    {"sheet": sheet, "dataset_id": targets[workflow], "import_type": workflow}
                    for sheet, workflow, _ in sheets
                ]
            ),
        },
        files={
            "file": (
                "admissions.xlsx",
                workbook([(sheet, rows) for sheet, _, rows in sheets]).getvalue(),
            )
        },
    )
    assert inspection.status_code == 200, inspection.text
    plan = inspection.json()
    assert plan["can_confirm"], plan
    assert plan["steps"][-1]["import_type"] == "admissions_registration"
    assert len(plan["steps"][-1]["depends_on"]) == 2
    assert plan["steps"][-1]["reference_counts"] == {
        "existing": 1,
        "planned": 2,
        "missing": 0,
        "ambiguous": 0,
    }
    assert (
        request(
            "POST",
            "/datasets",
            json={
                "dataset_code": "NO_WRITE",
                "dataset_name": "No write",
                "domain": "admissions",
                "source_system_id": 17,
            },
        ).status_code
        == 403
    )

    def deliver(kind, csv):
        response = request(
            "POST",
            "/ingestion/uploads",
            data={
                "dataset_id": str(targets[kind]),
                "import_options": json.dumps({"import_type": kind}),
            },
            files={"file": (f"{kind}.csv", csv.encode())},
        )
        assert response.status_code == 202, response.text
        assert system["ingestion"](check_all=False)
        profile, _, result = publish(system, response.json()["ingestion_job_id"])
        assert result["status"] == "SYNCED", (result.get("error_code"), result.get("error_report"))
        assert profile.business_import["source_binding"]["dataset_id"] == targets[kind]

    deliver(
        "admissions_year_catalog",
        "year_label,start_date,end_date,status\nQA-2026,2026-01-01,2026-12-31,OPEN\n",
    )
    deliver(
        "admissions_method_catalog",
        "method_code,method_name,max_score,is_active\nQA-THPT,Điểm thi,30,Có\n",
    )
    deliver(
        "admissions_registration",
        "applicant_code,full_name,program_code,year_label,method_code,preference_rank,application_date,admission_status\nQA-TS1,Nguyễn Kiểm Thử,QA-CT1,QA-2026,QA-THPT,1,2026-07-01,APPLIED\n",
    )
    deliver(
        "admissions_results",
        "applicant_code,program_code,year_label,method_code,expected_revision,admission_score,admission_status\nQA-TS1,QA-CT1,QA-2026,QA-THPT,1,25,ACCEPTED\n",
    )
    deliver(
        "admissions_enrollment",
        "applicant_code,program_code,year_label,method_code,expected_revision,enrollment_status,enrollment_date\nQA-TS1,QA-CT1,QA-2026,QA-THPT,2,CONFIRMED,2026-07-15\n",
    )
    with system["engine"].connect() as conn:
        assert conn.execute(
            text("SELECT admission_status,enrollment_status,revision FROM app.admission")
        ).one() == ("ACCEPTED", "CONFIRMED", 3)

    system["user"]["roles"] = ["ADMISSIONS_MANAGER"]
    assert len(request("GET", "/datasets").json()) == 5
    data = request(
        "GET", "/admissions/registrations", params={"dataset_id": targets["admissions_results"]}
    )
    assert data.status_code == 200
    assert data.json()["total"] == 1
    assert request("GET", "/ingestion/import-types").status_code == 403
    system["user"]["roles"] = ["VIEWER"]
    for destination in targets.values():
        metrics = request(
            "GET",
            "/viewer/domains/admissions/analytics",
            params={"dataset_id": destination, "metric": "record_count"},
        )
        assert metrics.status_code == 200, metrics.text
        assert metrics.json()["total"] > 0, metrics.text
    system["user"]["roles"] = ["DATA_ADMIN"]
    assert {d["domain"] for d in request("GET", "/datasets").json()} == {"admissions", "academic"}


def test_admissions_catalogs_support_registration_and_protect_published_scores(automatic):
    system = automatic
    with system["engine"].begin() as conn:
        conn.execute(text("UPDATE app.dataset SET domain='admissions' WHERE dataset_id=31"))
        conn.execute(
            text("""
            WITH major AS (
                INSERT INTO app.major(major_code,major_name,department_id)
                SELECT 'CNTT','CNTT',department_id FROM app.department WHERE department_code='PDT'
                RETURNING major_id
            )
            INSERT INTO app.program(program_code,program_name,major_id,degree_level)
            SELECT 'CNTT','CNTT',major_id,'BACHELOR' FROM major
        """)
        )
    years = (
        "Năm tuyển sinh,Ngày bắt đầu,Ngày kết thúc,Trạng thái\n2026,2026-01-01,2026-12-31,Đang mở\n"
    )
    methods = (
        "Mã phương thức,Tên phương thức,Thang điểm,Đang áp dụng\nTHPT-CAT,Điểm thi THPT,30,Có\n"
    )
    for kind, table, content in (
        ("admissions_year_catalog", "admission_year", years),
        ("admissions_method_catalog", "admission_method", methods),
    ):
        result = import_csv(system, kind, content)
        assert result["status"] == "SYNCED", result
        assert result["result"]["entities"] == {table: 1}
        replay = import_csv(system, kind, content)
        assert replay["status"] == "SYNCED", replay
        assert replay["preparation"]["preview"]["tables"][table]["unchanged"] == 1

    overlap = import_csv(system, "admissions_year_catalog", years.replace("\n2026,", "\n2026-2,"))
    assert overlap["status"] == "BLOCKED", overlap
    assert overlap["error_code"] == "IMPORT_ADMISSION_YEARS_OVERLAP"
    assert overlap["error_report"]["issues"][0]["column"] == "Năm tuyển sinh"

    registration_file = (
        "Mã TS,Họ và tên,Mã chương trình,Năm tuyển sinh,Mã phương thức,Nguyện vọng,Ngày đăng ký,Trạng thái đăng ký\n"
        "TS-CAT,Nguyễn An,CNTT,2026,THPT-CAT,1,2026-07-01,APPLIED\n"
    )
    registration = import_csv(system, "admissions_registration", registration_file)
    assert registration["status"] == "SYNCED", registration

    disabled = import_csv(system, "admissions_method_catalog", methods.replace(",Có\n", ",Không\n"))
    assert disabled["status"] == "SYNCED", disabled
    new_registration = import_csv(
        system, "admissions_registration", registration_file.replace("TS-CAT,", "TS-CAT-NEW,")
    )
    assert new_registration["status"] == "BLOCKED", new_registration
    assert new_registration["error_code"] == "IMPORT_ADMISSION_METHOD_INACTIVE"
    assert new_registration["error_report"]["issues"][0]["column"] == "Mã phương thức"
    replay = import_csv(system, "admissions_registration", registration_file)
    assert replay["status"] == "SYNCED", replay

    results = import_csv(
        system,
        "admissions_results",
        "Mã TS,Mã chương trình,Năm tuyển sinh,Mã phương thức,Phiên bản hiện tại,Điểm xét tuyển,Kết quả xét tuyển\n"
        "TS-CAT,CNTT,2026,THPT-CAT,1,25.5,ACCEPTED\n",
    )
    assert results["status"] == "SYNCED", results

    incompatible = import_csv(system, "admissions_method_catalog", methods.replace(",30,", ",20,"))
    assert incompatible["status"] == "BLOCKED", incompatible
    assert incompatible["error_code"] == "IMPORT_ADMISSION_METHOD_SCORE_IN_USE"
    assert incompatible["error_report"]["issues"][0]["column"] == "Thang điểm"
    with system["engine"].connect() as conn:
        linked = conn.execute(
            text("""
                SELECT y.year_label, m.method_code, m.max_score, m.is_active, a.admission_score
            FROM app.admission a JOIN app.admission_year y USING (admission_year_id)
            JOIN app.admission_method m USING (admission_method_id)
        """)
        ).all()
        assert conn.execute(text("SELECT count(*) FROM app.admission_year")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM app.applicant")).scalar_one() == 1
    assert linked == [("2026", "THPT-CAT", 30, False, Decimal("25.5"))]


@pytest.mark.parametrize("selection", ["one_sheet", "selected_sheet", "group"])
def test_major_workbook_keeps_workflow_and_mapping_through_gold_retry(automatic, selection):
    system = automatic
    chosen = "Bảng nhân sự"
    second = "Tuyển sinh đợt 2"
    missing_faculty_name = "Đơn vị thử nghiệm chưa được đối chiếu"
    with system["engine"].begin() as conn:
        conn.execute(
            text("""
            UPDATE app.dataset SET domain='academic', upload_import_types='["academic_major"]'::jsonb
            WHERE dataset_id=31
        """)
        )

        conn.execute(
            text(
                "INSERT INTO app.faculty(faculty_code, faculty_name) VALUES('KTEST','Khoa thử nghiệm')"
            )
        )

    mapping_url = "/ingestion/mapping/31/EXCEL/academic_major"
    saved = asyncio.run(
        system["request"](
            "PUT",
            mapping_url,
            json={
                "revision": 0,
                "reason": "Kiểm thử tiêu đề",
                "aliases": {"Mã CT nguồn": "major_code"},
            },
        )
    )
    assert saved.status_code == 200, saved.text

    workbook = Workbook()
    workbook.active.title = chosen
    workbook.active.append(["Mã CT nguồn", "Tên ngành", "Tên khoa"])
    workbook.active.append(["N01", "Ngành kiểm thử 1", missing_faculty_name])
    if selection != "one_sheet":
        sheet = workbook.create_sheet(second)
        sheet.append(["major_name", "Mã khoa", "major_code"])
        sheet.append(["Ngành kiểm thử 2", "KTEST", "N02"])
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    sheets = [chosen, second] if selection == "group" else [chosen]
    parser = {
        "one_sheet": {},
        "selected_sheet": {"sheet_name": chosen},
        "group": {"sheet_names": sheets},
    }[selection]
    options = {"import_type": "academic_major", "mapping_revision": 1}
    files = {"file": ("nganh.xlsx", stream.getvalue())}
    analysis = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/imports/file-layout",
            data={
                "domain": "academic",
                "dataset_id": 31,
                "parser_options": json.dumps(parser),
                "import_options": json.dumps(options),
            },
            files=files,
        )
    )
    assert analysis.status_code == 200, analysis.text
    preview = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/imports/analyze",
            json={
                "domain": "academic",
                "dataset_id": 31,
                "source_type": "EXCEL",
                "columns": analysis.json()["columns"],
                "options": options,
            },
        )
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["mapping_revision"] == 1

    accepted = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/uploads",
            data={
                "dataset_id": 31,
                "parser_options": json.dumps(parser),
                "import_options": json.dumps(options),
            },
            files=files,
        )
    )
    assert accepted.status_code == 422, accepted.text
    assert accepted.json()["error"]["code"] == "IMPORT_REFERENCE_VALIDATION_FAILED"
    assert "sample" not in analysis.json()
    assert analysis.json()["reference_issues"][0]["field"] == "faculty_code"
    assert analysis.json()["reference_issues"][0]["value"] == missing_faculty_name
    assert analysis.json()["reference_issues"][0]["sheet"] == chosen
    assert analysis.json()["reference_issues"][0]["row_number"] == 2
    with system["engine"].begin() as conn:
        old_label = conn.scalar(
            text("SELECT faculty_name FROM app.faculty WHERE faculty_code='KTEST'")
        )

    bronze = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/uploads",
            data={
                "dataset_id": 31,
                "parser_options": json.dumps(parser),
                "import_options": json.dumps({**options, "processing_mode": "bronze_only"}),
            },
            files=files,
        )
    )
    assert bronze.status_code == 202, bronze.text
    bronze_id = bronze.json()["ingestion_job_id"]
    system["ingestion"]()
    status = asyncio.run(
        system["request"]("GET", f"/ingestion/jobs/{bronze_id}/business-import")
    ).json()
    assert status["bronze_only"] is True
    assert status["bronze_status"] == "SUCCESS"
    with system["engine"].begin() as conn:
        assert (
            conn.scalar(
                text("SELECT count(*) FROM app.auto_pipeline_job WHERE ingestion_job_id=:id"),
                {"id": bronze_id},
            )
            == 0
        )
        conn.execute(
            text("UPDATE app.faculty SET faculty_name=:name WHERE faculty_code='KTEST'"),
            {"name": missing_faculty_name},
        )
    catalog = asyncio.run(
        system["request"](
            "GET",
            "/ingestion/imports/references",
            params={
                "dataset_id": 31,
                "source_type": "EXCEL",
                "workflow": "academic_major",
                "field": "faculty_code",
                "q": missing_faculty_name,
            },
        )
    )
    assert catalog.status_code == 200, catalog.text
    assert catalog.json() == [{"code": "KTEST", "name": missing_faculty_name}]
    checked_again = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/imports/file-layout",
            data={
                "domain": "academic",
                "dataset_id": 31,
                "parser_options": json.dumps(parser),
                "import_options": json.dumps(options),
            },
            files=files,
        )
    )
    assert checked_again.status_code == 200, checked_again.text
    assert checked_again.json()["reference_issues"] == []
    accepted = asyncio.run(
        system["request"](
            "POST",
            "/ingestion/uploads",
            data={
                "dataset_id": 31,
                "parser_options": json.dumps(parser),
                "import_options": json.dumps(options),
            },
            files=files,
        )
    )
    assert accepted.status_code == 202, accepted.text
    job_id = accepted.json()["ingestion_job_id"]
    with system["engine"].begin() as conn:
        conn.execute(
            text("UPDATE app.faculty SET faculty_name=:name WHERE faculty_code='KTEST'"),
            {"name": old_label},
        )
    system["ingestion"]()
    profile, _, blocked = publish(system, job_id)
    assert profile.entity == "import_academic_major_v2"
    assert profile.business_import["source_binding"]["sheet_names"] == sheets
    assert profile.business_import["source_binding"]["dataset_id"] == 31
    assert profile.business_import["mapping_revision"] == 1
    assert blocked["status"] == "BLOCKED"
    assert blocked["error_code"] == "IMPORT_REFERENCE_MISSING"
    error = blocked["error_report"]["issues"][0]
    assert error["field"] == "faculty_code"
    assert error["locator"] == f"sheet:{chosen}:row:2"

    with system["engine"].begin() as conn:
        assert conn.scalar(text("SELECT count(*) FROM app.major")) == 0
        conn.execute(
            text("UPDATE app.faculty SET faculty_name=:name WHERE faculty_code='KTEST'"),
            {"name": missing_faculty_name},
        )
    path = f"/pipeline/gold/jobs/{blocked['gold_job_id']}/database-sync/retry"
    assert asyncio.run(system["request"]("POST", path)).status_code == 202
    assert gold_business_sync.run_once(system["engine"])
    with system["engine"].connect() as conn:
        result = conn.execute(
            text("""
            SELECT status, attempt_number, error_report FROM app.gold_sync_job WHERE gold_job_id=:id
        """),
            {"id": blocked["gold_job_id"]},
        ).one()
        assert result[:2] == ("SYNCED", 2), result[2]
        assert conn.scalar(text("SELECT count(*) FROM app.major")) == len(sheets)
        assert conn.scalar(
            text("""
            SELECT count(*) FROM app.major m JOIN app.faculty d USING(faculty_id)
            WHERE d.faculty_code='KTEST'
        """)
        ) == len(sheets)
    assert asyncio.run(system["request"]("POST", path)).status_code == 409
    assert not gold_business_sync.run_once(system["engine"])

    if selection == "one_sheet":
        next_revision = asyncio.run(
            system["request"](
                "PUT",
                mapping_url,
                json={
                    "revision": 1,
                    "reason": "Phiên bản mới cho lần nạp từ Bronze",
                    "aliases": {"Mã CT nguồn": "major_code"},
                },
            )
        )
        assert next_revision.status_code == 200, next_revision.text
        replay = asyncio.run(
            system["request"](
                "POST",
                f"/ingestion/jobs/{job_id}/reimport",
                json={"import_type": "academic_major", "mapping_revision": 2},
            )
        )
        assert replay.status_code == 202, replay.text
        replay_id = replay.json()["ingestion_job_id"]
        assert replay_id != job_id
        system["ingestion"]()
        _, _, replay_result = publish(system, replay_id)
        assert replay_result["status"] == "SYNCED", replay_result["error_report"]
        with system["engine"].connect() as conn:
            before, after = (
                conn.execute(
                    text("""
                SELECT upload_input FROM app.ingestion_job WHERE ingestion_job_id IN (:old,:new)
                ORDER BY ingestion_job_id
            """),
                    {"old": job_id, "new": replay_id},
                )
                .scalars()
                .all()
            )
            assert before["import_mapping_revision"]["revision"] == 1
            assert after["import_mapping_revision"]["revision"] == 2
            assert after["replay_of_job_id"] == job_id
            assert after["sha256"] == before["sha256"]
            assert conn.scalar(text("SELECT count(*) FROM app.major")) == 1


@pytest.mark.parametrize(
    ("domain", "workflow", "field", "alias", "canonical", "header", "row", "table"),
    [
        (
            "hr",
            "hr_position_catalog",
            "position_level",
            "Bộ phận nội bộ",
            "Staff",
            "Mã chức vụ,Tên chức vụ,Cấp chức vụ",
            "CV01,Chuyên viên,{value}",
            "position",
        ),
        (
            "academic",
            "academic_course",
            "status",
            "Đang giảng dạy",
            "ACTIVE",
            "Mã học phần,Tên học phần,Số tín chỉ,Trạng thái",
            "HP01,Học phần,3,{value}",
            "course",
        ),
        (
            "admissions",
            "admissions_year_catalog",
            "status",
            "Đang nhận hồ sơ",
            "OPEN",
            "Năm tuyển sinh,Ngày bắt đầu,Ngày kết thúc,Trạng thái",
            "2027,2027-01-01,2027-12-31,{value}",
            "admission_year",
        ),
    ],
)
def test_value_dictionary_is_pinned_and_used_by_preview_silver_gold(
    automatic, domain, workflow, field, alias, canonical, header, row, table
):
    import unicodedata

    with automatic["engine"].begin() as conn:
        conn.execute(
            text("UPDATE app.dataset SET domain=:domain WHERE dataset_id=31"), {"domain": domain}
        )
    path = f"/ingestion/mapping/31/CSV/{workflow}"
    options = {"import_type": workflow}

    def preview(value):
        return asyncio.run(
            automatic["request"](
                "POST",
                "/ingestion/imports/file-layout",
                data={"dataset_id": 31, "domain": domain, "import_options": json.dumps(options)},
                files={
                    "file": (
                        "values.csv",
                        (header + "\n" + row.format(value=value) + "\n").encode(),
                    )
                },
            )
        )

    missing = preview(alias)
    assert missing.status_code == 200, missing.text
    issues = missing.json()["value_issues"]
    assert [(item["field"], item["value"], item["row_number"]) for item in issues] == [
        (field, alias, 2)
    ]
    invalid = asyncio.run(
        automatic["request"](
            "PUT",
            path,
            json={
                "reason": "Giá trị ngoài enum",
                "revision": 0,
                "value_aliases": {field: {alias: "INVALID"}},
            },
        )
    )
    assert invalid.status_code == 422, invalid.text
    saved = asyncio.run(
        automatic["request"](
            "PUT",
            path,
            json={
                "reason": "Chuẩn hóa nhãn nguồn",
                "revision": 0,
                "value_aliases": {field: {alias: canonical}},
            },
        )
    )
    assert saved.status_code == 200, saved.text
    assert (
        preview("Giá trị không xác định").json()["value_issues"][0]["code"]
        == "IMPORT_VALUE_INVALID"
    )
    variant = "  " + unicodedata.normalize("NFD", alias.upper().replace(" ", "  ")) + "  "
    assert preview(variant).json()["value_issues"] == []
    job_id = upload(
        automatic,
        header + "\n" + row.format(value=variant) + "\n",
        filename="values.csv",
        options={**options, "mapping_revision": 1},
    )
    update = asyncio.run(
        automatic["request"](
            "PUT",
            path,
            json={"reason": "Ngừng dùng nhãn", "revision": 1, "value_aliases": {}},
        )
    )
    assert update.status_code == 200, update.text
    assert preview(variant).json()["value_issues"]
    profile, _, result = publish(automatic, job_id)
    assert profile.business_import["value_aliases"][field] == {alias: canonical}
    assert result["status"] == "SYNCED", result
    with automatic["engine"].connect() as conn:
        assert conn.scalar(text(f"SELECT {field} FROM app.{table}")) == canonical


def test_faculty_catalog_uses_revision_value_mapping_and_leaves_system_departments(automatic):
    with automatic["engine"].begin() as conn:
        conn.execute(text("UPDATE app.dataset SET domain='academic' WHERE dataset_id=31"))
    options = {"import_type": "academic_faculty"}
    request = automatic["request"]
    path = "/ingestion/mapping/31/CSV/academic_faculty"
    saved = asyncio.run(
        request(
            "PUT",
            path,
            json={
                "value_aliases": {"faculty_type": {"Đơn vị học thuật": "Faculty"}},
                "reason": "Tên loại đơn vị trong tệp nguồn",
                "revision": 0,
            },
        )
    )
    assert saved.status_code == 200, saved.text
    job = upload(
        automatic,
        "Mã khoa,Tên khoa,Loại đơn vị\nCNTT,Khoa Công nghệ thông tin,ĐƠN VỊ HỌC THUẬT\n",
        options={**options, "mapping_revision": 1},
    )
    _, _, result = publish(automatic, job)
    assert result["status"] == "SYNCED", result
    job = upload(
        automatic,
        "Mã khoa,Tên khoa\nSK,Khoa Sức khỏe\n",
        options={**options, "mapping_revision": 1},
    )
    _, _, result = publish(automatic, job)
    assert result["status"] == "SYNCED", result
    with automatic["engine"].connect() as conn:
        assert conn.execute(
            text("SELECT faculty_code,faculty_type FROM app.faculty ORDER BY faculty_code")
        ).all() == [("CNTT", "Faculty"), ("SK", "Faculty")]
        codes = conn.scalars(
            text("SELECT department_code FROM app.department ORDER BY department_code")
        ).all()
        assert codes == ["PDT", "PNS", "PTS"]
    report = asyncio.run(
        request(
            "GET",
            "/ingestion/imports/faculties",
            params={"dataset_id": 31, "workflow": "academic_faculty"},
        )
    )
    assert report.status_code == 200, report.text
    assert [row["code"] for row in report.json()] == ["CNTT", "SK"]

    for role, expected in (
        ("ACADEMIC_STAFF", 200),
        ("HR_STAFF", 422),
        ("ACADEMIC_MANAGER", 403),
        ("VIEWER", 403),
    ):
        automatic["user"]["roles"] = [role]
        response = asyncio.run(
            request(
                "GET",
                "/ingestion/imports/faculties",
                params={"dataset_id": 31, "workflow": "academic_faculty"},
            )
        )
        assert response.status_code == expected, (role, response.text)


def test_faculty_migration_preserves_legacy_major_without_inventing_faculty(automatic):
    from pathlib import Path

    engine = automatic["engine"]
    with engine.begin() as conn:
        legacy_id = conn.scalar(
            text("""
            INSERT INTO app.major(major_code, major_name, department_id)
            SELECT 'OLD', 'Ngành trước nâng cấp', department_id
            FROM app.department WHERE department_code = 'PDT'
            RETURNING department_id
        """)
        )
    migration = (
        Path(__file__).resolve().parents[1]
        / "infra/postgres/migrations/20261204_faculty_catalog.sql"
    )
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(migration.read_text())
    with engine.connect() as conn:
        assert conn.execute(
            text("""
            SELECT department_id, faculty_id FROM app.major WHERE major_code = 'OLD'
        """)
        ).one() == (legacy_id, None)
        assert conn.scalar(text("SELECT count(*) FROM app.faculty")) == 0


@pytest.mark.parametrize("fail_provider", [False, True])
def test_mixed_workbook_plans_dependencies_and_keeps_original_sheet_lineage(
    automatic, fail_provider
):
    from uuid import uuid4

    from tests.test_workbook_plan import FACULTY, MAJOR, workbook

    system = automatic
    with system["engine"].begin() as conn:
        conn.execute(
            text("""
            UPDATE app.dataset SET domain='academic',
              upload_import_types='["academic_faculty","academic_major","academic_course"]'::jsonb
            WHERE dataset_id=31
        """)
        )
        assert conn.scalar(text("SELECT count(*) FROM app.faculty")) == 0
    major_second = (MAJOR[0], ("7480202", "An toàn thông tin", "CNTT"))
    course = (("Mã học phần", "Tên học phần", "Số tín chỉ"), ("HP1", "Học phần độc lập", 3))
    original = workbook(
        [
            ("Ngành A", MAJOR),
            ("Khoa", FACULTY),
            ("Ngành B", major_second),
            ("Học phần", course),
        ]
    ).getvalue()
    files = {"file": ("mixed.xlsx", original)}
    selections = [
        {"sheet": "Ngành A", "dataset_id": 31, "import_type": "academic_major"},
        {
            "sheet": "Khoa",
            "dataset_id": 31,
            "import_type": "academic_faculty",
            "write_mode": "INSERT",
        },
        {"sheet": "Ngành B", "dataset_id": 31, "import_type": "academic_major"},
        {"sheet": "Học phần", "dataset_id": 31, "import_type": "academic_course"},
    ]

    def prepare(choices, **extra):
        return asyncio.run(
            system["request"](
                "POST",
                "/ingestion/imports/workbook-plan",
                data={"selections": json.dumps(choices), **extra},
                files=files,
            )
        )

    roles = system["user"]["roles"]
    system["user"]["roles"] = ["HR_STAFF"]
    denied = prepare(selections)
    assert denied.status_code in {403, 422}
    system["user"]["roles"] = roles

    missing = prepare([selections[0]]).json()
    assert not missing["can_confirm"]
    assert missing["steps"][0]["reference_counts"]["missing"] == 1
    response = prepare(selections)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["can_confirm"], plan
    steps = plan["steps"]
    assert [step["sheets"] for step in steps] == [["Khoa"], ["Học phần"], ["Ngành A", "Ngành B"]]
    assert steps[-1]["depends_on"] == [steps[0]["step_id"]]
    assert steps[-1]["reference_counts"]["planned"] == 2

    batch_id = str(uuid4())
    response = prepare(selections, batch_id=batch_id, plan_digest=plan["plan_digest"])
    assert response.status_code == 200, response.text
    batch = response.json()
    replay = prepare(selections, batch_id=batch_id, plan_digest=plan["plan_digest"])
    assert [st["job_id"] for st in replay.json()["steps"]] == [
        st["job_id"] for st in batch["steps"]
    ]
    faculty, course_step, major = batch["steps"]
    assert major["status"] == "WAITING"
    if fail_provider:
        with system["engine"].begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.faculty(faculty_code,faculty_name) VALUES ('CNTT','Khoa có sẵn')"
                )
            )

    assert system["ingestion"](check_all=False)
    assert system["ingestion"](check_all=False)
    assert not system["ingestion"](check_all=False)
    profile, _, result = publish(system, faculty["job_id"])
    assert profile.business_import["workbook_batch"]["batch_id"] == batch_id
    assert profile.business_import["source_binding"]["sheet_names"] == ["Khoa"]
    assert result["status"] == ("BLOCKED" if fail_provider else "SYNCED")
    _, _, course_result = publish(system, course_step["job_id"])
    assert course_result["status"] == "SYNCED"
    if fail_provider:
        assert not system["ingestion"](check_all=False)
    else:
        assert system["ingestion"](check_all=False)
        profile, _, result = publish(system, major["job_id"])
        assert result["status"] == "SYNCED"
        assert profile.business_import["source_binding"]["sheet_names"] == ["Ngành A", "Ngành B"]

    status = asyncio.run(
        system["request"]("GET", f"/ingestion/imports/workbook-batches/{batch_id}")
    )
    assert status.status_code == 200, status.text
    assert status.json()["status"] == ("BLOCKED" if fail_provider else "SYNCED")
    assert [step["status"] for step in status.json()["steps"]] == (
        ["FAILED", "SYNCED", "BLOCKED"] if fail_provider else ["SYNCED"] * 3
    )
    with system["engine"].connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM app.major")) == (0 if fail_provider else 2)
        assert (
            conn.scalar(
                text("SELECT count(DISTINCT upload_input->>'sha256') FROM app.ingestion_job")
            )
            == 1
        )
        assert conn.scalar(text("SELECT count(*) FROM app.ingestion_job")) == 3

    if fail_provider:
        with system["engine"].begin() as conn:
            conn.execute(text("DELETE FROM app.faculty WHERE faculty_code='CNTT'"))
        retry = asyncio.run(
            system["request"](
                "POST",
                f"/pipeline/gold/jobs/{result['gold_job_id']}/database-sync/retry",
            )
        )
        assert retry.status_code == 202, retry.text
        assert gold_business_sync.run_once(system["engine"])
        assert system["ingestion"](check_all=False)
        _, _, retried = publish(system, major["job_id"])
        assert retried["status"] == "SYNCED"
        finished = asyncio.run(
            system["request"]("GET", f"/ingestion/imports/workbook-batches/{batch_id}")
        )
        assert finished.json()["status"] == "SYNCED"
        with system["engine"].connect() as conn:
            assert conn.scalar(text("SELECT count(*) FROM app.faculty")) == 1
            assert conn.scalar(text("SELECT count(*) FROM app.course")) == 1
            assert conn.scalar(text("SELECT count(*) FROM app.major")) == 2


def test_hr_workbook_waits_for_employee_and_position_on_empty_database(automatic):
    from uuid import uuid4

    from tests.test_workbook_plan import workbook

    system = automatic
    with system["engine"].begin() as conn:
        conn.execute(
            text("""
            UPDATE app.dataset SET domain='hr',
              upload_import_types='["hr_assignment","hr_employee","hr_position_catalog"]'::jsonb
            WHERE dataset_id=31
        """)
        )
        assert conn.scalar(text("SELECT count(*) FROM app.employee")) == 0
        assert conn.scalar(text("SELECT count(*) FROM app.position")) == 0
    sheets = [
        (
            "Phân công",
            (
                (
                    "Mã phân công",
                    "Mã NV",
                    "Mã phòng",
                    "Mã chức vụ",
                    "Ngày bắt đầu",
                    "Trạng thái phân công",
                ),
                ("PC1", "NV1", "PNS", "CV1", "2026-01-01", "ACTIVE"),
            ),
        ),
        (
            "Nhân viên",
            (
                ("Mã NV", "Họ Tên", "Là giảng viên", "Trạng thái nhân viên"),
                ("NV1", "Nguyễn An", "Không", "ACTIVE"),
            ),
        ),
        (
            "Chức vụ",
            (("Mã chức vụ", "Tên chức vụ", "Cấp chức vụ"), ("CV1", "Chuyên viên", "Nhân viên")),
        ),
    ]
    files = {"file": ("hr.xlsx", workbook(sheets).getvalue())}
    choices = [
        {"sheet": sheet, "dataset_id": 31, "import_type": kind}
        for (sheet, _), kind in zip(
            sheets, ("hr_assignment", "hr_employee", "hr_position_catalog"), strict=True
        )
    ]

    def request(**extra):
        return asyncio.run(
            system["request"](
                "POST",
                "/ingestion/imports/workbook-plan",
                data={"selections": json.dumps(choices), **extra},
                files=files,
            )
        )

    response = request()
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["can_confirm"], [step["issues"] for step in plan["steps"]]
    employee, position, assignment = plan["steps"]
    assert assignment["depends_on"] == [employee["step_id"], position["step_id"]]
    assert assignment["reference_counts"]["planned"] == 2
    response = request(batch_id=str(uuid4()), plan_digest=plan["plan_digest"])
    assert response.status_code == 200, response.text
    steps = {step["import_type"]: step for step in response.json()["steps"]}
    assert system["ingestion"](check_all=False)
    assert system["ingestion"](check_all=False)
    assert publish(system, steps["hr_employee"]["job_id"])[2]["status"] == "SYNCED"
    assert not system["ingestion"](check_all=False)
    assert publish(system, steps["hr_position_catalog"]["job_id"])[2]["status"] == "SYNCED"
    assert system["ingestion"](check_all=False)
    assert publish(system, steps["hr_assignment"]["job_id"])[2]["status"] == "SYNCED"
    with system["engine"].connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM app.assignment")) == 1


def test_teaching_plan_keeps_valid_classes_when_provider_step_is_blocked(automatic):
    from tests.test_workbook_plan import workbook

    system = automatic
    with system["engine"].begin() as conn:
        conn.execute(
            text("""
            UPDATE app.dataset SET domain='academic',
              upload_import_types='["academic_class","academic_class_lecturer"]'::jsonb
            WHERE dataset_id=31
        """)
        )
    contents = workbook(
        [
            (
                "Lớp",
                (
                    ("Mã lớp học phần", "Mã học phần", "Mã học kỳ", "Trạng thái lớp"),
                    ("L1", "HP1", "HK1", "Đang mở"),
                    ("L2", "HP1", "HK1", "giá trị sai"),
                ),
            ),
            (
                "Phân công",
                (
                    ("Mã lớp học phần", "Mã NV"),
                    ("L1", "GV1"),
                    ("L1", "GV1"),
                    ("L2", "GV2"),
                ),
            ),
        ]
    ).getvalue()
    choices = [
        {"sheet": "Phân công", "dataset_id": 31, "import_type": "academic_class_lecturer"},
        {"sheet": "Lớp", "dataset_id": 31, "import_type": "academic_class"},
    ]

    def prepare(selections):
        response = asyncio.run(
            system["request"](
                "POST",
                "/ingestion/imports/workbook-plan",
                data={"selections": json.dumps(selections)},
                files={"file": ("teaching.xlsx", contents)},
            )
        )
        assert response.status_code == 200, response.text
        plan = response.json()
        assert not plan["can_confirm"]
        return plan["steps"]

    classes, assignments = prepare(choices)
    assert classes["reference_counts"]["missing"] > 0
    assert assignments["depends_on"] == assignments["blocked_by"] == [classes["step_id"]]
    assert assignments["reference_counts"] == {
        "existing": 0,
        "planned": 2,
        "missing": 4,
        "ambiguous": 0,
    }
    assert assignments["missing_reference_rows"] == 3
    categories = {group["catalog"]: group for group in assignments["reference_problems"]}
    assert [v["value"] for v in categories["class"]["values"]] == ["L2"]
    assert categories["lecturer"]["unique_values"] == 2
    assert categories["lecturer"]["values"][0]["affected_rows"] == 2
    assert categories["lecturer"]["values"][0]["locations"][1]["row_number"] == 3
    assert prepare(choices[:1])[0]["reference_counts"]["planned"] == 0


def test_program_cohort_and_student_workbook_syncs_in_dependency_order(automatic):
    from uuid import uuid4

    from tests.test_workbook_plan import workbook

    system = automatic
    with system["engine"].begin() as conn:
        conn.execute(
            text("""UPDATE app.dataset SET domain='academic', upload_import_types=
            '["academic_program","academic_cohort_class","academic_student","academic_curriculum_catalog"]'::jsonb
            WHERE dataset_id=31""")
        )
        conn.execute(
            text("INSERT INTO app.faculty(faculty_code,faculty_name) VALUES ('CNTT','Khoa CNTT')")
        )
        conn.execute(
            text("""INSERT INTO app.major(major_code,major_name,faculty_id)
            SELECT '7480201','CNTT',faculty_id FROM app.faculty WHERE faculty_code='CNTT'""")
        )
        conn.execute(
            text("""INSERT INTO app.admission_year(year_label,start_date,end_date,status)
            VALUES('2026-2027','2026-01-01','2027-12-31','OPEN')""")
        )
        adviser = conn.scalar(
            text("""INSERT INTO app.employee(employee_code,full_name,employee_status)
            VALUES ('QA-GV','Cố vấn thử nghiệm','ACTIVE') RETURNING employee_id""")
        )
        conn.execute(text("INSERT INTO app.lecturer(employee_id) VALUES (:id)"), {"id": adviser})

    sheets = [
        (
            "Sinh viên",
            "academic_student",
            (
                (
                    "Mã sinh viên",
                    "Họ và tên",
                    "Mã chương trình",
                    "Năm tuyển sinh",
                    "Mã lớp sinh hoạt",
                    "Trạng thái sinh viên",
                ),
                ("QA-SV1", "Sinh viên thử nghiệm", "QA-CT1", "2026-2027", "QA-LSH1", "Active"),
            ),
        ),
        (
            "Lớp sinh hoạt",
            "academic_cohort_class",
            (
                (
                    "Mã lớp sinh hoạt",
                    "Tên lớp",
                    "Mã chương trình",
                    "Khóa tuyển sinh",
                    "Mã cố vấn học tập",
                    "Trạng thái",
                ),
                ("QA-LSH1", "Lớp thử nghiệm", "QA-CT1", "2026-2027", "QA-GV", "Đang hoạt động"),
            ),
        ),
        (
            "Khung",
            "academic_curriculum_catalog",
            (
                ("Mã khung", "Tên khung", "Mã chương trình", "Phiên bản"),
                ("QA-KCT1", "Khung thử nghiệm", "QA-CT1", "V1"),
            ),
        ),
        (
            "Chương trình",
            "academic_program",
            (
                ("Mã chương trình", "Tên chương trình", "Mã ngành", "Trình độ", "Mã khoa"),
                ("QA-CT1", "Chương trình thử nghiệm", "7480201", "Đại học", "CNTT"),
            ),
        ),
    ]
    selections = [
        {"sheet": sheet, "dataset_id": 31, "import_type": kind} for sheet, kind, _ in sheets
    ]
    file = workbook([(sheet, rows) for sheet, _, rows in sheets]).getvalue()

    def request(**extra):
        return asyncio.run(
            system["request"](
                "POST",
                "/ingestion/imports/workbook-plan",
                data={"selections": json.dumps(selections), **extra},
                files={"file": ("academic.xlsx", file)},
            )
        )

    response = request()
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["can_confirm"], plan
    steps = {step["import_type"]: step for step in plan["steps"]}
    program = steps["academic_program"]["step_id"]
    cohort = steps["academic_cohort_class"]["step_id"]
    assert steps["academic_curriculum_catalog"]["depends_on"] == [program]
    assert steps["academic_cohort_class"]["depends_on"] == [program]
    assert set(steps["academic_student"]["depends_on"]) == {program, cohort}
    response = request(batch_id=str(uuid4()), plan_digest=plan["plan_digest"])
    assert response.status_code == 200, response.text
    for step in response.json()["steps"]:
        assert system["ingestion"](check_all=False)
        _, _, result = publish(system, step["job_id"])
        assert result["status"] == "SYNCED", result
    job = upload(
        system,
        "Mã lớp sinh hoạt,Tên lớp,Mã chương trình,Khóa tuyển sinh\nQA-LSH1,Lớp đổi tên,QA-CT1,2026-2027\n",
        options={"import_type": "academic_cohort_class", "write_mode": "UPDATE"},
        filename="cohort.csv",
    )
    assert publish(system, job)[2]["status"] == "SYNCED"
    with system["engine"].connect() as conn:
        assert conn.execute(
            text("""SELECT s.student_code,c.cohort_code,c.cohort_name,c.advisor_lecturer_id,p.program_code
            FROM app.student s JOIN app.cohort_class c USING(cohort_class_id)
            JOIN app.program p ON p.program_id=c.program_id""")
        ).one() == ("QA-SV1", "QA-LSH1", "Lớp đổi tên", adviser, "QA-CT1")
        assert conn.scalar(text("SELECT count(*) FROM app.class")) == 0
        assert conn.scalar(text("SELECT count(*) FROM app.curriculum")) == 1
        assert (
            conn.scalar(
                text(
                    "SELECT max(value) FROM gold.current_metrics WHERE entity='import_academic_cohort_class_v1' AND metric='record_count'"
                )
            )
            == 1
        )


def test_workbook_admission_transition_matches_full_registration_key(automatic):
    from tests.test_workbook_plan import workbook

    system = automatic
    with system["engine"].begin() as conn:
        conn.execute(text("UPDATE app.dataset SET domain='admissions' WHERE dataset_id=31"))
        conn.execute(
            text("""
            INSERT INTO app.major(major_code,major_name,department_id)
            SELECT 'CNTT','CNTT',department_id FROM app.department WHERE department_code='PDT'
        """)
        )
        conn.execute(
            text("""
            INSERT INTO app.program(program_code,program_name,major_id,degree_level)
            SELECT code,code,major_id,'BACHELOR' FROM app.major CROSS JOIN (VALUES ('CNTT'),('QTKD')) p(code)
        """)
        )
        conn.execute(
            text("""
            INSERT INTO app.admission_year(year_label,start_date,end_date,status)
            VALUES('2026','2026-01-01','2026-12-31','OPEN')
        """)
        )
        conn.execute(
            text("""
            INSERT INTO app.admission_method(method_code,method_name,max_score) VALUES('THPT','THPT',30)
        """)
        )
        assert conn.scalar(text("SELECT count(*) FROM app.admission")) == 0
    keys = ("Mã thí sinh", "Mã chương trình", "Năm tuyển sinh", "Mã phương thức")
    registration = (
        (*keys, "Họ Tên", "Nguyện vọng", "Trạng thái đăng ký"),
        ("TS01", "CNTT", "2026", "THPT", "Nguyễn An", 1, "APPLIED"),
    )
    selections = [
        {"sheet": "Kết quả", "dataset_id": 31, "import_type": "admissions_results"},
        {"sheet": "Đăng ký", "dataset_id": 31, "import_type": "admissions_registration"},
    ]

    def plan(program):
        results = (
            (*keys, "Phiên bản hiện tại", "Kết quả xét tuyển"),
            ("TS01", program, "2026", "THPT", 1, "ACCEPTED"),
        )
        content = workbook([("Kết quả", results), ("Đăng ký", registration)]).getvalue()
        response = asyncio.run(
            system["request"](
                "POST",
                "/ingestion/imports/workbook-plan",
                data={"selections": json.dumps(selections)},
                files={"file": ("admission.xlsx", content)},
            )
        )
        assert response.status_code == 200, response.text
        return response.json()

    matched = plan("CNTT")
    assert matched["can_confirm"], matched
    upstream, downstream = matched["steps"]
    assert downstream["depends_on"] == [upstream["step_id"]]
    assert downstream["write_mode"] == "UPDATE"
    missing = plan("QTKD")
    assert not missing["can_confirm"]
    step = next(step for step in missing["steps"] if step["import_type"] == "admissions_results")
    assert any(issue["catalog"] == "admission" for issue in step["issues"])
