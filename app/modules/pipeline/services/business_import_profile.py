"""Bind a business import to the existing immutable Bronze/Silver pipeline."""

from __future__ import annotations

import unicodedata
from dataclasses import replace
from datetime import UTC
from typing import TYPE_CHECKING, Any

from app.modules.ingestion.contracts.business_imports import (
    ImportOptions,
    ImportValidationError,
    contract_for,
    detect_contract,
    fingerprint,
    missing_create_values,
    normalize_row,
    normalize_value,
    packed,
    reference_fields,
    reference_workflow_mismatch,
    resolve,
    resolve_codes,
    selected_configuration,
    supported_contract_fingerprints,
    value_labels,
)
from app.modules.pipeline.contracts.automation import AUTOMATIC_RECIPE_VERSION
from app.modules.pipeline.services.source_profiles import SourceProfile
from app.modules.pipeline.services.source_schema_builder import audit_properties, generic_schema
from app.repositories.business_identity import MODELS

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from app.modules.ingestion.contracts import BronzeBatch


def build_import_profile(
    context: dict[str, Any], parsed: Any, contracts: dict[str, Any]
) -> SourceProfile | None:
    upload_input = context.get("upload_input") or {}
    supplied = upload_input.get("business_import")
    options = (
        ImportOptions.model_validate(supplied)
        if supplied
        else detect_contract(context["domain"], parsed.columns)
    )
    if options is None:
        return None
    contract = contract_for(options, context["domain"])
    current_fingerprint = fingerprint(contract.describe())
    pinned = upload_input.get("business_import_contract_fingerprint") or current_fingerprint
    if pinned not in supported_contract_fingerprints(contract):
        code = (
            "IMPORT_FACULTY_REIMPORT_REQUIRED"
            if contract.storage_version == 2
            else "IMPORT_CONTRACT_VERSION_CHANGED"
        )
        raise ImportValidationError([{"code": code}])
    config = selected_configuration(upload_input.get("import_mapping_revision"), parsed.columns)
    layout = resolve(
        contract,
        parsed.columns,
        options,
        config,
        header_version=upload_input.get("import_header_version", 1),
    )
    if layout.issues:
        raise ImportValidationError(layout.issues)
    mapping = layout.mapping
    mismatch = reference_workflow_mismatch(contract, parsed.columns, mapping)
    if mismatch is not None:
        raise ImportValidationError([mismatch])
    # Operational personal data stays in the separate business artifact.
    analytic = {
        f.name: mapping[f.name]
        for f in contract.fields
        if f.name in mapping and f.kind == "string" and not f.private
    }
    audit = audit_properties(contracts[context["domain"]])
    source, schema = generic_schema(
        context["domain"], contract.entity, analytic, {}, set(), set(), [], audit
    )
    dictionaries = {
        field.name: aliases
        for field in contract.fields
        if field.name in analytic and (aliases := field.accepted_values)
    }
    for name, aliases in dictionaries.items():
        prop = schema["$defs"][contract.entity]["properties"][name]
        prop["enum"] = sorted(set(aliases.values())) + ([None] if "null" in prop["type"] else [])
    evidence = {
        "options": options.metadata(),
        "field_mapping": mapping,
        "columns": parsed.columns,
        "contract_fingerprint": pinned,
        "layout_fingerprint": fingerprint(
            {"columns": parsed.columns, "parser": context["parser_options"]}
        ),
    }
    if upload_input.get("import_source_binding_version") == 1:
        parser = context["parser_options"]
        evidence["source_binding"] = {
            "dataset_id": context["dataset_id"],
            "domain": context["domain"],
            "source_system_id": context["source_system_id"],
            "data_source_id": context["data_source_id"],
            "filename": context["source_table"],
            "sheet_names": parser.get("sheet_names")
            or ([parser["sheet_name"]] if parser.get("sheet_name") else []),
        }
    if upload_input.get("workbook_batch"):
        evidence["workbook_batch"] = upload_input["workbook_batch"]
    if "value_aliases" in config:
        evidence["value_aliases"] = config["value_aliases"]
    if config:
        evidence["mapping_revision"] = config["revision"]
        evidence["extension_columns"] = layout.extensions
    scope = (
        "auto-"
        + fingerprint(
            {
                "dataset": context["dataset_id"],
                "source": context["data_source_id"],
                "table": context["source_table"],
                **(
                    {
                        "workflow": contract.name,
                        "sheets": sorted(
                            context["parser_options"].get("sheet_names")
                            or [context["parser_options"].get("sheet_name") or ""]
                        ),
                    }
                    if options.workbook_step
                    else {}
                ),
            }
        )[:28]
    )
    return SourceProfile(
        data_source_id=context["data_source_id"],
        dataset_id=context["dataset_id"],
        source_system_id=context["source_system_id"],
        source_type=context["source_type"],
        source_table=context["source_table"],
        domain=context["domain"],
        entity=contract.entity,
        version=AUTOMATIC_RECIPE_VERSION,
        scope=scope,
        source_schema_version=source["version"],
        source_schema=source,
        contracts={context["domain"]: schema},
        field_mapping=analytic,
        ignored_columns=[c for c in parsed.columns if c not in analytic.values()],
        format_options={name: {"trim": True, "unicode_nfc": True} for name in analytic},
        dictionaries=dictionaries,
        identity_mode="source",
        effective_at=context["created_at"].replace(tzinfo=UTC),
        business_import=evidence,
    )


