"""Read a sanitized end-to-end import report using ingestion's existing access rules."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from app.modules.ingestion.business_imports import CONTRACTS
from app.modules.ingestion.services.failure_explanation import explain_failure
from app.modules.ingestion.services.jobs import get_job


async def import_report(job_id: int, db: Any, user: dict[str, Any]) -> dict[str, Any]:
    ingestion = await get_job(job_id, db, user)
    row = (
        (
            await db.execute(
                text("""
        SELECT a.status AS silver_status,a.error_code AS silver_error,a.result AS silver_result,
               a.job_id AS silver_job_id,a.finished_at AS silver_finished_at,
               a.policy ? 'profile_id' AS silver_profile_ready,
               g.status AS gold_status,g.job_id AS gold_job_id,g.error_code AS gold_error,
               q.status AS database_status,q.error_code AS database_error,
               q.error_report,q.result AS database_result,
               q.preparation->'preview' AS preparation
        FROM app.auto_pipeline_job a
        LEFT JOIN app.gold_job g ON g.silver_snapshot_id=a.result->'publication'->>'snapshot_id'
        LEFT JOIN app.gold_sync_job q ON q.gold_job_id=g.job_id
        WHERE a.ingestion_job_id=:id ORDER BY a.created_at DESC,g.created_at DESC LIMIT 1
    """),
                {"id": job_id},
            )
        )
        .mappings()
        .first()
    )
    result = dict(row) if row is not None else {}
    if ingestion.quality_review:
        result = {
            "quality_review": True,
            **(
                (
                    await db.execute(
                        text("""
                    SELECT c.publication_status AS silver_status, c.error_code AS silver_error,
                           c.profile_evidence->'quality_evidence' AS quality_evidence,
                           g.status AS gold_status, g.job_id AS gold_job_id, g.error_code AS gold_error,
                           q.status AS database_status, q.error_code AS database_error,
                           q.error_report, q.result AS database_result, q.preparation->'preview' AS preparation
                    FROM app.cleaning_run c
                    LEFT JOIN app.gold_job g ON g.silver_snapshot_id=c.silver_snapshot_id
                    LEFT JOIN app.gold_sync_job q ON q.gold_job_id=g.job_id
                    WHERE c.ingestion_job_id=:id
                    ORDER BY c.started_at DESC, g.created_at DESC LIMIT 1
                """),
                        {"id": job_id},
                    )
                )
                .mappings()
                .first()
                or {}
            ),
        }
        if isinstance(result.get("quality_evidence"), dict):
            result["quality_evidence"] = {
                **result["quality_evidence"],
                "publication": result.get("silver_status"),
                "publication_reason": result.get("silver_error")
                or (
                    "SILVER_CHECKS_PASSED"
                    if result.get("silver_status") in {"PUBLISHED", "PUBLISHED_WITH_QUARANTINE"}
                    else None
                ),
            }
    silver_result = result.pop("silver_result", None) or {}
    silver_job_id = result.pop("silver_job_id", None)
    silver_finished_at = result.pop("silver_finished_at", None)
    profile_ready = result.pop("silver_profile_ready", None)
    result["ingestion_job_id"] = job_id
    result["bronze_status"] = ingestion.status
    result["bronze_only"] = ingestion.bronze_only
    if ingestion.workbook_batch:
        result["workbook_batch"] = ingestion.workbook_batch
    error_report = result.get("error_report") or silver_result.get("error_report")
    contract = CONTRACTS.get(ingestion.import_type or "")
    if error_report and contract and isinstance(error_report.get("issues"), list):
        labels = {field.name: field.aliases[0] for field in contract.fields if field.aliases}
        error_report = {
            **error_report,
            "issues": [
                {**item, "field_label": labels[item["field"]]}
                if item.get("field") in labels
                else item
                for item in error_report["issues"]
            ],
        }
    result["error_report"] = error_report
    if result.get("silver_status") == "FAILED" and not error_report and silver_job_id:
        result["failure_explanation"] = await _explain_silver_failure(
            db,
            silver_job_id,
            result.get("silver_error"),
            (silver_result.get("failure") or {}).get("stage")
            # Lượt cũ chưa lưu bước hỏng: chưa có cấu hình đọc tệp nghĩa là hỏng ngay ở bước dựng nó.
            or ("profile" if profile_ready is False else None),
            silver_finished_at,
        )
    result["database_committed"] = result.get("database_status") == "SYNCED"
    return result


async def import_preview(job_id: int, db: Any, user: dict[str, Any]) -> dict[str, Any]:
    report = await import_report(job_id, db, user)
    preview = report.get("preparation")
    if preview is None:
        if report.get("error_report"):
            preview = {"status": "BLOCKED", "error_report": report["error_report"]}
        elif (
            report.get("bronze_only")
            or report.get("bronze_status") in {"FAILED", "REJECTED"}
            or report.get("silver_status") in {"FAILED", "QUARANTINED", "CANCELED"}
            or report.get("gold_status") in {"FAILED", "SUPERSEDED"}
            or report.get("database_status") in {"SYNCED", "FAILED", "SUPERSEDED"}
        ):
            preview = {"status": "NOT_AVAILABLE"}
        else:
            preview = {"status": "PENDING"}
    return {
        "ingestion_job_id": job_id,
        "database_status": report.get("database_status"),
        "database_committed": report["database_committed"],
        "database_error": report.get("error_report") if preview["status"] == "READY" else None,
        **preview,
    }


async def _explain_silver_failure(
    db: Any, job_id: str, code: str | None, stage: str | None, finished_at: Any
) -> dict[str, Any]:
    counts = (
        (
            await db.execute(
                text("""
        SELECT count(*) FILTER (WHERE status='FAILED' AND error_code IS NOT DISTINCT FROM :code
                                AND job_id<>:id
                                AND created_at > coalesce(CAST(:at AS timestamptz), now()) - interval '7 days')
                   AS similar,
               count(*) FILTER (WHERE status='SUCCESS' AND created_at > CAST(:at AS timestamptz))
                   AS later_success
        FROM app.auto_pipeline_job
    """),
                {"code": code, "id": job_id, "at": finished_at},
            )
        )
        .mappings()
        .one()
    )
    return explain_failure(
        code,
        stage,
        similar_failures=int(counts["similar"] or 0),
        recovered=bool(counts["later_success"]),
    )
