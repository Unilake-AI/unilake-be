"""Bind a business import to the existing immutable Bronze/Silver pipeline."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, replace
from dataclasses import field as dc_field
from datetime import UTC, datetime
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
from app.repositories.business_identity import MODELS, text_column_lengths
from app.shared.publication_capabilities import CAPABILITIES, manifest_capability
from app.shared.quality_policy import STRUCTURE_CODES, row_can_be_isolated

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
    pilot = upload_input.get("quality_review") is True
    capability = CAPABILITIES.get(contract.name) if pilot else None
    if pilot and capability is None:
        raise ValueError("QUALITY_REVIEW_UNAVAILABLE")
    key_fields = list(capability.key) if capability else []
    audit = audit_properties(contracts[context["domain"]])
    source, schema = generic_schema(
        context["domain"], contract.entity, analytic, {}, set(), set(key_fields), key_fields, audit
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
    if pilot:
        scope = (
            "course-quality-"
            + fingerprint(
                {
                    "dataset": context["dataset_id"],
                    "source": context["data_source_id"],
                }
            )[:24]
        )
        evidence["quality_policy_version"] = upload_input["quality_policy_version"]
        if contract.name != "academic_course":
            scope = (
                "quality-"
                + fingerprint(
                    {
                        "dataset": context["dataset_id"],
                        "source": context["data_source_id"],
                        "contract": contract.name,
                    }
                )[:28]
            )
            evidence["publication_capability_version"] = upload_input.get(
                "publication_capability_version"
            )
            if manifest_capability(contract.entity, evidence) is None:
                raise ValueError("QUALITY_REVIEW_UNAVAILABLE")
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
        format_options={
            name: {"trim": True, "unicode_nfc": True} for name in analytic if name not in key_fields
        },
        dictionaries=dictionaries,
        identity_mode="source",
        effective_at=datetime(1970, 1, 1, tzinfo=UTC)
        if pilot
        else context["created_at"].replace(tzinfo=UTC),
        source_preview_columns=list(analytic.values()) if pilot else [],
        business_import=evidence,
    )


@dataclass
class OperationalAssessment:
    fields: dict[str, dict[str, dict[str, str]]] = dc_field(default_factory=dict)
    quarantined: dict[str, list[dict[str, Any]]] = dc_field(default_factory=dict)
    blockers: list[dict[str, Any]] = dc_field(default_factory=list)
    normalization: list[dict[str, Any]] = dc_field(default_factory=list)


def assess_operational_fields(
    profile: SourceProfile,
    batch: Any,
    *,
    connection: Connection | None = None,
    isolate_rows: bool = False,
    quarantine_rows: bool = False,
) -> OperationalAssessment:
    """Chuẩn hóa từng dòng theo hợp đồng import.

    `isolate_rows`: chế độ kiểm tra chất lượng, chỉ cách ly lỗi ở trường được phép cách ly.
    `quarantine_rows`: nạp thường. Bronze không còn chặn lỗi nghiệp vụ nên mọi lỗi theo dòng
    (giá trị, thiếu dữ liệu, tham chiếu, trùng mã) đều thành hồ sơ cách ly ở đây; chỉ lỗi cấp
    tệp mới là blocker.
    """
    evidence = profile.business_import
    if evidence is None:
        return OperationalAssessment()
    options = ImportOptions.model_validate(evidence["options"])
    contract = contract_for(options, profile.domain)
    if evidence["contract_fingerprint"] not in supported_contract_fingerprints(contract):
        raise ValueError("IMPORT_CONTRACT_VERSION_CHANGED")
    capability = manifest_capability(profile.entity, evidence) if isolate_rows else None
    if isolate_rows and capability is None:
        raise ValueError("QUALITY_REVIEW_UNAVAILABLE")
    mapping = evidence["field_mapping"]
    dictionaries = {
        f.name: value_labels(f, evidence.get("value_aliases", {}).get(f.name))
        for f in contract.fields
        if f.accepted_values or f.kind == "boolean"
    }
    text_limits = text_column_lengths(capability.target) if capability else None
    result = {}
    assessment = OperationalAssessment()
    errors = []
    normalized = []
    raw_by_locator = {}
    isolating = isolate_rows or quarantine_rows
    for locator, raw in zip(batch.record_locators, batch.records, strict=True):
        if isolating:
            raw_by_locator[locator] = raw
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
                check_display_bounds=isolating,
                text_limits=text_limits,
            )
        except ImportValidationError as exc:
            errors.extend(exc.issues)
            continue
        if isolate_rows:
            for name, value in values.items():
                column = mapping.get(name)
                if column is not None and value is not None and value != raw.get(column):
                    assessment.normalization.append(
                        {
                            "code": "IMPORT_VALUE_NORMALIZED",
                            "field": name,
                            "column": column,
                            "locator": locator,
                            "stage": "IMPORT_CONTRACT",
                            "severity": "INFO",
                            "disposition": "NORMALIZED",
                        }
                    )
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
        write_options = (
            options.model_copy(update={"write_mode": "INSERT"}) if isolate_rows else options
        )
        errors.extend(
            missing_create_values(connection, contract, write_options, normalized, mapping)
        )
    if quarantine_rows:
        errors.extend(duplicate_key_issues(contract, mapping, normalized))
        if connection is not None and not options.workbook_step:
            # Bước workbook tự kiểm tra phụ thuộc giữa các sheet; mã do sheet trước tạo có thể
            # chưa đồng bộ khi sheet sau tới Silver nên không đối chiếu danh mục ở đây.
            errors.extend(
                reference_row_issues(connection, contract, options, profile, batch, mapping)
            )
    private = {f.name for f in contract.fields if f.private}
    for item in errors:
        if (capability and row_can_be_isolated(item, capability.isolatable_fields)) or (
            quarantine_rows
            and item.get("locator") in raw_by_locator
            and item.get("code") not in STRUCTURE_CODES
        ):
            if item.get("field") in private:
                # Hồ sơ cách ly hiển thị cho Data Admin: không chép dữ liệu cá nhân vào đó.
                item = {key: value for key, value in item.items() if key != "value"}
            raw_value = (
                raw_by_locator[item["locator"]].get(item.get("column"))
                if item.get("column") and item.get("field") not in private
                else None
            )
            assessment.quarantined.setdefault(item["locator"], []).append(
                {
                    **item,
                    "target_field": item["field"],
                    "value": item["value"][:150]
                    if isinstance(item.get("value"), str)
                    else str(raw_value)[:150]
                    if raw_value is not None
                    else None,
                    "field": item.get("column") or item["field"],
                    "severity": "error",
                    "disposition": "QUARANTINED",
                    "stage": "IMPORT_CONTRACT",
                }
            )
            result.pop(item["locator"], None)
        else:
            assessment.blockers.append(item)
    assessment.fields = {profile.entity: result}
    return assessment


REFERENCE_ROW_CODES = {
    "IMPORT_REFERENCE_SAMPLE_MISSING": "IMPORT_REFERENCE_MISSING",
    "IMPORT_REFERENCE_SAMPLE_AMBIGUOUS": "IMPORT_REFERENCE_AMBIGUOUS",
}


def duplicate_key_issues(
    contract: Any, mapping: dict[str, str], normalized: list[tuple[str, dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Dòng trùng khóa nhưng khác nội dung: cách ly cả dòng gốc lẫn dòng trùng."""
    from app.modules.ingestion.services.duplicate_keys import DuplicateKeyTracker

    tracker = DuplicateKeyTracker(contract, mapping)
    issues: list[dict[str, Any]] = []
    marked: set[tuple[str, str]] = set()
    for locator, values in normalized:
        for item in tracker.check(values, locator, None, None):
            previous = item["previous_locators"][0]
            for row, related in ((locator, previous), (previous, locator)):
                if (row, item["field"]) in marked:
                    continue
                marked.add((row, item["field"]))
                issues.append(
                    {
                        "code": item["code"],
                        "field": item["field"],
                        "column": item["column"],
                        "locator": row,
                        "related_locator": related,
                    }
                )
    return issues


