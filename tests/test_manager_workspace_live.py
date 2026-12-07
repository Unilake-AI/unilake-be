"""Read-only Manager workspace integration on the Governance PostgreSQL and MinIO stack."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest


@pytest.mark.parametrize(
    ("domain", "entities", "reports"),
    [
        (
            "hr",
            "employees positions assignments employee-qualifications qualifications",
            "workforce positions qualifications assignments",
        ),
        (
            "academic",
            "faculties majors programs courses semesters students cohorts classes teaching "
            "curricula enrollments grades",
            "students grades enrollments teaching",
        ),
        ("admissions", "years methods", "years programs majors methods results enrollment"),
    ],
)
def test_manager_workspace_live(domain, entities, reports):
    url = os.getenv("STAFF_WORKSPACE_QA_API")
    if not url:
        pytest.skip("Requires the live Governance QA stack")
    with httpx.Client(base_url=url, timeout=20) as client:
        token = client.post(
            "auth/login",
            json={
                "username": f"{domain}_manager",
                "password": os.environ["GOVERNANCE_QA_PASSWORD"],
            },
        )
        token.raise_for_status()
        client.headers["Authorization"] = "Bearer " + token.json()["access_token"]

        def read(path, expected=200, **params):
            result = client.get(path, params=params)
            assert result.status_code == expected, (
                domain,
                path,
                result.status_code,
                result.text[:400],
            )
            return result.json()

        evidence = {"business": {}, "reports": {}}
        read("manager/context")
        overview = read("manager/overview", domain=domain, limit=1, offset=0)
        if domain == "hr":
            counts = overview["hr_headcounts"]
            assert counts["departments"] == 1
            assert counts["employees"] >= 1
            assert counts["assignments"] >= 1
            assert counts["lecturers"] >= 0
            assert (
                read("manager/overview", domain=domain, limit=1, offset=9999)["hr_headcounts"]
                == counts
            )
            assert (
                read("manager/overview", domain=domain, dataset_id=999999999)["hr_headcounts"]
                is None
            )
        else:
            assert overview["hr_headcounts"] is None
        datasets = read("manager/catalog", domain=domain, limit=100)
        dataset = datasets["items"][0]
        dataset_id = dataset["dataset_id"]
        found = read("manager/catalog", domain=domain, search=dataset["dataset_name"], limit=100)
        assert any(row["dataset_id"] == dataset_id for row in found["items"])
        read(f"manager/catalog/{dataset_id}/summary")
        read("manager/analytics", domain=domain, dataset_id=dataset_id, published_from="2000-01-01")
        read("manager/issues/stats", domain=domain, dataset_id=dataset_id)
        read("pipeline/profiles/review-queue")
        read("notifications", workspace="MANAGER", limit=5)
        for entity in entities.split():
            path = f"staff/business/{domain}/{entity}"
            page = read(path, supervise=True, limit=1)
            read(path, supervise=True, search="QA", limit=1, offset=1)
            evidence["business"][entity] = page["total"]
        if domain == "admissions":
            for item in datasets["items"]:
                sample = client.get(
                    "admissions/registrations", params={"dataset_id": item["dataset_id"]}
                )
                if sample.status_code == 200:
                    evidence["registrations"] = sample.json()["total"]
                    read(
                        "admissions/registrations",
                        dataset_id=item["dataset_id"],
                        workflow="enrollment",
                        enrollment_status="CONFIRMED",
                        limit=1,
                    )
                    break
            assert "registrations" in evidence
        for report in reports.split():
            path = f"manager/business-statistics/{domain}/{report}"
            evidence["reports"][report] = read(path, limit=1)["total"]
            read(path, dataset_id=dataset_id, updated_from="2000-01-01", limit=1, offset=1)
        files = read(f"staff/files/{domain}", supervise=True, limit=1, descending=True)
        assert files["total"] > 0
        file = files["items"][0]
        jid = file["job_id"]
        assert read(f"staff/files/{domain}/{jid}", supervise=True)["file"] == file
        assert file["can_download"] is False
        read(f"staff/files/{domain}/{jid}/download", 404)
        read(
            f"staff/files/{domain}",
            supervise=True,
            uploader=file["uploader"] or "",
            limit=1,
            uploaded_from="2000-01-01T00:00:00+07:00",
            processing_status=file["processing_status"],
        )
        for other in ("hr", "academic", "admissions"):
            if other != domain:
                read(f"staff/files/{other}/{jid}", 404, supervise=True)
                read(f"staff/business/{other}", 404, supervise=True)
                read("manager/catalog", 403, domain=other)
        denied = client.post(
            "ingestion/uploads",
            data={"dataset_id": dataset_id},
            files={"file": ("qa.csv", b"test\n", "text/csv")},
        )
        assert denied.status_code == 403
        evidence["file"] = {"job_id": jid, "processing_status": file["processing_status"]}
        if output := os.getenv("MANAGER_WORKSPACE_QA_EVIDENCE"):
            destination = Path(output)
            destination.mkdir(parents=True, exist_ok=True)
            (destination / f"{domain}.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2)
            )
