"""Exercise the versioned MinIO and PostgreSQL path on a prepared Governance QA stack."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import httpx
import pytest

QA_API = os.getenv("GOVERNANCE_QA_API")


@pytest.mark.skipif(not QA_API, reason="Cần Docker QA riêng với Bronze fixture đã nạp")
def test_bronze_diagnostics_round_trips_quarantined_source():
    fixture = Path(os.environ["GOVERNANCE_QA_BRONZE_FILE"])
    job_id = int(os.environ["GOVERNANCE_QA_BRONZE_JOB_ID"])
    with httpx.Client(base_url=QA_API, timeout=30) as client:
        login = client.post(
            "auth/login",
            json={
                "username": os.environ["GOVERNANCE_QA_ADMIN"],
                "password": os.environ["GOVERNANCE_QA_PASSWORD"],
            },
        )
        login.raise_for_status()
        client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
        diagnostics = client.post(f"pipeline/cleaning/ingestion-jobs/{job_id}/diagnostics")
        diagnostics.raise_for_status()
        run = diagnostics.json()
        assert (run["records_read"], run["records_passed"], run["records_quarantined"]) == (
            40,
            38,
            2,
        )
        history = client.get(f"cleaning-runs/{run['run_id']}")
        history.raise_for_status()
        assert history.json()["publication_status"] == "SKIPPED"
        assert history.json()["silver_snapshot_id"] is None
        quarantine = client.get("quarantine-records", params={"cleaning_run_id": run["run_id"]})
        quarantine.raise_for_status()
        records = quarantine.json()
        assert [row["locator"] for row in records] == [
            "sheet:Học phần:row:31",
            "sheet:Học phần:row:36",
        ]
        for record in records:
            source = client.get(f"quarantine-records/{record['record_id']}/source")
            source.raise_for_status()
            assert (
                source.json()["source"]["sha256"]
                == hashlib.sha256(fixture.read_bytes()).hexdigest()
            )
            assert "IMPORT_VALUE_INVALID" in record["error_codes"]
