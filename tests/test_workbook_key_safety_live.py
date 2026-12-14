"""Opt-in workbook API regression using prepared destinations in Docker PostgreSQL and MinIO QA."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from subprocess import run
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from openpyxl import Workbook
from sqlalchemy import create_engine, text


def test_workbook_catalog_key_safety_live():
    api_url = os.getenv("WORKBOOK_QA_API")
    if not api_url:
        pytest.skip("Requires PostgreSQL, MinIO and opted-in workbook QA destinations")
    password = os.environ["GOVERNANCE_QA_PASSWORD"]
    client = httpx.Client(base_url=api_url, timeout=40)
    sessions = {}
    for user in ("admin", "dataadmin", "academic_staff", "academic_manager", "hr_staff"):
        r = client.post("auth/login", json={"username": user, "password": password})
        r.raise_for_status()
        sessions[user] = r.json()
    ev = {}

    def api(user, method, path, expected=200, **kwargs):
        r = client.request(
            method,
            path,
            headers={"Authorization": "Bearer " + sessions[user]["access_token"]},
            **kwargs,
        )
        assert r.status_code in ([expected] if isinstance(expected, int) else expected), (
            path,
            r.status_code,
            r.text,
        )
        return r.json()

    def sql(statement):
        p = run(
            [
                "docker",
                "exec",
                "-i",
                os.environ["QUALITY_COURSE_QA_DB_CONTAINER"],
                "sh",
                "-c",
                'psql -X -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1',
            ],
            input=statement,
            text=True,
            capture_output=True,
        )
        assert p.returncode == 0, p.stderr
        return p.stdout.strip()

    def wait(read, predicate):
        end = monotonic() + 75
        while monotonic() < end:
            data = read()
            if predicate(data):
                return data
            sleep(0.5)
        raise AssertionError(data)

    def wb(sheets):
        book = Workbook()
        book.remove(book.active)
        for sheet, rows in sheets.items():
            ws = book.create_sheet(sheet)
            for row in rows:
                ws.append(row)
        output = BytesIO()
        book.save(output)
        book.close()
        return output.getvalue()

    tag = "QA" + uuid4().hex[:9].upper()
    faculty_headers = ("Mã khoa", "Tên khoa", "Loại đơn vị", "Trạng thái")
    major_headers = ("Mã ngành", "Tên ngành", "Mã khoa", "Trạng thái")
    course_headers = ("Mã học phần", "Tên học phần", "Số tín chỉ", "Trạng thái")
    facds = int(os.environ["WORKBOOK_QA_FACULTY_DATASET"])
    majds = int(os.environ["WORKBOOK_QA_MAJOR_DATASET"])
    courseds = int(os.environ["WORKBOOK_QA_COURSE_DATASET"])
    ev["datasets"] = {"faculty": facds, "major": majds, "course": courseds}

    def submit(content, selections):
        files = {"file": ("workbook-qa.xlsx", content)}
        path = "ingestion/imports/workbook-plan"
        data = {"selections": json.dumps(selections)}
        denied = api("hr_staff", "POST", path, (403, 404, 422), data=data, files=files)
        plan = api("academic_staff", "POST", path, data=data, files=files)
        assert plan["can_confirm"], plan
        confirm = {**data, "batch_id": str(uuid4()), "plan_digest": plan["plan_digest"]}

        def confirm_batch(_):
            return api("academic_staff", "POST", path, data=confirm, files=files)

        with ThreadPoolExecutor(max_workers=2) as executor:
            batch, retry = executor.map(confirm_batch, range(2))
        assert [s["job_id"] for s in retry["steps"]] == [s["job_id"] for s in batch["steps"]]
        denied_read = api(
            "hr_staff", "GET", "ingestion/imports/workbook-batches/" + batch["batch_id"], (403, 404)
        )
        return batch, plan, denied, denied_read

    def status(batch):
        return api(
            "academic_staff", "GET", "ingestion/imports/workbook-batches/" + batch["batch_id"]
        )

    def done(batch):
        return wait(
            lambda: status(batch),
            lambda b: (
                b["status"] in ("SYNCED", "BLOCKED")
                and not any(s["status"] in ("QUEUED", "PROCESSING") for s in b["steps"])
            ),
        )

    def review(batch, profiles, grant):
        job = next(s["job_id"] for s in batch["steps"] if s["import_type"] == "academic_faculty")
        wait(
            lambda: api("dataadmin", "GET", f"ingestion/jobs/{job}"),
            lambda j: j["status"] == "SUCCESS",
        )
        path = f"pipeline/cleaning/ingestion-jobs/{job}"
        preview = api("dataadmin", "GET", path + "/quality-profile")
        pid = preview["profile_id"]
        profile = api(
            "dataadmin",
            "POST",
            profiles,
            201,
            json={"profile_id": pid, "definition": preview["definition"]},
        )
        api(
            "academic_manager",
            "POST",
            f"{profiles}/{pid}/approve",
            201,
            json={
                "grant_id": grant["grant_id"],
                "expected_revision": profile["revision"],
                "expected_fingerprint": profile["fingerprint"],
                "evidence": "Workbook key proof integration in isolated QA.",
                "allow_partial_publication": True,
            },
        )
        run = api(
            "dataadmin", "POST", path, json={"profile_id": pid, "allow_partial_publication": True}
        )
        assert run["status"] == "PUBLISHED_WITH_QUARANTINE", run
        return run

    def pick(sheet, kind, ds, **options):
        return {"sheet": sheet, "import_type": kind, "dataset_id": ds, **options}

    try:
        common = [
            pick("Khoa", "academic_faculty", facds),
            pick("Ngành A", "academic_major", majds),
            pick("Ngành B", "academic_major", majds),
        ]
        initial = wb(
            {
                "Khoa": [
                    faculty_headers,
                    (tag + "OLD", "Existing faculty", "Faculty", "ACTIVE"),
                    (tag + "OLD2", "Second faculty", "Faculty", "ACTIVE"),
                ],
                "Ngành A": [major_headers, (tag + "A", "Major A", tag + "OLD", "ACTIVE")],
                "Ngành B": [major_headers, (tag + "B", "Major B", tag + "OLD", "ACTIVE")],
            }
        )
        batch, plan, denied, denied_read = submit(initial, common)
        ev["initial"] = {"batch": batch, "plan": plan, "rbac": [denied, denied_read]}
        ev["initial"]["final"] = done(batch)
        assert ev["initial"]["final"]["status"] == "SYNCED", ev["initial"]["final"]
        golds = api("dataadmin", "GET", "pipeline/gold/jobs", params={"dataset_id": majds})
        detail = api("dataadmin", "GET", "pipeline/gold/jobs/" + golds[0]["job_id"])
        ev["initial"]["gold"] = detail
        assert detail["database_sync_result"]["workbook_key_decisions"][0]["state"] == "SYNCED", (
            detail
        )

        ext = [
            {**common[0], "quality_review": True},
            *common[1:],
            pick("Học phần", "academic_course", courseds),
            pick("Ngành C", "academic_major", majds, write_mode="UPDATE"),
        ]
        content = wb(
            {
                "Khoa": [
                    faculty_headers,
                    (tag + "LIVE", "Can be published", "Faculty", "ACTIVE"),
                    (tag + "OLD", "X" * 205, "Faculty", "ACTIVE"),
                    (tag + "ABS", "X" * 205, "Faculty", "ACTIVE"),
                    (tag + "OLD2", "X" * 205, "Faculty", "ACTIVE"),
                ],
                "Ngành A": [
                    major_headers,
                    (tag + "KEEP", "Retain with existing key", tag + "OLD", "ACTIVE"),
                ],
                "Ngành B": [major_headers, (tag + "MISS", "Must block", tag + "ABS", "ACTIVE")],
                "Học phần": [course_headers, (tag + "INDEP", "Independent course", 3, "ACTIVE")],
                "Ngành C": [
                    major_headers,
                    (tag + "B", "Must keep its old faculty", tag + "OLD2", "ACTIVE"),
                ],
            }
        )
        profiles = "pipeline/profiles"
        grant = api(
            "admin",
            "POST",
            profiles + "/owners/grants",
            201,
            json={
                "domain": "academic",
                "user_id": sessions["academic_manager"]["user"]["user_id"],
                "reason": "Workbook key proof integration in isolated QA.",
            },
        )
        try:
            # Use different write modes to keep the two Major sheets in independent atomic steps.
            ext[1]["write_mode"] = "UPSERT"
            ext[2]["write_mode"] = "INSERT"
            batch, plan, _, _ = submit(content, ext)
            ev["partial"] = {"batch": batch, "plan": plan}
            sql(f"UPDATE app.faculty SET status='DRAFT' WHERE faculty_code='{tag}OLD2'")
            ev["partial"]["cleaning"] = review(batch, profiles, grant)
            ev["partial"]["final"] = done(batch)
            assert (
                sql(
                    f"SELECT major_code FROM app.major WHERE major_code IN ('{tag}KEEP','{tag}MISS')"
                )
                == tag + "KEEP"
            ), ev["partial"]["final"]
            assert (
                sql(f"SELECT course_code FROM app.course WHERE course_code='{tag}INDEP'")
                == tag + "INDEP"
            )
            assert sql(f"SELECT faculty_code FROM app.faculty WHERE faculty_code='{tag}ABS'") == ""
            ev["partial"]["gold"] = [
                api("dataadmin", "GET", "pipeline/gold/jobs/" + g["job_id"])
                for g in api(
                    "dataadmin", "GET", "pipeline/gold/jobs", params={"dataset_id": majds}
                )[:3]
            ]
            states = [
                p["state"]
                for g in ev["partial"]["gold"]
                for p in (g.get("database_sync_result") or {}).get("workbook_key_decisions", [])
            ]
            assert "EXISTING_AFTER_QUARANTINE" in states, states
            rules = {
                item["code"]
                for g in ev["partial"]["gold"]
                for item in (g.get("database_sync_report") or {}).get("issues", [])
            }
            assert {"WORKBOOK_DEPENDENCY_QUARANTINED", "WORKBOOK_DEPENDENCY_INELIGIBLE"} <= rules, (
                rules
            )
            assert sql(f"SELECT major_name FROM app.major WHERE major_code='{tag}B'") == "Major B"
            ev["partial"]["postsync_sql"] = {
                "missing_key": False,
                "old_faculty_retained": True,
                "independent": True,
            }
        finally:
            api(
                "admin",
                "POST",
                profiles + "/owners/grants/" + grant["grant_id"] + "/revoke",
                json={"reason": "QA complete"},
            )
        # The advisory lock holds the worker after preparation but before it can write.
        race_file = wb(
            {
                "Ngành": [
                    major_headers,
                    (tag + "RACE", "Must wait for recheck", tag + "LIVE", "ACTIVE"),
                ]
            }
        )
        race_select = [pick("Ngành", "academic_major", majds)]
        engine = create_engine(os.environ["PROGRAM_TEST_DATABASE_URL"])
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended('gold.business.sync',0))")
                )
                batch, plan, _, _ = submit(race_file, race_select)
                job_id = batch["steps"][0]["job_id"]

                def preparation():
                    return sql(f"""
          SELECT q.gold_job_id FROM app.auto_pipeline_job a
          JOIN app.gold_job g ON g.silver_snapshot_id=a.result->'publication'->>'snapshot_id'
          JOIN app.gold_sync_job q ON q.gold_job_id=g.job_id
          WHERE a.ingestion_job_id={job_id} AND q.status='RUNNING' AND q.preparation->'preview'->>'status'='READY'
        """)

                gold_id = wait(preparation, bool)
                conn.execute(
                    text("UPDATE app.faculty SET status='DRAFT' WHERE faculty_code=:code"),
                    {"code": tag + "LIVE"},
                )
            failed = done(batch)
            assert failed["status"] == "BLOCKED", failed
            assert sql(f"SELECT major_code FROM app.major WHERE major_code='{tag}RACE'") == ""
            detail = api("dataadmin", "GET", "pipeline/gold/jobs/" + gold_id)
            assert any(
                item["code"] == "WORKBOOK_DEPENDENCY_INELIGIBLE"
                for item in detail["database_sync_report"]["issues"]
            )
            sql(f"UPDATE app.faculty SET status='ACTIVE' WHERE faculty_code='{tag}LIVE'")
            api("dataadmin", "POST", "pipeline/gold/jobs/" + gold_id + "/database-sync/retry", 202)
            assert done(batch)["status"] == "SYNCED"
            assert sql(f"SELECT count(*) FROM app.major WHERE major_code='{tag}RACE'") == "1"
            ev["race"] = {
                "plan": plan,
                "blocked": detail,
                "retry": api("dataadmin", "GET", "pipeline/gold/jobs/" + gold_id),
            }
        finally:
            engine.dispose()

    finally:
        if path := os.getenv("WORKBOOK_QA_EVIDENCE"):
            Path(path).write_text(json.dumps(ev, ensure_ascii=False, indent=2))
