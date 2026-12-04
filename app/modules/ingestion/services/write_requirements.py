"""Find missing writable values before business publication."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.modules.ingestion.business_imports import issue
from app.modules.ingestion.reference_lookup import REFERENCES, resolve_codes
from app.modules.ingestion.services.compound_targets import existing_compound_keys
from app.repositories.business_identity import MODELS, requires_value_on_create

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from app.modules.ingestion.business_imports import ImportContract, ImportOptions


def missing_create_values(
    connection: Connection | None,
    contract: ImportContract,
    options: ImportOptions,
    rows: list[tuple[str, dict[str, Any]]],
    mapping: dict[str, str],
) -> list[dict[str, Any]]:
    mode = options.write_mode or contract.default_write_mode
    key = contract.workbook_provides
    entity = contract.write_mode_entity or contract.writes[0]
    if mode == "UPDATE" or (
        mode == "UPSERT" and (key is None or key.namespaced or key.entity != entity)
    ):
        return []
    table = MODELS.get(entity)
    if table is None:
        return []
    required = {
        f.name
        for f in contract.fields
        if f.name in table.c and requires_value_on_create(table.c[f.name])
    }
    incomplete = [
        (locator, row) for locator, row in rows if any(row.get(f) is None for f in required)
    ]
    if not incomplete:
        return []
    if mode == "UPSERT" and key is not None:
        if connection is None:
            return []
        references = {ref.entity: ref for ref in REFERENCES}
        code_maps = []
        for field, catalog in key.fields:
            values = {row[field] for _, row in incomplete if row.get(field)}
            code_maps.append(
                resolve_codes(connection, MODELS[catalog], references[catalog], values)
            )

        def identity(row: dict[str, Any]) -> tuple[str, ...]:
            return tuple(
                matches[0] if len(matches := codes.get(row.get(field), ())) == 1 else ""
                for (field, _), codes in zip(key.fields, code_maps, strict=True)
            )

        keyed = [(locator, row, identity(row)) for locator, row in incomplete]
        existing = existing_compound_keys(
            connection, key, None, {parts for _, _, parts in keyed if all(parts)}
        )
        incomplete = [(locator, row) for locator, row, parts in keyed if parts not in existing]
    return [
        issue("IMPORT_VALUE_REQUIRED", field, locator=locator, column=mapping.get(field))
        for locator, row in incomplete
        for field in sorted(required)
        if row.get(field) is None
    ]
