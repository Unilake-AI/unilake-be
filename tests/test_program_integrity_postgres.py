"""Run the Program synchronization regression against dedicated PostgreSQL QA."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, insert, select, text

from app.modules.ingestion.business_imports import CONTRACTS, packed
from app.repositories.business_import_repo import ImportBlockedError
from app.repositories.gold_business_sync_repo import MODELS, sync_records
from tests.test_business_imports import payload


def assert_program_identity(connection):
    from uuid import uuid4

    from app.repositories.business_identity import _save_identity, canonical

    tag = uuid4().hex[:10]
    namespace = str(int(tag[:6], 16) + 100)
    code_a, code_b, code_c = (f"QA-{tag}-{label}" for label in "ABC")
    major_code = f"QA-M-{tag}"
    major_id = connection.execute(
        insert(MODELS["major"])
        .values(major_code=major_code, major_name="QA Major")
        .returning(MODELS["major"].c.major_id)
    ).scalar_one()
    table = MODELS["program"]
    ids = {}
    for code in (code_a, code_b):
        ids[code] = connection.execute(
            insert(table)
            .values(
                program_code=code,
                program_name=code,
                degree_level="Bachelor",
                major_id=major_id,
            )
            .returning(table.c.program_id)
        ).scalar_one()
    entity = CONTRACTS["academic_program"].entity
    curriculum = MODELS["curriculum"]
    curriculum_id = connection.execute(
        insert(curriculum)
        .values(
            program_id=ids[code_a],
            curriculum_code=tag,
            curriculum_name="Dependent QA curriculum",
            version="v1",
        )
        .returning(curriculum.c.curriculum_id)
    ).scalar_one()
    evidence = {}
    scope = "production:qa-program-" + tag
    snapshot = str(uuid4())
    connection.execute(
        text("""
        INSERT INTO app.gold_scope(scope,dataset_id,domain,silver_snapshot_id)
        SELECT :scope,dataset_id,domain,:snapshot FROM app.gold_scope
        WHERE domain='academic' LIMIT 1
    """),
        {"scope": scope, "snapshot": snapshot},
    )
    generation = 0

    def submit(code, name, mode):
        batch = payload(
            "academic_program",
            [
                {
                    "program_code": code,
                    "program_name": name,
                    "degree_level": "Bachelor",
                    "major_code": major_code,
                }
            ],
            namespace=namespace,
        )
        record = batch[entity][0]
        row = json.loads(record["_business_import_row"])
        row["contract"]["options"]["write_mode"] = mode
        record["_business_import_row"] = packed(row)
        nonlocal generation
        generation += 1
        job_id = str(uuid4())
        connection.execute(
            text("""
            INSERT INTO app.gold_job(job_id,scope,dataset_id,domain,generation,silver_snapshot_id,status)
            SELECT :job,scope,dataset_id,domain,:generation,silver_snapshot_id,'SUCCEEDED'
            FROM app.gold_scope WHERE scope=:scope
        """),
            {"job": job_id, "generation": generation, "scope": scope},
        )
        return sync_records(connection, batch, job_id)

    legacy_key = canonical({"natural": [code_a, code_a, major_code, "Bachelor"]})
    _save_identity(
        connection,
        namespace,
        "program",
        legacy_key,
        {"program_id": ids[code_a]},
        str(uuid4()),
        False,
    )
    evidence["update"] = submit(code_a, "Updated A", "UPDATE").report
    evidence["insert"] = submit(code_c, "New C", "INSERT").report
    evidence["upsert"] = submit(code_b, "Updated B", "UPSERT").report
    evidence["retry"] = submit(code_b, "Updated B", "UPSERT").report
    with pytest.raises(ImportBlockedError, match="IMPORT_UPDATE_TARGET_MISSING"):
        submit(f"QA-{tag}-MISSING", "Missing", "UPDATE")
    _save_identity(
        connection,
        namespace,
        "program",
        legacy_key,
        {"program_id": ids[code_b]},
        str(uuid4()),
        True,
    )
    with pytest.raises(ImportBlockedError, match="IMPORT_PROGRAM_IDENTITY_CONFLICT"):
        submit(code_a, "Do not change", "UPSERT")
    observed = dict(
        connection.execute(
            select(table.c.program_code, table.c.program_name).where(table.c.major_id == major_id)
        ).all()
    )
    assert observed == {code_a: "Updated A", code_b: "Updated B", code_c: "New C"}
    assert evidence["retry"]["tables"]["program"]["inserted"] == 0
    assert (
        connection.scalar(
            select(curriculum.c.program_id).where(curriculum.c.curriculum_id == curriculum_id)
        )
        == ids[code_a]
    )
    evidence["dependent_curriculum"] = {"curriculum_id": curriculum_id, "program_id": ids[code_a]}
    evidence["legacy_conflict"] = "IMPORT_PROGRAM_IDENTITY_CONFLICT"
    evidence["missing_update"] = "IMPORT_UPDATE_TARGET_MISSING"
    return evidence


def test_program_selects_by_code_and_rejects_conflicting_legacy_identity():
    url = os.getenv("PROGRAM_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires dedicated PostgreSQL QA")
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                evidence = assert_program_identity(connection)
            finally:
                transaction.rollback()
        if report := os.getenv("PROGRAM_TEST_EVIDENCE"):
            Path(report).write_text(json.dumps(evidence, indent=2))
    finally:
        engine.dispose()
