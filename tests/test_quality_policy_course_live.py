"""Run against a dedicated, opted-in QA dataset with PostgreSQL and MinIO."""

from __future__ import annotations

import hashlib
import json
import os
from io import BytesIO
from pathlib import Path
from subprocess import run
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
from openpyxl import Workbook, load_workbook

QA_API = os.getenv("QUALITY_COURSE_QA_API")


def wait_for(read, ready):
    deadline = monotonic() + 45
    while monotonic() < deadline:
        value = read()
        if ready(value):
            return value
        sleep(0.5)
    pytest.fail("QA chưa trả trạng thái kết thúc trong 45 giây")


@pytest.mark.skipif(not QA_API, reason="Cần dataset Học phần thử nghiệm trên Docker QA riêng")
def test_course_quality_review_preserves_valid_snapshot_and_syncs_only_delta():
    dataset = int(os.environ["QUALITY_COURSE_QA_DATASET"])
    source = Path(os.environ["GOVERNANCE_QA_BRONZE_FILE"])
    original = source.read_bytes()
    workbook = load_workbook(BytesIO(original), read_only=True)
    try:
        headers, *original_rows = workbook.active.values
    finally:
        workbook.close()
    bad = [row for row in original_rows if isinstance(row[2], str)]
    assert len(bad) == 2
    valid = [row for row in original_rows if row not in bad]
    entity = "import_academic_course_v1"
    silver = "pipeline/silver/snapshots"
    profile_base = "pipeline/profiles"
    evidence = {}

    with httpx.Client(base_url=QA_API, timeout=35) as client:
        actors = {}
        for name in (
            "admin",
            "dataadmin",
            "academic_staff",
            "academic_manager",
            "hr_staff",
            "viewer",
        ):
            response = client.post(
                "auth/login",
                json={"username": name, "password": os.environ["GOVERNANCE_QA_PASSWORD"]},
            )
            response.raise_for_status()
            session = response.json()
            actors[name] = session

        def request(role, method, path, expected=200, **kwargs):
            response = client.request(
                method,
                path,
                headers={"Authorization": f"Bearer {actors[role]['access_token']}"},
                **kwargs,
            )
            assert response.status_code == expected, response.text
            return response.json()

        def upload(content, role="academic_staff", expected=202):
            return request(
                role,
                "POST",
                "ingestion/uploads",
                expected,
                data={
                    "dataset_id": dataset,
                    "import_options": json.dumps(
                        {
                            "import_type": "academic_course",
                            "write_mode": "UPSERT",
                            "processing_mode": "quality_review",
                        }
                    ),
                },
                files={"file": (source.name, content)},
            )

        def capture(content):
            job = upload(content)
            jid = job["ingestion_job_id"]
            assert job["quality_review"]
            assert not job["bronze_only"]
            observed = wait_for(
                lambda: request("dataadmin", "GET", f"ingestion/jobs/{jid}"),
                lambda value: value["status"] in {"SUCCESS", "FAILED", "REJECTED"},
            )
            assert observed["status"] == "SUCCESS"
            return f"pipeline/cleaning/ingestion-jobs/{jid}"

        def sheet(rows):
            output = BytesIO()
            book = Workbook()
            book.active.title = "Học phần"
            book.active.append(headers)
            for row in rows:
                book.active.append(row)
            book.save(output)
            book.close()
            return output.getvalue()

        def gold(snapshot):
            def check():
                jobs = request(
                    "dataadmin", "GET", "pipeline/gold/jobs", params={"dataset_id": dataset}
                )
                return next((row for row in jobs if row["silver_snapshot_id"] == snapshot), {})

            job = wait_for(
                check,
                lambda row: row.get("database_sync_status") in {"SYNCED", "BLOCKED", "FAILED"},
            )
            return request("dataadmin", "GET", "pipeline/gold/jobs/" + job["job_id"])

        first_path = capture(original)
        profile = request("dataadmin", "GET", first_path + "/quality-profile")
        evidence["preview"] = profile["quality_evidence"]
        pid = profile["profile_id"]
        profile = request(
            "dataadmin",
            "POST",
            profile_base,
            201,
            json={
                "profile_id": pid,
                "definition": profile["definition"],
            },
        )
        body = {"profile_id": pid, "allow_partial_publication": True}

        for role, code in (("viewer", 403), ("hr_staff", 404)):
            response = client.post(
                "ingestion/uploads",
                headers={
                    "Authorization": f"Bearer {actors[role]['access_token']}",
                },
                data={"dataset_id": dataset},
                files={"file": (source.name, original)},
            )
            assert response.status_code in {403, code, 422}, response.text
        request("academic_staff", "POST", first_path, 403, json=body)
        request("academic_manager", "POST", first_path, 403, json=body)
        request("dataadmin", "POST", first_path, 409, json=body)

        grant = request(
            "admin",
            "POST",
            profile_base + "/owners/grants",
            201,
            json={
                "domain": "academic",
                "user_id": actors["academic_manager"]["user"]["user_id"],
                "reason": "Quality Policy regression on isolated QA infrastructure.",
            },
        )
        try:
            request(
                "academic_manager",
                "POST",
                f"{profile_base}/{pid}/approve",
                201,
                json={
                    "expected_revision": profile["revision"],
                    "expected_fingerprint": profile["fingerprint"],
                    "grant_id": grant["grant_id"],
                    "evidence": "Approved test policy for course key and partial publication.",
                    "allow_partial_publication": True,
                },
            )
            denied = request(
                "dataadmin", "POST", first_path, json={**body, "allow_partial_publication": False}
            )
            assert denied["publication"] is None
            first = request("dataadmin", "POST", first_path, json=body)
            evidence["first"] = first
            assert first["status"] == "PUBLISHED_WITH_QUARANTINE"
            assert (
                first["records_read"],
                first["records_passed"],
                first["records_quarantined"],
            ) == (40, 38, 2)
            q = request(
                "dataadmin",
                "GET",
                "quarantine-records",
                params={"cleaning_run_id": first["run_id"]},
            )
            assert {record["locator"] for record in q} == {
                "sheet:Học phần:row:31",
                "sheet:Học phần:row:36",
            }
            for record in q:
                detail = request(
                    "dataadmin", "GET", f"quarantine-records/{record['record_id']}/source"
                )
                assert detail["source"]["sha256"] == hashlib.sha256(original).hexdigest()
            first_snapshot = first["publication"]["snapshot_id"]
            first_gold = gold(first_snapshot)
            assert first_gold["database_sync_status"] == "SYNCED"
            assert first_gold["database_sync_result"]["records_synced"] == 38
            evidence["first_gold"] = first_gold

            changed = list(valid[0])
            changed[1] += " · QA revision"
            invalid = list(valid[1])
            invalid[2] = "invalid QA credits"
            second_path = capture(sheet([changed, invalid]))
            second = request("dataadmin", "POST", second_path, json=body)
            evidence["incremental"] = second
            assert second["status"] == "PUBLISHED_WITH_QUARANTINE"
            new_snapshot = second["publication"]["snapshot_id"]
            second_gold = gold(new_snapshot)
            assert second_gold["database_sync_status"] == "SYNCED"
            assert second_gold["database_sync_result"]["input_rows"] == 1
            evidence["incremental_gold"] = second_gold

            params = {"profile_id": pid, "entity": entity, "limit": 100}
            new = request("dataadmin", "GET", f"{silver}/{new_snapshot}/data", params=params)
            old = request("dataadmin", "GET", f"{silver}/{first_snapshot}/data", params=params)
            previous = {record["course_code"]: record for record in old["items"]}
            current = {record["course_code"]: record for record in new["items"]}
            assert set(previous) == set(current)
            assert len(current) == 38
            assert current[changed[0]]["course_name"] == changed[1]
            assert current[invalid[0]] == previous[invalid[0]]
            assert current[valid[2][0]] == previous[valid[2][0]]
            evidence["retained"] = {
                "before": old["total"],
                "after": new["total"],
                "keys": sorted(current),
            }

            collision = request("dataadmin", "POST", capture(sheet([valid[1], invalid])), json=body)
            assert collision["publication"] is None
            assert "QUALITY_COURSE_KEY_COLLISION" in {item["code"] for item in collision["issues"]}
            evidence["collision"] = collision

            retry = request("dataadmin", "POST", second_path, json=body)
            retry_gold = gold(retry["publication"]["snapshot_id"])
            assert retry_gold["database_sync_status"] == "SYNCED"
            assert retry_gold["database_sync_result"]["tables"]["course"]["inserted"] == 0
            assert retry_gold["database_sync_result"]["input_rows"] == 1
            evidence["retry_gold"] = retry_gold
            historical = request("dataadmin", "GET", f"cleaning-runs/{first['run_id']}/report")
            assert historical["quality_evidence"]["version"] == "quality-v1"
            assert historical["quality_evidence"]["binding"] == first["quality_evidence"]["binding"]
            if qa_compose := os.getenv("QUALITY_COURSE_QA_COMPOSE_COMMAND"):
                compose = json.loads(qa_compose)
                assert isinstance(compose, list)
                assert compose[:2] == ["docker", "compose"]
                db_container = os.environ["QUALITY_COURSE_QA_DB_CONTAINER"]
                stamp = uuid4().hex[:10]

                def seed_dependency(course_code, suffix):
                    assert course_code.startswith("GOV-")
                    assert course_code.replace("-", "").isalnum()
                    term = "QUALITY-" + stamp + suffix
                    sql = f"""
                        INSERT INTO app.semester(semester_code, academic_year, start_date, end_date)
                        VALUES ('{term}', '2026-2027', '2026-10-01', '2027-01-01');
                        INSERT INTO app.class(class_code, course_id, semester_id, class_status)
                        SELECT '{term}', c.course_id, s.semester_id, 'OPEN'
                        FROM app.course c CROSS JOIN app.semester s
                        WHERE c.course_code='{course_code}' AND s.semester_code='{term}';
                    """
                    output = run(
                        [
                            "docker",
                            "exec",
                            "-i",
                            db_container,
                            "sh",
                            "-c",
                            'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1',
                        ],
                        input=sql,
                        text=True,
                        check=True,
                        capture_output=True,
                    )
                    assert output.stdout.count("INSERT 0 1") == 2

                seed_dependency(invalid[0], "A")
                retained_with_dependency = request("dataadmin", "POST", second_path, json=body)
                assert retained_with_dependency["status"] == "PUBLISHED_WITH_QUARANTINE"
                active = retained_with_dependency["publication"]["snapshot_id"]
                assert gold(active)["database_sync_status"] == "SYNCED"
                retained = request("dataadmin", "GET", f"{silver}/{active}/data", params=params)
                assert (
                    next(row for row in retained["items"] if row["course_code"] == invalid[0])
                    == previous[invalid[0]]
                )
                evidence["retained_with_dependency"] = retained_with_dependency

                status_column = headers.index("Trạng thái")
                dependent = list(valid[1])
                dependent[status_column] = "RETIRED"
                dependent_path = capture(sheet([dependent]))
                blocked = request("dataadmin", "POST", dependent_path, json=body)
                assert blocked["publication"] is None
                assert "QUALITY_COURSE_DEPENDENTS" in {item["code"] for item in blocked["issues"]}
                evidence["dependency_block"] = blocked

                concurrent = list(valid[3])
                concurrent[status_column] = "RETIRED"
                concurrent_path = capture(sheet([concurrent]))
                run([*compose, "stop", "gold-worker"], check=True, capture_output=True)
                try:
                    published = request("dataadmin", "POST", concurrent_path, json=body)
                    assert published["status"] == "PUBLISHED"
                    seed_dependency(concurrent[0], "B")
                finally:
                    run([*compose, "start", "gold-worker"], check=True, capture_output=True)
                result = gold(published["publication"]["snapshot_id"])
                assert result["status"] == "SUCCEEDED"
                assert result["database_sync_status"] == "BLOCKED"
                assert "QUALITY_COURSE_DEPENDENTS" in {
                    item["code"] for item in result["database_sync_report"]["issues"]
                }
                evidence["concurrent_reference"] = result
        finally:
            request(
                "admin",
                "POST",
                f"{profile_base}/owners/grants/{grant['grant_id']}/revoke",
                json={
                    "reason": "Conclude isolated Quality Policy regression.",
                },
            )
            if evidence_path := os.getenv("QUALITY_COURSE_QA_EVIDENCE"):
                Path(evidence_path).write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
