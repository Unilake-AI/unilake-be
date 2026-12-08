"""Run against the isolated Governance QA stack with real PostgreSQL and MinIO."""

from __future__ import annotations

import json
import os
from io import BytesIO
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from openpyxl import Workbook


@pytest.fixture
def qa():
    base = os.getenv("STAFF_WORKSPACE_QA_API")
    if not base:
        pytest.skip("Requires isolated Docker QA")
    with httpx.Client(base_url=base.rstrip("/") + "/", timeout=30) as client:
        headers = {}
        for user in ("academic_staff", "hr_staff", "viewer", "dataadmin"):
            login = client.post(
                "auth/login",
                json={
                    "username": user,
                    "password": os.environ["GOVERNANCE_QA_PASSWORD"],
                },
            )
            login.raise_for_status()
            headers[user] = {"Authorization": "Bearer " + login.json()["access_token"]}
        yield client, headers


def test_source_workbook_and_bronze_only_job(qa):
    client, headers = qa
    book = Workbook()
    sheet = book.active
    sheet.title = "Học phần"
    sheet.append(["Tên học phần", "Mã học phần", "Trạng thái", "Số tín chỉ"])
    code = f"QAPV-{uuid4().hex[:10]}"
    sheet.append(["Học phần kiểm thử xem trước", code, "ACTIVE", 3])
    sheet.append([None])
    sheet.append(["Học phần kiểm thử thứ hai", code + "B", "DRAFT", 2])
    second = book.create_sheet("Học phần 2")
    second.append(["Mã học phần", "Tên học phần", "Số tín chỉ", "Trạng thái"])
    second.append([code + "C", "Học phần ở trang tính thứ hai", 2, "ACTIVE"])
    book.create_sheet("Hướng dẫn").append(["Thông tin chỉ dành cho người dùng tệp"])
    output = BytesIO()
    book.save(output)
    academic = headers["academic_staff"]
    uploaded = client.post(
        "ingestion/uploads",
        headers=academic,
        data={
            "dataset_id": os.getenv("STAFF_PREVIEW_QA_UPLOAD_DATASET", "12"),
            "import_options": json.dumps(
                {"import_type": "academic_course", "processing_mode": "bronze_only"}
            ),
            "parser_options": json.dumps(
                {"sheet_names": ["Học phần", "Học phần 2"]}, ensure_ascii=False
            ),
        },
        files={"file": ("preview.xlsx", output.getvalue())},
    )
    assert uploaded.status_code == 202, uploaded.text
    job = uploaded.json()["ingestion_job_id"]
    end = monotonic() + 40
    while monotonic() < end:
        state = client.get(f"ingestion/jobs/{job}", headers=academic).json()["status"]
        if state == "SUCCESS":
            break
        assert state not in {"FAILED", "REJECTED"}, state
        sleep(0.5)
    else:
        pytest.fail("The Bronze fixture did not finish")

    base = f"staff/files/academic/{job}"
    preview = client.get(f"{base}/preview", headers=academic, params={"page": 2, "page_size": 1})
    preview.raise_for_status()
    assert preview.headers["Cache-Control"] == "private, no-store"
    payload = preview.json()
    assert [sheet["kind"] for sheet in payload["sheets"]] == ["DATA", "DATA", "SKIPPED"]
    assert payload["columns"][0]["name"] == "Tên học phần"
    assert payload["rows"][0]["row_number"] == 4
    assert payload["rows"][0]["values"][1] == code + "B"
    assert payload["pagination"]["total_rows"] == 2
    second = client.get(
        f"{base}/preview", headers=academic, params={"sheet": "Học phần 2", "search": code + "C"}
    )
    second.raise_for_status()
    assert second.json()["rows"][0]["values"][0] == code + "C"
    assert (
        client.get(f"{base}/preview", headers=academic, params={"sheet": "missing"}).status_code
        == 404
    )
    assert (
        client.get(f"{base}/preview", headers=academic, params={"page_size": 101}).status_code
        == 422
    )
    assert client.get(f"{base}/download", headers=academic).content == output.getvalue()
    normalized = client.get(f"{base}/normalized", headers=academic)
    normalized.raise_for_status()
    assert normalized.json()["state"] == "NOT_PROCESSED"

    for route in ("preview", "normalized"):
        for role in ("hr_staff", "viewer", "dataadmin"):
            response = client.get(f"{base}/{route}", headers=headers[role])
            assert response.status_code == 404, response.text
        assert client.get(f"{base}/{route}").status_code == 401
        assert (
            client.get(
                f"staff/files/academic/9223372036854775807/{route}", headers=academic
            ).status_code
            == 404
        )


def test_historical_normalized_snapshot_matches_original_workbook(qa):
    job = os.getenv("STAFF_PREVIEW_QA_NORMALIZED_JOB")
    if not job:
        pytest.skip("Requires the published Course Quality QA fixture")
    client, headers = qa
    academic = headers["academic_staff"]
    base = f"staff/files/academic/{job}"
    source = client.get(f"{base}/preview", headers=academic, params={"page_size": 100})
    normalized = client.get(f"{base}/normalized", headers=academic, params={"page_size": 100})
    source.raise_for_status()
    normalized.raise_for_status()
    raw, clean = source.json(), normalized.json()
    assert clean["state"] == "AVAILABLE"
    assert clean["records_available"]
    assert clean["report_available"]
    assert clean["valid_rows"] == 38
    assert clean["rows_to_fix"] == 2
    assert clean["pagination"]["total_rows"] == raw["pagination"]["total_rows"] == 40
    assert sum(row["status"] in {"VALID", "NORMALIZED"} for row in clean["rows"]) == 38
    assert {
        x["source"]["row_number"] for x in clean["rows"] if x["status"] == "NEEDS_CORRECTION"
    } == {31, 36}
    source_rows = {row["row_number"]: row["values"] for row in raw["rows"]}
    valid = next(row for row in clean["rows"] if row["status"] == "NORMALIZED")
    index = next(i for i, col in enumerate(raw["columns"]) if col["name"] == "Trạng thái")
    assert valid["source"]["sheet"] == raw["sheet"]
    assert source_rows[valid["source"]["row_number"]][index] == "Đang hoạt động"
    change = next(issue for issue in valid["issues"] if issue["field"] == "status")
    assert (change["before"], change["after"]) == ("Đang hoạt động", "ACTIVE")
    assert valid["values"]["status"] == "ACTIVE"
    filtered = client.get(
        f"{base}/normalized",
        headers=academic,
        params={"status": "NEEDS_CORRECTION", "limit": 1, "offset": 1},
    )
    filtered.raise_for_status()
    assert filtered.json()["pagination"]["total_rows"] == 2
    assert filtered.json()["rows"][0]["source"]["row_number"] == 36
