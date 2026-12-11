"""Find missing writable values before business publication."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select, tuple_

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
    if mode == "UPDATE":
        return []
    table = MODELS.get(entity)
    if table is None:
        return []
    defaults = dict(contract.approved_defaults) | dict(contract.fixed_values)
    required = (
        {
            f.name
            for f in contract.fields
            if f.name in table.c and requires_value_on_create(table.c[f.name])
        }
        | set(contract.required_on_create)
    ) - defaults.keys()
    if not required:
        return []
    incomplete = [
        (locator, row) for locator, row in rows if any(row.get(f) is None for f in required)
    ]
    if not incomplete:
        return []
    if mode == "UPSERT":
        if connection is None:
            return []
        if key is not None and not key.namespaced and key.entity == entity:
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
        elif all(anchor in table.c for anchor in contract.anchors):
            if len(contract.anchors) == 1:
                anchor = contract.anchors[0]
                values = {row[anchor] for _, row in incomplete if row.get(anchor) is not None}
                existing_single = (
                    set(
                        connection.execute(
                            select(table.c[anchor]).where(table.c[anchor].in_(values))
                        ).scalars()
                    )
                    if values
                    else set()
                )
                incomplete = [
                    (locator, row)
                    for locator, row in incomplete
                    if row.get(anchor) not in existing_single
                ]
            else:
                tuples = {
                    tuple(row.get(anchor) for anchor in contract.anchors)
                    for _, row in incomplete
                    if all(row.get(anchor) is not None for anchor in contract.anchors)
                }
                existing_multi = (
                    set(
                        connection.execute(
                            select(*(table.c[a] for a in contract.anchors)).where(
                                tuple_(*(table.c[a] for a in contract.anchors)).in_(tuples)
                            )
                        ).all()
                    )
                    if tuples
                    else set()
                )
                incomplete = [
                    (locator, row)
                    for locator, row in incomplete
                    if tuple(row.get(a) for a in contract.anchors) not in existing_multi
                ]
        else:
            return []
    labels = {f.name: f.business_label for f in contract.fields}
    return [
        issue(
            "IMPORT_VALUE_REQUIRED",
            field,
            locator=locator,
            column=mapping.get(field),
            suggestion=f"Bổ sung giá trị cho '{labels.get(field, field)}' khi tạo mới bản ghi.",
        )
        for locator, row in incomplete
        for field in sorted(required)
        if row.get(field) is None
    ]
