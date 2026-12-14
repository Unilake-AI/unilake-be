"""Verify managed catalog publication against isolated PostgreSQL and MinIO QA."""

from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from subprocess import run
from uuid import uuid4

import httpx
import pytest
from openpyxl import Workbook

from app.shared.publication_capabilities import CAPABILITIES
from tests.test_quality_policy_course_live import wait_for

QA_API = os.getenv("QUALITY_COURSE_QA_API")
DATASETS = json.loads(os.getenv("QUALITY_CATALOG_QA_DATASETS", "{}"))


@pytest.mark.parametrize("workflow", ["hr_position_catalog", "academic_faculty"])
def test_catalog_quality_review_live(workflow):
    if not QA_API or workflow not in DATASETS:
        pytest.skip("Requires an opted-in catalog dataset in isolated Docker QA")
    capability = CAPABILITIES[workflow]
    dataset = int(DATASETS[workflow])
    faculty = capability.target == "faculty"
    key = capability.key[0]
    name_field = "faculty_name" if faculty else "position_name"
    stem = "QA" + uuid4().hex[:10].upper()
    codes = [stem + str(index) for index in range(4)]
    existing_names = [f"Governed catalog {code}" for code in codes]
    staff, manager = f"{capability.domain}_staff", f"{capability.domain}_manager"
    outsider = "hr_staff" if faculty else "academic_staff"
    headers = (
        ["Mã khoa", "Tên khoa", "Loại đơn vị", "Trạng thái"]
        if faculty
        else ["Mã chức vụ", "Tên chức vụ", "Cấp chức vụ"]
    )
    profiles = "pipeline/profiles"
    evidence = {"contract": workflow, "dataset_id": dataset}

    def row(index, name=None, status="ACTIVE"):
        name = existing_names[index] if name is None else name
        return (codes[index], name, "Faculty", status) if faculty else (codes[index], name, "Staff")

    def workbook(rows):
        book = Workbook()
        book.active.title = "Catalog QA"
        book.active.append(headers)
        for record in rows:
            book.active.append(record)
        stream = BytesIO()
        book.save(stream)
        book.close()
        return stream.getvalue()

    def sql(statement):
        container = os.environ["QUALITY_COURSE_QA_DB_CONTAINER"]
        result = run(
            [
                "docker",
                "exec",
                "-i",
                container,
                "sh",
                "-c",
                'psql -X -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1',
            ],
            input=statement,
            capture_output=True,
            check=True,
            text=True,
        )
        return result.stdout.strip().splitlines()

    with httpx.Client(base_url=QA_API, timeout=45) as client:
        actors = {}
        for actor in ("admin", "dataadmin", staff, manager, outsider):
            response = client.post(
                "auth/login",
                json={
                    "username": actor,
                    "password": os.environ["GOVERNANCE_QA_PASSWORD"],
                },
            )
            response.raise_for_status()
            actors[actor] = response.json()

        def api(role, method, path, expected=200, **kwargs):
            response = client.request(
                method,
                path,
                headers={"Authorization": f"Bearer {actors[role]['access_token']}"},
                **kwargs,
            )
            assert response.status_code == expected, response.text
            return response.json()

        def capture(rows, mode="UPSERT"):
            content = workbook(rows)
            job = api(
                staff,
                "POST",
                "ingestion/uploads",
                202,
                data={
                    "dataset_id": dataset,
                    "import_options": json.dumps(
                        {
                            "import_type": workflow,
                            "write_mode": mode,
                            "processing_mode": "quality_review",
                        }
                    ),
                },
                files={"file": ("catalog-qa.xlsx", content)},
            )
            jid = job["ingestion_job_id"]
            assert job["quality_review"]
            assert not job["bronze_only"]
            job = wait_for(
                lambda: api("dataadmin", "GET", f"ingestion/jobs/{jid}"),
                lambda item: item["status"] in ("SUCCESS", "FAILED", "REJECTED"),
            )
            assert job["status"] == "SUCCESS", job
            return (
                f"pipeline/cleaning/ingestion-jobs/{jid}",
                jid,
                hashlib.sha256(content).hexdigest(),
            )

        def sync(publication):
            snapshot = publication["snapshot_id"]

            def check_job():
                jobs = api("dataadmin", "GET", "pipeline/gold/jobs", params={"dataset_id": dataset})
                return next((job for job in jobs if job["silver_snapshot_id"] == snapshot), {})

            item = wait_for(
                check_job,
                lambda item: (
                    item.get("database_sync_status")
                    in {
                        "SYNCED",
                        "FAILED",
                        "BLOCKED",
                    }
                ),
            )
            job = api("dataadmin", "GET", "pipeline/gold/jobs/" + item["job_id"])
            assert job["status"] == "SUCCEEDED", job
            assert job["database_sync_status"] == "SYNCED", job
            return job

        enabled = f"ingestion/imports/quality-review/{dataset}"
        assert api(staff, "GET", enabled, params={"workflow": workflow})["eligible"]
        assert not api(outsider, "GET", enabled, params={"workflow": workflow})["eligible"]
        first_path, first_id, sha = capture([row(0), row(1), row(2), row(3, "")])
        definition = api("dataadmin", "GET", first_path + "/quality-profile")
        pid = definition["profile_id"]
        assert definition["quality_evidence"]["counts"]["quarantined_rows"] == 1
        revision = api(
            "dataadmin",
            "POST",
            profiles,
            201,
            json={
                "profile_id": pid,
                "definition": definition["definition"],
            },
        )
        body = {"profile_id": pid, "allow_partial_publication": True}
        api(staff, "POST", first_path, 403, json=body)
        api("dataadmin", "POST", first_path, 409, json=body)
        grant = api(
            "admin",
            "POST",
            profiles + "/owners/grants",
            201,
            json={
                "domain": capability.domain,
                "user_id": actors[manager]["user"]["user_id"],
                "reason": "Temporary catalog quality integration test in isolated QA.",
            },
        )

        def approve(profile):
            return api(
                manager,
                "POST",
                f"{profiles}/{profile['profile_id']}/approve",
                201,
                json={
                    "expected_revision": profile["revision"],
                    "expected_fingerprint": profile["fingerprint"],
                    "grant_id": grant["grant_id"],
                    "evidence": "Verified catalogue key isolation in the QA fixture.",
                    "allow_partial_publication": True,
                },
            )

        snapshots_path = "pipeline/silver/snapshots"
        profile_params = {"profile_id": pid}
        scope = "production:" + definition["definition"]["scope"]

        def active_snapshot():
            silver = api("dataadmin", "GET", snapshots_path + "/active", params=profile_params)
            active = silver["snapshot_id"]
            assert sql(
                f"SELECT silver_snapshot_id FROM app.gold_scope WHERE scope = '{scope}'"
            ) == [active]
            return active

        def snapshot_parent(snapshot):
            manifest = api(
                "dataadmin", "GET", f"{snapshots_path}/{snapshot}", params=profile_params
            )
            return manifest["parent_snapshot"]

        try:
            approval = approve(revision)
            evidence["approval"] = {"revision": revision["revision"], "decision": approval}
            first = api("dataadmin", "POST", first_path, json=body)
            assert first["status"] == "PUBLISHED_WITH_QUARANTINE", first
            assert (first["records_passed"], first["records_quarantined"]) == (3, 1)
            evidence["initial"] = {
                "job_id": first_id,
                "silver": first,
                "gold": sync(first["publication"]),
            }
            records = api(
                "dataadmin",
                "GET",
                "quarantine-records",
                params={"cleaning_run_id": first["run_id"]},
            )
            assert len(records) == 1
            assert records[0]["locator"] == "sheet:Catalog QA:row:5"
            source = api("dataadmin", "GET", f"quarantine-records/{records[0]['record_id']}/source")
            assert source["source"]["sha256"] == sha
            evidence["bronze"] = {"sha256": sha, "locator": records[0]["locator"]}
            before = sql(
                f"SELECT {key}, {name_field} FROM app.{capability.target} "
                f"WHERE {key} LIKE '{stem}%' ORDER BY {key}"
            )
            assert before == [
                f"{code}|{name}" for code, name in zip(codes[:3], existing_names[:3], strict=False)
            ]

            if faculty:
                major_code = stem + "M"
                major = sql(f"""
                    INSERT INTO app.major(major_code, major_name, faculty_id, status)
                    SELECT '{major_code}', 'QA Academic dependency', faculty_id, 'ACTIVE'
                    FROM app.faculty WHERE faculty_code = '{codes[1]}'
                    RETURNING major_id;
                """)
                evidence["major_id"] = int(major[0])
                retired, jid, _ = capture([row(1, status="RETIRED")])
                blocked = api("dataadmin", "POST", retired, json=body)
                assert not blocked["publication"]
                assert "QUALITY_FACULTY_DEPENDENTS" in {
                    issue["code"] for issue in blocked["issues"]
                }
                evidence["faculty_dependency"] = {"job_id": jid, "report": blocked}
            else:
                assignment = sql(f"""
                    INSERT INTO app.assignment(
                        employee_id, department_id, position_id, start_date,
                        is_primary, assignment_status
                    )
                    SELECT e.employee_id, d.department_id, p.position_id,
                           CURRENT_DATE, FALSE, 'ACTIVE'
                    FROM (SELECT employee_id FROM app.employee ORDER BY employee_id LIMIT 1) e
                    CROSS JOIN (SELECT department_id FROM app.department ORDER BY department_id LIMIT 1) d
                    CROSS JOIN app.position p WHERE p.position_code = '{codes[1]}'
                    RETURNING assignment_id;
                """)
                assignment_id = int(assignment[0])
                evidence["assignment_id"] = assignment_id

            changed = "Approved modified catalog name"
            second_path, second_id, _ = capture([row(0, changed), row(1, "")])
            second = api("dataadmin", "POST", second_path, json=body)
            assert second["status"] == "PUBLISHED_WITH_QUARANTINE", second
            gold = sync(second["publication"])
            assert gold["database_sync_result"]["input_rows"] == 1
            evidence["upsert"] = {"job_id": second_id, "silver": second, "gold": gold}
            params = {"profile_id": pid, "entity": capability.entity}
            for result in (first, second):
                snapshot = result["publication"]["snapshot_id"]
                data = api(
                    "dataadmin", "GET", f"pipeline/silver/snapshots/{snapshot}/data", params=params
                )
                expected = changed if result is second else existing_names[0]
                assert {record[key]: record[name_field] for record in data["items"]} == dict(
                    zip(codes[:3], [expected, *existing_names[1:3]], strict=True)
                )

            second_snapshot = second["publication"]["snapshot_id"]
            collision_path, _, _ = capture([row(1), row(1, "")])
            collision = api("dataadmin", "POST", collision_path, json=body)
            assert not collision["publication"]
            assert f"{capability.code_prefix}_KEY_COLLISION" in {
                issue["code"] for issue in collision["issues"]
            }
            assert active_snapshot() == second_snapshot
            evidence["collision"] = collision

            for mode, fixture in (("INSERT", row(0)), ("UPDATE", row(3))):
                mode_path, _, _ = capture([fixture], mode)
                preview = api("dataadmin", "GET", mode_path + "/quality-profile")
                assert "QUALITY_WRITE_MODE_CONFLICT" in {
                    group["rule_id"] for group in preview["quality_evidence"]["groups"]
                }
                evidence[mode.lower()] = preview["quality_evidence"]

            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(
                    pool.map(
                        lambda _: client.post(
                            second_path,
                            headers={
                                "Authorization": f"Bearer {actors['dataadmin']['access_token']}"
                            },
                            json=body,
                        ),
                        range(2),
                    )
                )
            assert any(response.status_code == 200 for response in responses)
            for response in responses:
                assert response.status_code in (200, 409), response.text
                if response.status_code == 200 and response.json().get("publication"):
                    retry = sync(response.json()["publication"])
                    assert (
                        retry["database_sync_result"]["tables"][capability.target]["inserted"] == 0
                    )
            assert sorted(response.status_code for response in responses) == [200, 409]
            winner = next(response.json() for response in responses if response.status_code == 200)
            loser = next(response.json() for response in responses if response.status_code == 409)
            assert loser["error"]["code"] == "SILVER_PUBLICATION_REJECTED"
            winner_snapshot = winner["publication"]["snapshot_id"]
            assert snapshot_parent(winner_snapshot) == second_snapshot
            assert active_snapshot() == winner_snapshot
            committed = api("dataadmin", "GET", snapshots_path, params=profile_params)
            assert sorted(item["snapshot_id"] for item in committed["items"]) == sorted(
                [
                    first["publication"]["snapshot_id"],
                    second_snapshot,
                    winner_snapshot,
                ]
            )

            retried = api("dataadmin", "POST", second_path, json=body)
            retry_snapshot = retried["publication"]["snapshot_id"]
            assert snapshot_parent(retry_snapshot) == winner_snapshot
            assert active_snapshot() == retry_snapshot
            retry_gold = sync(retried["publication"])
            assert retry_gold["database_sync_result"]["tables"][capability.target]["inserted"] == 0
            evidence["concurrent_retry"] = {
                "responses": [response.status_code for response in responses],
                "conflict": loser["error"],
                "initial_head": second_snapshot,
                "head_after_conflict": winner_snapshot,
                "retry": retried,
                "retry_gold": retry_gold,
            }
            after = sql(
                f"SELECT {key}, {name_field} FROM app.{capability.target} "
                f"WHERE {key} LIKE '{stem}%' ORDER BY {key}"
            )
            assert after == [f"{codes[0]}|{changed}", *before[1:]]
            if not faculty:
                assert sql(f"""
                    SELECT p.position_code FROM app.assignment a
                    JOIN app.position p USING(position_id)
                    WHERE a.assignment_id = {assignment_id}
                """) == [codes[1]]
            mode_results = {}
            for mode, fixture, changes in (
                ("INSERT", row(3), "inserted"),
                ("UPDATE", row(0, "Updated using UPDATE"), "updated"),
            ):
                path, job_id, _ = capture([fixture], mode)
                mode_profile = api("dataadmin", "GET", path + "/quality-profile")
                if mode_profile["profile_id"] != pid:
                    mode_revision = api(
                        "dataadmin",
                        "POST",
                        profiles,
                        201,
                        json={
                            "profile_id": mode_profile["profile_id"],
                            "definition": mode_profile["definition"],
                        },
                    )
                    approve(mode_revision)
                published = api(
                    "dataadmin",
                    "POST",
                    path,
                    json={
                        **body,
                        "profile_id": mode_profile["profile_id"],
                    },
                )
                assert published["status"] == "PUBLISHED", published
                mode_gold = sync(published["publication"])
                assert mode_gold["database_sync_result"]["tables"][capability.target][changes] == 1
                mode_results[mode] = {"job_id": job_id, "silver": published, "gold": mode_gold}
            evidence["successful_modes"] = mode_results

            if faculty:
                race_path, race_id, _ = capture([row(2, status="DRAFT")])
                compose = json.loads(os.environ["QUALITY_COURSE_QA_COMPOSE_COMMAND"])
                assert compose[:2] == ["docker", "compose"]
                run([*compose, "stop", "gold-worker"], check=True, capture_output=True)
                try:
                    race = api("dataadmin", "POST", race_path, json=body)
                    assert race["status"] == "PUBLISHED", race
                    sql(f"""
                        INSERT INTO app.major(major_code, major_name, faculty_id, status)
                        SELECT '{stem}R', 'QA concurrent dependency', faculty_id, 'ACTIVE'
                        FROM app.faculty WHERE faculty_code = '{codes[2]}';
                    """)
                finally:
                    run([*compose, "start", "gold-worker"], check=True, capture_output=True)
                snapshot = race["publication"]["snapshot_id"]

                def latest():
                    jobs = api(
                        "dataadmin", "GET", "pipeline/gold/jobs", params={"dataset_id": dataset}
                    )
                    return next((job for job in jobs if job["silver_snapshot_id"] == snapshot), {})

                item = wait_for(
                    latest,
                    lambda job: (
                        job.get("database_sync_status")
                        in {
                            "SYNCED",
                            "FAILED",
                            "BLOCKED",
                        }
                    ),
                )
                gold_race = api("dataadmin", "GET", "pipeline/gold/jobs/" + item["job_id"])
                assert gold_race["status"] == "SUCCEEDED", gold_race
                assert gold_race["database_sync_status"] == "BLOCKED", gold_race
                assert "QUALITY_FACULTY_DEPENDENTS" in {
                    issue["code"] for issue in gold_race["database_sync_report"]["issues"]
                }
                assert sql(f"""
                    SELECT f.status FROM app.major m
                    JOIN app.faculty f USING(faculty_id)
                    WHERE m.major_code in ('{major_code}', '{stem}R')
                    ORDER BY m.major_code
                """) == ["ACTIVE", "ACTIVE"]
                evidence["faculty_concurrent_dependency"] = {
                    "job_id": race_id,
                    "silver": race,
                    "gold": gold_race,
                }
            evidence["postgresql"] = after
        finally:
            api(
                "admin",
                "POST",
                f"{profiles}/owners/grants/{grant['grant_id']}/revoke",
                200,
                json={"reason": "Temporary catalog test complete."},
            )
            if directory := os.getenv("QUALITY_CATALOG_QA_EVIDENCE_DIR"):
                Path(directory, workflow + ".json").write_text(
                    json.dumps(evidence, ensure_ascii=False, indent=2)
                )
