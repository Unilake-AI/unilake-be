"""Verify planned catalog keys against PostgreSQL and committed workbook receipts."""

from __future__ import annotations

from collections import defaultdict
from itertools import islice
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, text

from app.repositories.business_identity import MODELS, BusinessSyncBlockedError

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

PROOF_VERSION = 1
# Global catalog keys with a physical unique constraint. Namespaced and compound
# references continue through the contract's existing validation and atomic plan.
KEY_FIELDS = {
    "faculty": "faculty_code",
    "major": "major_code",
    "program": "program_code",
    "course": "course_code",
    "semester": "semester_code",
    "position": "position_code",
    "cohort_class": "cohort_code",
    "class": "class_code",
    "admission_year": "year_label",
    "admission_method": "method_code",
}


def read_catalog_rows(connection: Connection, keys, *, lock: bool) -> dict:
    found = {}
    for catalog, codes in sorted(keys.items()):
        table = MODELS[catalog]
        field = table.c[KEY_FIELDS[catalog]]
        pk = next(iter(table.primary_key))
        columns = [field.label("code"), pk.label("id")]
        if catalog == "faculty":
            columns.append(table.c.status)
        remaining = iter(sorted(codes))
        while batch := list(islice(remaining, 500)):
            query = select(*columns).where(field.in_(batch)).order_by(pk)
            if lock:
                query = query.with_for_update(read=True)
            for row in connection.execute(query).mappings():
                found[catalog, row["code"]] = dict(row)
    return found


def required_keys(connection: Connection, binding: dict, source: dict, revision: int):
    batch_id, step_id = binding["batch_id"], binding["step_id"]
    step = (
        connection.execute(
            text("""
            SELECT st.configuration, b.plan_digest, b.source_sha256
            FROM app.workbook_batch_step st JOIN app.workbook_batch b USING(batch_id)
            WHERE st.batch_id=:batch AND st.step_id=:step
        """),
            {"batch": batch_id, "step": step_id},
        )
        .mappings()
        .one_or_none()
    )
    if step is not None:
        config = step["configuration"]
        proof = config.get("dependency_proof", {})
        selectors = config["parser_options"]
        sheets = selectors.get("sheet_names") or [selectors.get("sheet_name")]
        if (
            binding.get("proof_version") == proof.get("version") == PROOF_VERSION
            and binding.get("plan_digest") == step["plan_digest"]
            and binding.get("source_sha256") == step["source_sha256"]
            and config["dataset_id"] == source.get("dataset_id")
            and config["source_system_id"] == source.get("source_system_id")
            and config["mapping_revision"] == revision
            and sheets == source.get("sheet_names")
        ):
            return proof["requirements"]
    raise BusinessSyncBlockedError("WORKBOOK_KEY_PROOF_INVALID", "workbook")


# Select the exact ingestion attempt. Manual Quality Review uses its Cleaning Run;
# ordinary workbook jobs use the auto-pipeline receipt.
WORKBOOK_PROVIDER_RECEIPT = """
    SELECT q.gold_job_id, q.status, c.run_id
    FROM app.cleaning_run c
    JOIN app.gold_job g ON g.silver_snapshot_id=c.silver_snapshot_id
    JOIN app.gold_sync_job q ON q.gold_job_id=g.job_id
    WHERE c.ingestion_job_id=st.job_id
    AND (st.configuration->>'quality_review'='true' OR c.auto_job_id IS NOT NULL)
    ORDER BY c.finished_at DESC NULLS LAST, g.created_at DESC, c.run_id LIMIT 1
"""


def provider_receipts(connection: Connection, batch_id: str, providers: set[int]) -> dict:
    if not providers:
        return {}
    return {
        step: (job_id, run_id)
        for step, job_id, run_id in connection.execute(
            text(f"""
                SELECT st.step_id, result.gold_job_id, result.run_id
                FROM app.workbook_batch_step_state st
                JOIN LATERAL ({WORKBOOK_PROVIDER_RECEIPT}) result ON true
                WHERE st.batch_id=:batch AND st.step_id=ANY(:steps)
                AND result.status='SYNCED'
            """),
            {"batch": batch_id, "steps": sorted(providers)},
        )
    }


