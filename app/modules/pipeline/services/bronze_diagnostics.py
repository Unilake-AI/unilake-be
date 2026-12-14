"""Record contract diagnostics for Bronze-only imports without publishing downstream."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.engine import Engine

from app.modules.ingestion.contracts.business_imports import (
    ROW_VALUE_ISSUE_CODES,
    ImportOptions,
    ImportValidationError,
    UploadFileLayout,
    contract_for,
    evaluate_reference_sample,
    missing_create_values,
    normalize_row,
    value_labels,
)
from app.modules.pipeline.cleaning.quarantine import quarantine_source, save_quarantine_issues
from app.modules.pipeline.repositories.cleaning_runs import CleaningRunRepository
from app.modules.pipeline.services.business_import_profile import build_import_profile
from app.modules.pipeline.services.cleaning_setup import _templates
from app.modules.pipeline.services.source_cleaning import (
    _bind_profile,
    _job_context,
    read_bronze_snapshot,
)
from app.shared.quality_policy import QUALITY_POLICY_VERSION, build_quality_evidence


def diagnose_bronze_upload(engine: Engine, job_id: int, actor: str) -> dict[str, Any]:
    context = _job_context(engine, job_id, bronze_diagnostics=True)
    output = context["output"]
    if output.get("source_type") != context["source_type"] or not isinstance(
        output.get("parser_options"), dict
    ):
        raise ValueError("BRONZE_PARSER_EVIDENCE_REQUIRED")
    if not context["upload_input"].get("business_import"):
        raise ValueError("BRONZE_DIAGNOSTIC_CONTRACT_REQUIRED")
    context["parser_options"] = output["parser_options"]
    parsed = read_bronze_snapshot(context)
    upload = context["upload_input"]
    version = upload.get("quality_policy_version", QUALITY_POLICY_VERSION)
    binding = {
        "ingestion_job_id": job_id,
        "mapping_revision": (upload.get("import_mapping_revision") or {}).get("revision", 0),
        "contract_fingerprint": upload.get("business_import_contract_fingerprint"),
        "bronze_version": output["version_id"],
        "batch_id": (upload.get("workbook_batch") or {}).get("batch_id") or f"job-{job_id}",
    }
    _, templates = _templates(context["domain"])
    try:
        profile = build_import_profile(context, parsed, templates)
    except ImportValidationError as exc:
        return {
            "status": "BLOCKED",
            "run_id": None,
            "issues": exc.issues,
            "quality_evidence": build_quality_evidence(
                exc.issues,
                version=version,
                stage="IMPORT_MAPPING",
                rows_read=parsed.rows_read,
                binding=binding,
                publication="SKIPPED",
            ),
        }
    if profile is None or profile.business_import is None:
        raise ValueError("BRONZE_DIAGNOSTIC_CONTRACT_REQUIRED")
    _bind_profile(context, profile)
    evidence = profile.business_import
    options = ImportOptions.model_validate(evidence["options"])
    contract = contract_for(options, context["domain"])
    fields = {field.name: field for field in contract.fields}
    mapping = evidence["field_mapping"]
    dictionaries = {
        name: value_labels(field, evidence.get("value_aliases", {}).get(name))
        for name, field in fields.items()
        if field.accepted_values or field.kind == "boolean"
    }
    by_locator = defaultdict(list)
    blockers = []
    normalized = []
    for locator, row in zip(parsed.record_locators, parsed.rows, strict=True):
        raw = dict(zip(parsed.columns, row, strict=True))
        try:
            values = normalize_row(
                contract,
                raw,
                mapping,
                options,
                locator,
                dictionaries,
                require_intake_fields=True,
                check_display_bounds=True,
            )
        except ImportValidationError as exc:
            for item in exc.issues:
                issue = {key: item[key] for key in ("code", "field", "locator") if key in item}
                if item["code"] not in ROW_VALUE_ISSUE_CODES:
                    blockers.append(issue)
                    continue
                by_locator[locator].append(
                    {
                        **issue,
                        "target_field": item.get("field"),
                        **(
                            {"value": str(raw[item["column"]])[:150]}
                            if item.get("field") in fields
                            and not fields[item["field"]].private
                            and raw.get(item.get("column")) is not None
                            else {}
                        ),
                        "field": item.get("column"),
                        "severity": "error",
                        "disposition": "QUARANTINED",
                        "stage": "IMPORT_CONTRACT",
                    }
                )
        else:
            normalized.append((locator, values))
    with engine.connect() as connection:
        blockers.extend(missing_create_values(connection, contract, options, normalized, mapping))
        for offset in range(0, len(parsed.rows), 500):
            rows = parsed.rows[offset : offset + 500]
            locations = []
            for locator in parsed.record_locators[offset : offset + 500]:
                match = re.fullmatch(r"(?:sheet:(.+):row:|line:)([0-9]+)", locator)
                if match is None:
                    raise ValueError("BRONZE_DIAGNOSTIC_LOCATOR_INVALID")
                locations.append((match[1], int(match[2])))
            blockers.extend(
                evaluate_reference_sample(
                    connection,
                    contract,
                    options,
                    UploadFileLayout(
                        columns=list(parsed.columns), sample=rows, sample_locations=locations
                    ),
                    context["upload_input"].get("import_mapping_revision"),
                    source_system_id=context["source_system_id"],
                    mapping=mapping,
                )
            )
    quality_evidence = build_quality_evidence(
        [*(issue for issues in by_locator.values() for issue in issues), *blockers],
        version=version,
        stage="IMPORT_CONTRACT",
        rows_read=parsed.rows_read,
        visible_fields=frozenset(name for name, field in fields.items() if not field.private),
        rows_valid=None if blockers else parsed.rows_read - len(by_locator),
        binding=binding,
        publication="SKIPPED",
    )
    if blockers:
        return {
            "quality_evidence": quality_evidence,
            "status": "BLOCKED",
            "run_id": None,
            "issues": [
                {key: item[key] for key in ("code", "field", "locator") if key in item}
                for item in blockers
            ],
        }

    counts = {
        "records_read": parsed.rows_read,
        "records_passed": parsed.rows_read - len(by_locator),
        "records_quarantined": len(by_locator),
        "records_collapsed": 0,
    }
    key_columns = [
        mapping[name] for name in contract.anchors if name in mapping and not fields[name].private
    ]
    source = {
        **quarantine_source(context, parsed),
        **(
            {"business_key_columns": key_columns}
            if len(key_columns) == len(contract.anchors)
            else {}
        ),
        "allowed_columns": [
            mapping[name] for name, field in fields.items() if name in mapping and not field.private
        ],
    }
    repository = CleaningRunRepository(engine)
    with engine.begin() as connection:
        run_id = repository.start(
            context,
            entity=contract.entity,
            actor=actor,
            session=profile.scope,
            connection=connection,
        )
        save_quarantine_issues(connection, run_id, parsed.record_locators, by_locator)
        repository.update(
            run_id,
            connection=connection,
            cleaning_status="COMPLETED",
            publication_status="SKIPPED",
            input_version=output["version_id"],
            finished_at=datetime.now(UTC),
            quarantine_source=source if by_locator else None,
            profile_evidence={
                "kind": "BRONZE_DIAGNOSTICS",
                "quality_evidence": quality_evidence,
                "contract_fingerprint": evidence["contract_fingerprint"],
                "mapping_revision": evidence.get("mapping_revision"),
            },
            **counts,
        )
    return {
        "status": "DIAGNOSED",
        "run_id": run_id,
        "ingestion_job_id": job_id,
        "quality_evidence": quality_evidence,
        **counts,
    }
