"""Staff Workspace integration against the isolated Governance QA stack."""

from __future__ import annotations

import csv
import json
import os
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from openpyxl import Workbook


def test_staff_business_files_and_access_live():
    url = os.getenv("STAFF_WORKSPACE_QA_API")
    if not url:
        pytest.skip("Requires PostgreSQL and MinIO QA with the Governance seed")
    password = os.environ["GOVERNANCE_QA_PASSWORD"]
    with httpx.Client(base_url=url, timeout=25) as client:
        headers = {}
        for role in ("hr_staff", "academic_staff", "admissions_staff", "dataadmin", "viewer"):
            reply = client.post("auth/login", json={"username": role, "password": password})
            reply.raise_for_status()
            headers[role] = {"Authorization": "Bearer " + reply.json()["access_token"]}
        evidence = {}

        def call(role, path, expected=200, method="GET", **kwargs):
            r = client.request(method, path, headers=headers[role], **kwargs)
            assert r.status_code == expected, (role, path, r.status_code, r.text[:420])
            return r

        for role, domain in [
            ("hr_staff", "hr"),
            ("academic_staff", "academic"),
            ("admissions_staff", "admissions"),
        ]:
            overview = call(role, "staff/business/" + domain).json()
            evidence[domain] = overview
            call(role, "staff/files/" + domain, params={"limit": 1})
            for other in ("hr", "academic", "admissions"):
                if other != domain:
                    call(role, "staff/business/" + other, 404)
                    call(role, "staff/files/" + other, 404)
        for entity in (
            "faculties",
            "majors",
            "programs",
            "courses",
            "semesters",
            "students",
            "cohorts",
            "classes",
            "teaching",
            "curricula",
            "curriculum-courses",
            "enrollments",
            "grades",
        ):
            call("academic_staff", f"staff/business/academic/{entity}", params={"limit": 1})
        for entity in ("positions", "assignments", "employee-qualifications", "qualifications"):
            call("hr_staff", f"staff/business/hr/{entity}", params={"limit": 1})
        for entity in ("years", "methods"):
            call("admissions_staff", f"staff/business/admissions/{entity}", params={"limit": 1})
        for workflow in ("results", "enrollment"):
            call(
                "admissions_staff",
                "admissions/registrations",
                params={
                    "dataset_id": 1,
                    "limit": 1,
                    "workflow": workflow,
                },
            )
        export_filters = {"dataset_id": 1, "workflow": "results", "status": "APPLIED", "limit": 1}
        registrations = call(
            "admissions_staff", "admissions/registrations", params=export_filters
        ).json()
        exported = call(
            "admissions_staff", "admissions/registrations/export", params=export_filters
        )
        rows = list(csv.DictReader(StringIO(exported.content.decode("utf-8-sig"))))
        assert int(exported.headers["X-Total-Count"]) == registrations["total"]
        assert [row["applicant_code"] for row in rows] == [
            str(record["applicant_code"]) for record in registrations["items"]
        ]
        assert all(row["admission_status"] == "APPLIED" for row in rows)
        call("hr_staff", "admissions/registrations/export", 403, params=export_filters)
        visible = call(
            "academic_staff",
            "staff/business/academic/programs",
            params={"limit": 1, "search": "QA-CT001"},
        ).json()
        assert visible["total"] == 1, visible
        program = visible["items"][0]
        assert "program_name" in program
        assert "email" not in program
        code = program["program_code"]
        call("academic_staff", f"staff/business/academic/programs/{code}")
        call("academic_staff", f"staff/business/academic/programs/{code}/relations/curricula")
        call("academic_staff", f"staff/business/academic/programs/{code}", 405, method="DELETE")
        call("hr_staff", f"staff/business/academic/programs/{code}", 404)
        admissions = call(
            "admissions_staff", "staff/business/admissions/applicants", params={"dataset_id": 1}
        ).json()
        evidence["academic_program"] = program
        evidence["admissions_count"] = admissions["total"]
        evidence["hr_search"] = call(
            "hr_staff", "staff/business/hr/employees", params={"limit": 1, "search": "QA"}
        ).json()
        evidence["hr_count"] = evidence["hr_search"]["total"]
        employee = evidence["hr_search"]["items"][0]
        employee_path = "staff/business/hr/employees/" + str(employee["employee_id"])
        detail = call("hr_staff", employee_path).json()
        assert "assignments" in detail["relations"]
        assert call("hr_staff", employee_path + "/relations/assignments").json()["total"] > 0
        assert not {"email", "phone", "date_of_birth"} & detail["item"].keys()
        call("academic_staff", employee_path, 404)
        admissions_overview = call(
            "admissions_staff", "staff/business/admissions", params={"dataset_id": 1}
        ).json()
        assert admissions_overview["applicants"] == admissions["total"]
        assert all("national_id" not in applicant for applicant in admissions["items"])
        evidence["admissions_overview"] = admissions_overview
        call("hr_staff", "staff/business/admissions/applicants", 404, params={"dataset_id": 1})
        book = Workbook()
        book.active.title = "Học phần"
        book.active.append(["Mã học phần", "Tên học phần", "Số tín chỉ", "Trạng thái"])
        tag = "STAFF-" + uuid4().hex[:9]
        book.active.append([tag, "Học phần Staff QA", 3, "ACTIVE"])
        buffer = BytesIO()
        book.save(buffer)
        content = buffer.getvalue()
        job = call(
            "academic_staff",
            "ingestion/uploads",
            202,
            method="POST",
            data={
                "dataset_id": 12,
                "import_options": json.dumps(
                    {"import_type": "academic_course", "processing_mode": "bronze_only"}
                ),
            },
            files={"file": ("staff-workspace-fixture.xlsx", content)},
        ).json()
        jid = job["ingestion_job_id"]
        until = monotonic() + 40
        while monotonic() < until:
            current = call("academic_staff", f"ingestion/jobs/{jid}").json()
            if current["status"] == "SUCCESS":
                break
            sleep(0.5)
        assert current["status"] == "SUCCESS", current
        detail = call("academic_staff", f"staff/files/academic/{jid}").json()
        rows = call(
            "academic_staff",
            "staff/files/academic",
            params={"search": "staff-workspace-fixture.xlsx", "limit": 1, "descending": True},
        ).json()
        assert rows["items"][0]["job_id"] == jid, rows
        file = detail["file"]
        assert file == rows["items"][0]
        assert file["uploader"] == "academic_staff"
        assert file["uploaded_at"]
        assert file["rows"] == 1
        assert file["sheet_count"] == 1
        assert file["sheets"] == ["Học phần"]
        assert file["processing_status"] == "RECEIVED"
        assert file["valid_rows"] is None
        assert file["rows_to_fix"] is None
        assert file["can_download"] is True
        received = call(
            "academic_staff",
            "staff/files/academic",
            params={
                "search": file["filename"],
                "processing_status": "RECEIVED",
                "limit": 1,
                "descending": True,
            },
        ).json()
        assert received["items"][0]["job_id"] == jid
        call("hr_staff", f"staff/files/academic/{jid}", 404)
        call("admissions_staff", f"staff/files/academic/{jid}", 404)
        flagged = call(
            "academic_staff",
            "staff/files/academic",
            params={
                "quality_only": True,
                "search": "staff-workspace-fixture.xlsx",
            },
        ).json()
        assert jid not in {row["job_id"] for row in flagged["items"]}
        out = call("academic_staff", f"staff/files/academic/{jid}/download")
        assert out.content == content
        call("hr_staff", f"staff/files/academic/{jid}/download", 404)
        call("viewer", f"staff/files/academic/{jid}/download", 404)
        call("academic_staff", f"staff/files/academic/{jid}", 405, method="DELETE")
        assert call("academic_staff", f"staff/files/academic/{jid}/download").content == content
        evidence["file"] = detail
        evidence["sha256"] = sha256(content).hexdigest()
        batches = call("academic_staff", "staff/batches/academic", params={"limit": 1}).json()
        assert len(batches["items"]) <= 1
        call("hr_staff", "staff/batches/academic", 404)
        issue_key = os.getenv("STAFF_WORKSPACE_QA_ISSUE")
        if issue_key:
            issue = call("academic_staff", "data-quality-issues/" + issue_key).json()
            record = issue["quarantine_records"][0]["record_id"]
            source_url = f"data-quality-issues/{issue_key}/records/{record}/source"
            source = call("academic_staff", source_url).json()
            assert source["locator"] == issue["quarantine_records"][0]["locator"]
            assert source["values"], source
            call("hr_staff", source_url, 404)
            call("academic_staff", f"data-quality-issues/{issue_key}/records/{uuid4()}/source", 404)
            evidence["quality_source"] = {
                "locator": source["locator"],
                "fields": sorted(source["values"]),
            }
        evidence["batches"] = {"total": batches["total"]}
        evidence["controls"] = {
            "cross_domain": "PASS",
            "read_only": "PASS",
            "downloaded_exact_original": "PASS",
            "program_code": "PASS",
        }
        if dest := os.getenv("STAFF_WORKSPACE_QA_EVIDENCE"):
            Path(dest).write_text(json.dumps(evidence, ensure_ascii=False, indent=2))