def quarantined_locations(connection: Connection, run_ids: set[str]) -> set[tuple]:
    if not run_ids:
        return set()
    return {
        (run_id, locator)
        for run_id, locator in connection.execute(
            text("""
                SELECT cleaning_run_id, locator FROM app.quarantine_record
                WHERE cleaning_run_id=ANY(:runs)
            """),
            {"runs": sorted(run_ids)},
        )
    }


def committed_keys(connection: Connection, job_ids: set[str], batch_id: str) -> set[tuple]:
    if not job_ids:
        return set()
    return {
        (job_id, entity, target.get(next(iter(MODELS[entity].primary_key)).name), code)
        for job_id, entity, target, code in connection.execute(
            text("""
                SELECT gold_job_id, entity, target_key, evidence->>'business_key'
                FROM app.business_import_change
                WHERE gold_job_id=ANY(:jobs) AND evidence->'workbook_batch'->>'batch_id'=:batch
            """),
            {"jobs": sorted(job_ids), "batch": batch_id},
        )
        if entity in KEY_FIELDS
    }


def verify_workbook_keys(
    connection: Connection,
    evidence: dict,
    rows: list[tuple[str, dict[str, Any]]],
    *,
    lock: bool,
) -> tuple[list[dict], list[dict]]:
    binding = evidence.get("workbook_batch") or {}
    if "proof_version" not in binding:
        return [], []
    required = required_keys(
        connection, binding, evidence.get("source_binding", {}), evidence.get("mapping_revision", 0)
    )
    keys = defaultdict(set)
    for item in required:
        keys[item["catalog"]].add(item["code"])
    targets = read_catalog_rows(connection, keys, lock=lock)
    providers = {item["provider_step"] for item in required if "provider_step" in item}
    receipts = provider_receipts(connection, binding["batch_id"], providers)
    committed = committed_keys(
        connection, {job for job, _ in receipts.values()}, binding["batch_id"]
    )
    quarantined = quarantined_locations(connection, {run for _, run in receipts.values()})
    by_locator = dict(rows)
    errors, decisions = [], {}
    for item in required:
        locator, field = item["locator"], item["field"]
        catalog, code = item["catalog"], item["code"]
        provider = item.get("provider_step")
        target = targets.get((catalog, code))
        job, run = receipts.get(provider, (None, None))
        provider_isolated = (run, item.get("provider_locator")) in quarantined
        state = "QUARANTINED" if provider_isolated else "MISSING"
        if target is not None:
            if catalog == "faculty" and target["status"] != "ACTIVE":
                state = "INELIGIBLE"
            elif by_locator.get(locator, {}).get(field) != code:
                state = "REFERENCE_CHANGED"
            elif provider is None and target["id"] == item["target_id"]:
                state = "EXISTING"
            elif provider_isolated and target["id"] == item.get("target_id"):
                state = "EXISTING_AFTER_QUARANTINE"
            elif (job, catalog, target["id"], code) in committed:
                state = "SYNCED"
            else:
                state = "UNPROVEN"
        if state not in {"SYNCED", "EXISTING", "EXISTING_AFTER_QUARANTINE"}:
            errors.append(
                {"code": "WORKBOOK_DEPENDENCY_" + state, "field": field, "locator": locator}
            )
        decisions[catalog, code, provider] = {
            "catalog": catalog,
            "code": code,
            "provider_step": provider,
            "state": state,
            "provider_gold_job_id": job,
            "provider_quarantined": provider_isolated,
            "target_id": target["id"] if target else None,
        }
    return errors, list(decisions.values())
