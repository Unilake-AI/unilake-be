"""Persist a confirmed workbook plan and enqueue its original Excel inputs atomically."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

from fastapi import UploadFile
from minio.error import MinioException
from sqlalchemy import text
from urllib3.exceptions import HTTPError

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.admissions.contracts import STAFF_ROLES, AdmissionRuleError
from app.modules.ingestion.business_imports import ImportOptions, fingerprint
from app.modules.ingestion.services.access import submit_domains, upload_domains
from app.modules.ingestion.services.mapping_configuration import destination_scope
from app.modules.ingestion.services.uploads import receive_upload
from app.modules.ingestion.services.workbook_dependencies import (
    dependency_order,
    inspect_dependencies,
)
from app.modules.ingestion.services.workbook_plan import build_workbook_steps, invalid_workbook_plan
from app.repositories.admission_workflow_repo import dataset_scope as admission_scope
from app.repositories.import_mapping_repo import revisions
from app.repositories.upload_repo import upload_target
from app.repositories.workbook_key_proof import WORKBOOK_PROVIDER_RECEIPT
from app.shared.async_io import run_io

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.ingestion.services.workbook_plan import WorkbookSelection


async def prepare_batch(
    db: AsyncSession,
    user: dict[str, Any],
    file: UploadFile,
    parser: dict[str, Any],
    selections: list[WorkbookSelection],
) -> dict[str, Any]:
    configurations = {}
    namespaces = {}
    bindings = {}
    for target, workflow in sorted({(c.dataset_id, c.import_type) for c in selections}):
        scope, contract = await destination_scope(db, user, target, "EXCEL", workflow)
        if (contract.workbook_provides and contract.workbook_provides.namespaced) or (
            contract.workbook_requires and contract.workbook_requires.namespaced
        ):
            roles = user.get("roles", [])
            roles = frozenset([roles] if isinstance(roles, str) else roles)
            if roles.isdisjoint(STAFF_ROLES):
                raise AppException(
                    "Không có quyền nạp hồ sơ tuyển sinh.", code="FORBIDDEN", status_code=403
                )
            try:
                await db.run_sync(
                    lambda session, target=target, roles=roles: admission_scope(
                        session.connection(), target, roles, lock=False
                    )
                )
            except AdmissionRuleError:
                raise AppException(
                    "Không có quyền nạp vào bộ dữ liệu tuyển sinh.",
                    code="FORBIDDEN",
                    status_code=403,
                ) from None
        rows = await revisions(db, scope)
        namespaces[target, workflow] = scope.source_system_id
        bindings[target, workflow] = {
            "source_system_id": scope.source_system_id,
            "contract_fingerprint": scope.contract_fingerprint,
        }
        if rows:
            configurations[target, workflow] = rows[0]
    steps = await run_io(
        build_workbook_steps,
        file.file,
        parser,
        selections,
        configurations,
        use_default_order=False,
        allowed_domains=submit_domains(user),
    )
    await inspect_dependencies(db, file.file, steps, configurations, namespaces)
    steps = dependency_order(steps)
    await file.seek(0)
    digest = hashlib.sha256()
    size = 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > settings.upload_max_bytes:
            raise invalid_workbook_plan("Workbook vượt dung lượng cho phép.")
        digest.update(chunk)
    sha = digest.hexdigest()
    for step in steps:
        step.update(bindings[step["dataset_id"], step["import_type"]])
    return {
        "kind": (
            "single"
            if len(selections) == 1
            else "same"
            if len({item.import_type for item in selections}) == 1
            else "mixed"
        ),
        "steps": steps,
        "source_sha256": sha,
        "plan_digest": fingerprint([file.filename, sha, steps]),
        "can_confirm": not any(step["issue_count"] for step in steps),
    }


async def batch_status(db: AsyncSession, user: dict[str, Any], batch_id: UUID) -> dict[str, Any]:
    upload_domains(user)
    params = {"batch": str(batch_id), "actor": str(user["sub"])}
    batch = (
        (
            await db.execute(
                text("""
        SELECT batch_id, requested_by, plan_digest, source_filename, created_at
        FROM app.workbook_batch WHERE batch_id=:batch AND requested_by=:actor
    """),
                params,
            )
        )
        .mappings()
        .first()
    )
    if batch is None:
        raise AppException(
            "Không tìm thấy batch.", code="WORKBOOK_BATCH_NOT_FOUND", status_code=404
        )
    records = (
        (
            await db.execute(
                text(f"""
        SELECT st.step_id,st.job_id,
               CASE WHEN receipt.status='SYNCED' THEN 'SYNCED'
                    WHEN receipt.status IN ('FAILED','BLOCKED','SUPERSEDED') THEN 'FAILED'
                    ELSE st.status END AS status,
               st.error_code,st.configuration
        FROM app.workbook_batch_step_state st
        LEFT JOIN LATERAL ({WORKBOOK_PROVIDER_RECEIPT}) receipt
          ON st.configuration->>'quality_review'='true'
        WHERE st.batch_id=:batch ORDER BY st.step_id
    """),
                params,
            )
        )
        .mappings()
        .all()
    )
    steps = []
    for record in records:
        configuration = record["configuration"]
        await destination_scope(
            db, user, configuration["dataset_id"], "EXCEL", configuration["import_type"]
        )
        steps.append(
            {
                **configuration,
                "job_id": record["job_id"],
                "status": record["status"],
                "error_code": record["error_code"],
            }
        )
    ordered = dependency_order(steps)
    statuses = {}
    for step in ordered:
        waits = [statuses[key] for key in step["depends_on"]]
        if step["status"] == "QUEUED" and any(state != "SYNCED" for state in waits):
            step["status"] = (
                "BLOCKED" if any(state in {"FAILED", "BLOCKED"} for state in waits) else "WAITING"
            )
        statuses[step["step_id"]] = step["status"]
    values = set(statuses.values())
    state = (
        "SYNCED"
        if values == {"SYNCED"}
        else "RUNNING"
        if values & {"QUEUED", "PROCESSING", "WAITING"}
        else "BLOCKED"
    )
    return {
        "batch_id": str(batch_id),
        "status": state,
        "plan_digest": batch["plan_digest"],
        "source_filename": batch["source_filename"],
        "steps": ordered,
    }


async def confirm_batch(
    db: AsyncSession,
    user: dict[str, Any],
    file: UploadFile,
    parser: dict[str, Any],
    selections: list[WorkbookSelection],
    batch_id: UUID,
    plan_digest: str,
) -> dict[str, Any]:
    actor = str(user["sub"])
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"workbook:{batch_id}"},
    )
    known = (
        (
            await db.execute(
                text("""
        SELECT requested_by,plan_digest FROM app.workbook_batch WHERE batch_id=:batch
    """),
                {"batch": str(batch_id)},
            )
        )
        .mappings()
        .first()
    )
    if known:
        if known["requested_by"] != actor or known["plan_digest"] != plan_digest:
            raise AppException(
                "Mã batch đã được dùng cho kế hoạch khác.",
                code="WORKBOOK_BATCH_CONFLICT",
                status_code=409,
            )
        return await batch_status(db, user, batch_id)

    plan = await prepare_batch(db, user, file, parser, selections)
    if not plan["can_confirm"] or plan["plan_digest"] != plan_digest:
        raise AppException(
            "Dữ liệu hoặc kế hoạch đã thay đổi. Hãy kiểm tra lại trước khi nạp.",
            code="WORKBOOK_PLAN_CHANGED",
            status_code=409,
        )
    await db.execute(
        text("""
        INSERT INTO app.workbook_batch(batch_id,requested_by,plan_digest,source_filename,source_sha256)
        VALUES(:batch,:actor,:digest,:filename,:sha)
    """),
        {
            "batch": str(batch_id),
            "actor": actor,
            "digest": plan_digest,
            "filename": file.filename,
            "sha": plan["source_sha256"],
        },
    )
    # Acquire dataset locks in the same order for concurrent batches.
    for dataset_id in sorted({step["dataset_id"] for step in plan["steps"]}):
        await upload_target(db, dataset_id, "EXCEL", actor, allowed_domains=submit_domains(user))
    for step in plan["steps"]:
        await file.seek(0)
        # Each job retains the original immutable workbook. The plan only
        # supplies the previously validated selector and mapping revision.
        copy = UploadFile(file.file, filename=file.filename)
        options = ImportOptions(
            import_type=step["import_type"],
            workbook_step=True,
            mapping_revision=step["mapping_revision"],
            unmapped_policy="bronze",
            write_mode=step.get("write_mode"),
            processing_mode="quality_review" if step.get("quality_review") else "business",
        )
        try:
            job = await receive_upload(
                db,
                copy,
                step["dataset_id"],
                json.dumps(step["parser_options"]),
                user,
                import_options=options.model_dump_json(),
                replay_source_system_id=step["source_system_id"],
                workbook_batch={
                    "batch_id": str(batch_id),
                    "step_id": step["step_id"],
                    **(
                        {
                            "proof_version": step["dependency_proof"]["version"],
                            "plan_digest": plan_digest,
                            "source_sha256": plan["source_sha256"],
                        }
                        if "dependency_proof" in step
                        else {}
                    ),
                },
                close_file=False,
            )
        except (OSError, HTTPError, MinioException, ValueError):
            raise AppException(
                "Không thể lưu workbook.", code="UPLOAD_STORAGE_UNAVAILABLE", status_code=503
            ) from None
        await db.execute(
            text("""
            INSERT INTO app.workbook_batch_step(batch_id,step_id,root_job_id,configuration)
            VALUES(:batch,:step,:job,CAST(:config AS jsonb))
        """),
            {
                "batch": str(batch_id),
                "step": step["step_id"],
                "job": job.ingestion_job_id,
                "config": json.dumps(step),
            },
        )
    for step in plan["steps"]:
        for prerequisite in step["depends_on"]:
            await db.execute(
                text("""
                INSERT INTO app.workbook_batch_dependency(batch_id,step_id,prerequisite_id)
                VALUES(:batch,:step,:parent)
            """),
                {"batch": str(batch_id), "step": step["step_id"], "parent": prerequisite},
            )
    await db.commit()
    return await batch_status(db, user, batch_id)