@pytest.mark.parametrize(
    ("username", "domain", "metric"),
    [
        ("hr_staff", "hr", "employees"),
        ("academic_staff", "academic", "classes"),
        ("admissions_staff", "admissions", "applications"),
    ],
)
def test_staff_dashboard_matches_business_lists_live(username, domain, metric):
    url = os.getenv("STAFF_WORKSPACE_QA_API")
    if not url:
        pytest.skip("Requires PostgreSQL and MinIO QA with the Governance seed")
    with httpx.Client(base_url=url.rstrip("/") + "/", timeout=25) as client:
        login = client.post(
            "auth/login",
            json={"username": username, "password": os.environ["GOVERNANCE_QA_PASSWORD"]},
        )
        login.raise_for_status()
        client.headers["Authorization"] = "Bearer " + login.json()["access_token"]

        dashboard = client.get("staff/dashboard")
        dashboard.raise_for_status()
        data = dashboard.json()
        assert data["domain"] == domain
        assert any(tile["key"] == metric and tile["value"] > 0 for tile in data["metrics"])
        assert {tile["key"] for tile in data["metrics"]}.isdisjoint({"jobs", "uploads"})

        for other in {"hr", "academic", "admissions"} - {domain}:
            assert client.get("staff/dashboard", params={"domain": other}).status_code == 404

        dimension = data["filters"][0]
        key = dimension["key"]
        filtered = client.get("staff/dashboard", params={key: dimension["options"][0]["value"]})
        filtered.raise_for_status()
        for result in (data, filtered.json()):
            indicators = [
                *result["metrics"],
                *(point for chart in result["charts"] for point in chart["points"][:1]),
            ]
            for item in indicators:
                drilldown = item["drilldown"]
                page = client.get(
                    f"staff/business/{domain}/{drilldown['entity']}",
                    params={**drilldown["params"], "limit": 1},
                )
                page.raise_for_status()
                assert len(page.json()["items"]) <= 1
                assert page.json()["total"] == (item["value"] or 0), item

        absent = client.get("staff/dashboard", params={key: "no-such-qa-dimension"})
        absent.raise_for_status()
        assert any(
            tile["state"] == "AVAILABLE" and tile["value"] == 0 for tile in absent.json()["metrics"]
        )