def reference_row_issues(
    connection: Connection,
    contract: Any,
    options: ImportOptions,
    profile: SourceProfile,
    batch: Any,
    mapping: dict[str, str],
) -> list[dict[str, Any]]:
    """Đối chiếu mã tham chiếu với danh mục như bước nạp, nhưng chạy trên dữ liệu đã vào Bronze."""
    from types import SimpleNamespace

    from app.modules.ingestion.services.reference_preview import evaluate_reference_sample

    locations: list[tuple[str | None, int]] = []
    by_location: dict[tuple[str | None, int], str] = {}
    for index, locator in enumerate(batch.record_locators):
        parts = locator.split(":")
        if len(parts) == 4 and parts[0] == "sheet" and parts[3].isdecimal():
            place: tuple[str | None, int] = (parts[1], int(parts[3]))
        elif len(parts) == 2 and parts[1].isdecimal():
            place = (None, int(parts[1]))
        else:
            place = (None, index + 2)
        locations.append(place)
        by_location[place] = locator
    columns = list(dict.fromkeys(name for row in batch.records for name in row))
    layout = SimpleNamespace(
        columns=columns,
        sample=[tuple(row.get(name) for name in columns) for row in batch.records],
        sample_locations=locations,
        sheet_name=None,
    )
    found = evaluate_reference_sample(
        connection,
        contract,
        options,
        layout,
        None,
        source_system_id=profile.source_system_id,
        mapping=mapping,
    )
    issues = []
    for item in found:
        locator = by_location.get((item.get("sheet"), item.get("row_number")))
        if locator is None:
            continue
        issues.append(
            {
                **item,
                "code": REFERENCE_ROW_CODES.get(item["code"], item["code"]),
                "locator": locator,
            }
        )
    return issues


def operational_fields(
    profile: SourceProfile, batch: Any, *, connection: Connection | None = None
) -> dict[str, dict[str, dict[str, str]]]:
    assessment = assess_operational_fields(profile, batch, connection=connection)
    if assessment.blockers:
        raise ImportValidationError(assessment.blockers)
    return assessment.fields


def analytic_reference_codes(
    connection: Connection, profile: SourceProfile, batch: BronzeBatch
) -> BronzeBatch:
    """Keep analytic code columns canonical and retain all input values for Gold validation."""
    if profile.business_import is None:
        return batch
    options = ImportOptions.model_validate(profile.business_import["options"])
    contract = contract_for(options, profile.domain)
    capability = manifest_capability(profile.entity, profile.business_import)
    records = [dict(row) for row in batch.records]
    for field in contract.fields:
        column = profile.field_mapping.get(field.name)
        if column is not None and (
            field.accepted_values
            or (
                capability
                and options.processing_mode == "quality_review"
                and field.name in capability.key
            )
        ):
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
