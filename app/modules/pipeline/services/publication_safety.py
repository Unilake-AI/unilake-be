"""Prove incremental publication by ImportContract business keys."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select, text, tuple_

from app.modules.ingestion.contracts.business_imports import (
    ImportOptions,
    contract_for,
    normalize_value,
)
from app.repositories.business_identity import MODELS
from app.shared.publication_capabilities import (
    enabled_capability,
    manifest_capability,
)
from app.shared.quality_policy import SUPPORTED_QUALITY_POLICY_VERSIONS

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from app.modules.ingestion.contracts import BronzeBatch
    from app.modules.pipeline.services.business_import_profile import OperationalAssessment
    from app.modules.pipeline.services.source_profiles import SourceProfile
    from app.shared.publication_capabilities import PublicationCapability


def require_quality_review(context: dict[str, Any]) -> PublicationCapability:
    upload = context.get("upload_input") or {}
    options = ImportOptions.model_validate(upload.get("business_import") or {})
    capability = enabled_capability(options.import_type, context["dataset_id"])
    if (
        capability is None
        or upload.get("quality_review") is not True
        or upload.get("bronze_only") is True
        or options.processing_mode != "quality_review"
        or upload.get("quality_policy_version") not in SUPPORTED_QUALITY_POLICY_VERSIONS
    ):
        raise ValueError("QUALITY_REVIEW_UNAVAILABLE")
    return capability


def resolve_business_key(fields, columns, record, date_format) -> tuple[Any, ...] | None:
    """Normalize each physical key part exactly as the ImportContract does."""
    parts = []
    for field, column in zip(fields, columns, strict=True):
        try:
            value = normalize_value(field, record.get(column[0]), date_format)
        except (ValueError, OverflowError):
            return None
        maximum = column[1]
        if (
            value is None
            or value == ""
            or (isinstance(value, str) and maximum and len(value) > maximum)
        ):
            return None
        parts.append(value)
    return tuple(parts)


def existing_keys(
    connection: Connection, columns: tuple[Any, ...], keys: list[tuple]
) -> set[tuple]:
    found = set()
    for start in range(0, len(keys), 500):
        group = keys[start : start + 500]
        condition = (
            columns[0].in_([key[0] for key in group])
            if len(columns) == 1
            else tuple_(*columns).in_(group)
        )
        found.update(tuple(row) for row in connection.execute(select(*columns).where(condition)))
    return found


def check_publication_keys(
    connection: Connection,
    profile: SourceProfile,
    batch: BronzeBatch,
    assessment: OperationalAssessment,
) -> list[dict[str, Any]]:
    assert profile.business_import is not None
    business = profile.business_import
    options = ImportOptions.model_validate(business["options"])
    contract = contract_for(options, profile.domain)
    capability = manifest_capability(profile.entity, business)
    if (
        capability is None
        or contract.writes != (capability.target,)
        or contract.entity != capability.entity
        or contract.anchors != capability.key
        or contract.lookups
    ):
        raise ValueError("QUALITY_REVIEW_UNAVAILABLE")
    definitions = {field.name: field for field in contract.fields}
    columns = tuple(MODELS[capability.target].c[name] for name in capability.key)
    fields = tuple(definitions[name] for name in capability.key)
    sources = tuple(
        (business["field_mapping"][name], getattr(column.type, "length", None))
        for name, column in zip(capability.key, columns, strict=True)
    )
    staged: dict[tuple, list[str]] = defaultdict(list)
    blockers = list(assessment.blockers)
    updates = assessment.fields.get(profile.entity, {})
    guarded = {}

    def block(code: str, locator: str) -> None:
        blockers.append(
            {
                "code": code,
                "field": ",".join(capability.key),
                "locator": locator,
                "severity": "CRITICAL",
            }
        )

    for locator, record in zip(batch.record_locators, batch.records, strict=True):
        key = resolve_business_key(fields, sources, record, options.date_format)
        if key is None:
            block(f"{capability.code_prefix}_KEY_UNPROVEN", locator)
            continue
        staged[key].append(locator)
        if locator in updates:
            values = json.loads(updates[locator]["_business_import_row"])["values"]
            if tuple(values.get(name) for name in capability.key) != key:
                block(f"{capability.code_prefix}_KEY_UNPROVEN", locator)
            if values.get("status") in capability.guarded_statuses:
                guarded[key] = locator

    for locators in staged.values():
        if len(locators) > 1:
            for locator in locators:
                block(f"{capability.code_prefix}_KEY_COLLISION", locator)

    mode = options.write_mode or contract.default_write_mode
    if mode not in {"INSERT", "UPDATE", "UPSERT"}:
        raise ValueError("QUALITY_REPLACEMENT_UNSUPPORTED")
    accepted = {key: rows[0] for key, rows in staged.items() if rows[0] in updates}
    found = existing_keys(connection, columns, list(accepted))
    for key, locator in accepted.items():
        if (mode == "INSERT" and key in found) or (mode == "UPDATE" and key not in found):
            block("QUALITY_WRITE_MODE_CONFLICT", locator)
    for key in dependency_conflicts(connection, capability, guarded):
        block(f"{capability.code_prefix}_DEPENDENTS", guarded[key])
    return blockers


def dependency_conflicts(
    connection: Connection,
    capability: PublicationCapability,
    candidates: dict[tuple, str],
    *,
    lock: bool = False,
) -> list[tuple]:
    if not candidates or not capability.dependent_fields:
        return []
    table = MODELS[capability.target]
    pk = tuple(table.primary_key)
    if len(pk) != 1:
        raise ValueError("QUALITY_DEPENDENCY_KEY_UNSUPPORTED")
    keys = tuple(table.c[name] for name in capability.key)
    condition = (
        keys[0].in_([key[0] for key in candidates])
        if len(keys) == 1
        else tuple_(*keys).in_(candidates)
    )
    if lock:
        connection.execute(select(*pk).where(condition).order_by(*pk).with_for_update()).all()
    checks = [
        select(MODELS[name].c[field]).where(MODELS[name].c[field] == pk[0]).exists()
        for name, field in capability.dependent_fields
    ]
    return [tuple(row) for row in connection.execute(select(*keys).where(condition, or_(*checks)))]


def recheck_publication_dependencies(
    connection: Connection, entity: str, records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    guarded = {}
    capability = None
    for record in records:
        business = record.get("_business_import_contract") or {}
        if not business.get("quality_policy_version"):
            continue
        capability = manifest_capability(entity, business)
        if capability is None:
            raise ValueError("GOLD_SYNC_DELTA_EVIDENCE_INVALID")
        row = json.loads(record["_business_import_row"])
        if row["values"].get("status") in capability.guarded_statuses:
            guarded[tuple(row["values"][name] for name in capability.key)] = row["locator"]
    if not guarded or capability is None:
        return []
    connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('gold.business.sync',0))")
    )
    return [
        {"code": f"{capability.code_prefix}_DEPENDENTS", "locator": guarded[key]}
        for key in dependency_conflicts(connection, capability, guarded, lock=True)
    ]