def operational_fields(
    profile: SourceProfile, batch: Any, *, connection: Connection | None = None
) -> dict[str, dict[str, dict[str, str]]]:
    evidence = profile.business_import
    if evidence is None:
        return {}
    options = ImportOptions.model_validate(evidence["options"])
    contract = contract_for(options, profile.domain)
    if evidence["contract_fingerprint"] not in supported_contract_fingerprints(contract):
        raise ValueError("IMPORT_CONTRACT_VERSION_CHANGED")
    mapping = evidence["field_mapping"]
    dictionaries = {
        f.name: value_labels(f, evidence.get("value_aliases", {}).get(f.name))
        for f in contract.fields
        if f.accepted_values or f.kind == "boolean"
    }
    result = {}
    errors = []
    normalized = []
    for locator, raw in zip(batch.record_locators, batch.records, strict=True):
        supplemented: dict[str, Any] = {}
        try:
            values = normalize_row(
                contract,
                raw,
                mapping,
                options,
                locator,
                dictionaries,
                supplemented=supplemented,
                require_intake_fields=True,
            )
        except ImportValidationError as exc:
            errors.extend(exc.issues)
            continue
        normalized.append((locator, values))
        result[locator] = {
            "_business_import_row": packed(
                {
                    "domain": profile.domain,
                    "namespace": str(profile.source_system_id),
                    "locator": locator,
                    "values": values,
                    **({"supplemented_values": supplemented} if supplemented else {}),
                }
            )
        }
        if extension_columns := evidence.get("extension_columns"):
            result[locator]["_import_extensions"] = packed(
                {column: raw.get(column) for column in extension_columns}
            )
    if connection is not None:
        errors.extend(missing_create_values(connection, contract, options, normalized, mapping))
    if errors:
        raise ImportValidationError(errors)
    return {profile.entity: result}


def analytic_reference_codes(
    connection: Connection, profile: SourceProfile, batch: BronzeBatch
) -> BronzeBatch:
    """Keep analytic code columns canonical and retain all input values for Gold validation."""
    if profile.business_import is None:
        return batch
    options = ImportOptions.model_validate(profile.business_import["options"])
    contract = contract_for(options, profile.domain)
    records = [dict(row) for row in batch.records]
    for field in contract.fields:
        column = profile.field_mapping.get(field.name)
        if column is not None and field.accepted_values:
            labels = value_labels(
                field, profile.business_import.get("value_aliases", {}).get(field.name)
            )
            for row in records:
                row[column] = normalize_value(field, row.get(column), options.date_format, labels)
    for name, reference in reference_fields(contract).items():
        column = profile.field_mapping.get(name)
        if column is None:
            continue
        values = {
            unicodedata.normalize("NFC", raw.strip())
            for row in records
            if isinstance(raw := row.get(column), str) and raw.strip()
        }
        codes = resolve_codes(connection, MODELS[reference.entity], reference, values)
        for row in records:
            raw = row.get(column)
            if isinstance(raw, str) and raw.strip():
                matched = codes[unicodedata.normalize("NFC", raw.strip())]
                row[column] = matched[0] if len(matched) == 1 else None
    return replace(batch, records=tuple(records))


def mapped_person_name(profile: SourceProfile, record: dict[str, Any]) -> str | None:
    # Legacy profiles commonly omit full_name from analytic field_mapping.
    source = profile.field_mapping.get("full_name")
    if source:
        value = record.get(source)
    else:
        from app.modules.ingestion.contracts.business_imports import PERSON, header

        aliases = {header(n) for n in (PERSON[0].name, *PERSON[0].aliases)}
        matches = [v for k, v in record.items() if header(k) in aliases]
        value = matches[0] if len(matches) == 1 else None
    return value.strip() if isinstance(value, str) and value.strip() else None
