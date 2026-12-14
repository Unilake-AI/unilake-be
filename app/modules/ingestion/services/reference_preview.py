"""Validate references and expose only scoped diagnostics for submitted files."""

from __future__ import annotations

import csv
import unicodedata
from contextlib import closing
from typing import TYPE_CHECKING, Any
from zipfile import BadZipFile

from sqlalchemy import or_, select

from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import (
    ImportContract,
    ImportOptions,
    ImportValidationError,
    issue,
    normalize_row,
    normalize_value,
    value_labels,
)
from app.modules.ingestion.mapping_engine import resolve, selected_configuration
from app.modules.ingestion.reference_lookup import (
    reference_fields,
    reference_workflow_mismatch,
    resolve_codes,
)
from app.modules.ingestion.services.duplicate_keys import DuplicateKeyTracker
from app.modules.ingestion.services.reference_scan import scan_reference_rows
from app.modules.ingestion.services.write_requirements import missing_create_values
from app.repositories.business_identity import IDENTITIES, MODELS, canonical
from app.shared.async_io import run_io

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import BinaryIO

    from sqlalchemy.engine import Connection
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.ingestion.schemas import UploadFileLayout


async def reference_issues(
    db: AsyncSession,
    contract: ImportContract,
    options: ImportOptions,
    layout: UploadFileLayout,
    revision: dict[str, Any] | None,
    *,
    source_system_id: int | None = None,
    mapping: dict[str, str] | None = None,
    on_match: Callable[[str], None] | None = None,
    on_key_match: Callable[[str, str, str, str], None] | None = None,
) -> list[dict[str, Any]]:
    checks_applicant = "admission" in contract.lookups and any(
        field.name == "applicant_code" for field in contract.fields
    )
    if not reference_fields(contract, include_compound=True) and not checks_applicant:
        return []
    return await db.run_sync(
        lambda session: evaluate_reference_sample(
            session.connection(),
            contract,
            options,
            layout,
            revision,
            source_system_id=source_system_id,
            mapping=mapping,
            on_match=on_match,
            on_key_match=on_key_match,
        )
    )


async def scan_import_issues(
    db: AsyncSession,
    contract: ImportContract,
    options: ImportOptions,
    layout: UploadFileLayout,
    revision: dict[str, Any] | None,
    *,
    stream: BinaryIO,
    source_type: str,
    parser: dict[str, Any],
    source_system_id: int | None,
    check_display_bounds: bool = False,
    text_limits: dict[str, int] | None = None,
    on_row: Callable[[dict[str, Any], str], None] | None = None,
    on_record: Callable[[], None] | None = None,
    on_invalid_row: Callable[[dict[str, Any], list[dict[str, Any]], str], None] | None = None,
    on_match: Callable[[str], None] | None = None,
    on_key_match: Callable[[str, str, str, str], None] | None = None,
    on_issue: Callable[[dict[str, Any]], None] | None = None,
    require_layout: bool = False,
) -> list[dict[str, Any]]:
    resolved = resolve(
        contract, layout.columns, options, selected_configuration(revision, layout.columns)
    )
    if require_layout:
        missing = [item for item in resolved.issues if item["code"] == "IMPORT_COLUMN_REQUIRED"]
        if missing:
            return missing
    mismatch = reference_workflow_mismatch(contract, layout.columns, resolved.mapping)
    if mismatch is not None:
        if on_issue is not None:
            on_issue(mismatch)
            return []
        return [mismatch]
    blocked = {item["field"] for item in resolved.issues}
    mapping = {field: column for field, column in resolved.mapping.items() if field not in blocked}
    field_definitions = {field.name: field for field in contract.fields}
    aliases = selected_configuration(revision).get("value_aliases", {})
    dictionaries = {
        field.name: value_labels(field, aliases.get(field.name))
        for field in contract.fields
        if field.accepted_values or field.kind == "boolean"
    }
    columns = set(mapping.values())
    result = []
    duplicates = DuplicateKeyTracker(contract, mapping)
    try:
        with closing(scan_reference_rows(stream, source_type, parser, layout, columns)) as batches:
            while (batch := await run_io(next, batches, None)) is not None:
                normalized_rows = []
                locations = {}
                for raw, (sheet, number) in zip(batch.sample, batch.sample_locations, strict=True):
                    if on_record is not None:
                        on_record()
                    row = dict(zip(batch.columns, raw, strict=False))
                    locator = f"sheet:{sheet}:row:{number}" if sheet else f"line:{number}"
                    try:
                        values = normalize_row(
                            contract,
                            row,
                            mapping,
                            options,
                            locator,
                            dictionaries,
                            require_intake_fields=True,
                            check_display_bounds=check_display_bounds,
                            text_limits=text_limits,
                        )
                    except ImportValidationError as exc:
                        if on_invalid_row is not None:
                            on_invalid_row(row, exc.issues, locator)
                        for item in exc.issues:
                            if item["field"] in blocked:
                                continue
                            definition = field_definitions[item["field"]]
                            value = row.get(item["column"])
                            result.append(
                                {
                                    **item,
                                    "sheet": sheet,
                                    "row_number": number,
                                    **(
                                        {"field_label": definition.aliases[0]}
                                        if definition.aliases
                                        else {}
                                    ),
                                    **(
                                        {
                                            "value": str(value)[:500],
                                            "value_truncated": len(str(value)) > 500,
                                            "value_is_text": isinstance(value, str),
                                        }
                                        if value is not None and not definition.private
                                        else {}
                                    ),
                                }
                            )
                    else:
                        result.extend(duplicates.check(values, locator, sheet, number))
                        normalized_rows.append((locator, values))
                        locations[locator] = {"sheet": sheet, "row_number": number}
                        if on_row is not None:
                            on_row(values, locator)
                key = contract.workbook_provides
                mode = options.write_mode or contract.default_write_mode
                if normalized_rows and mode == "UPSERT" and key is not None and not key.namespaced:
                    missing = await db.run_sync(
                        lambda session, rows=normalized_rows: missing_create_values(
                            session.connection(), contract, options, rows, mapping
                        )
                    )
                else:
                    missing = missing_create_values(
                        None, contract, options, normalized_rows, mapping
                    )
                for item in missing:
                    field = field_definitions[item["field"]]
                    result.append(
                        {
                            **item,
                            **locations[item["locator"]],
                            "field_label": field.aliases[0] if field.aliases else field.name,
                        }
                    )
                batch_issues = await reference_issues(
                    db,
                    contract,
                    options,
                    batch,
                    revision,
                    source_system_id=source_system_id,
                    mapping=mapping,
                    on_match=on_match,
                    on_key_match=on_key_match,
                )
                if on_issue is not None:
                    for item in (*result, *batch_issues):
                        on_issue(item)
                    result.clear()
                else:
                    result.extend(batch_issues)
                    if len(result) >= 200:
                        return result[:200]
    except (csv.Error, BadZipFile, UnicodeError, OSError, KeyError):
        raise AppException(
            "Không đọc được tệp để kiểm tra dữ liệu.",
            code="UPLOAD_FILE_LAYOUT_INVALID",
            status_code=422,
        ) from None
    return result


def evaluate_reference_sample(
    connection: Connection,
    contract: ImportContract,
    options: ImportOptions,
    layout: UploadFileLayout,
    revision: dict[str, Any] | None,
    *,
    source_system_id: int | None = None,
    mapping: dict[str, str] | None = None,
    on_match: Callable[[str], None] | None = None,
    on_key_match: Callable[[str, str, str, str], None] | None = None,
) -> list[dict[str, Any]]:
    if mapping is None:
        mapping = resolve(
            contract, layout.columns, options, selected_configuration(revision, layout.columns)
        ).mapping
    fields = reference_fields(contract, include_compound=True)
    references = {
        name: ref for name, ref in fields.items() if name in mapping or name in options.context
    }
    applicant_lookup = "applicant_code" in mapping and "admission" in contract.lookups
    if not references and not applicant_lookup:
        return []
    rows = [dict(zip(layout.columns, row, strict=False)) for row in layout.sample]
    configured_values = selected_configuration(revision).get("value_aliases", {})

    result = []
    for field in (*references, *(("applicant_code",) if applicant_lookup else ())):
        column = mapping.get(field)

        cells = [row.get(column) if column else None for row in rows]
        observed = [
            value if value is not None and str(value).strip() else options.context.get(field)
            for value in cells
        ]

        def qualification_type(row: dict[str, Any]) -> str | None:
            source = mapping.get("qualification_type")
            value = row.get(source) if source else None
            if not isinstance(value, str) or not value.strip():
                return None
            definition = next(item for item in contract.fields if item.name == "qualification_type")
            try:
                normalized = normalize_value(
                    definition,
                    value,
                    options.date_format,
                    value_labels(definition, configured_values.get(definition.name)),
                )
            except (KeyError, ValueError):
                return value.strip()
            return str(normalized)

        ref = references.get(field)
        catalog = ref.entity if ref else "applicant"
        if catalog == "employee" and "lecturer" in contract.lookups:
            catalog = "lecturer"
        values = {
            unicodedata.normalize("NFC", text.strip())
            for text in observed
            if isinstance(text, str) and text.strip()
        }
        counts: dict[str, int] = {}
        matches: dict[str, tuple[str, ...]] = {}
        candidates: dict[str, list[str]] = {}
        if ref is None:
            known = set()
            if source_system_id is not None and values:
                known = set(
                    connection.execute(
                        select(IDENTITIES.c.source_key).where(
                            IDENTITIES.c.namespace == str(source_system_id),
                            IDENTITIES.c.entity == "applicant",
                            IDENTITIES.c.source_key.in_([canonical([value]) for value in values]),
                        )
                    ).scalars()
                )
            counts = {value: int(canonical([value]) in known) for value in values}
        elif ref.entity == "qualification" and "qualification_type" in mapping:
            table = MODELS[ref.entity]
            for name, kind in connection.execute(
                select(table.c.qualification_name, table.c.qualification_type).where(
                    table.c.qualification_name.in_(values)
                )
            ):
                candidates.setdefault(name, []).append(kind)
        else:
            table = MODELS[ref.entity]
            matches = resolve_codes(
                connection,
                table,
                ref,
                values,
                filters=catalog_filters(catalog, table),
            )
            counts = {value: len(found) for value, found in matches.items()}
        for index, (row, raw) in enumerate(zip(rows, observed, strict=True)):
            if raw is None or not str(raw).strip():
                continue  # Optional blanks are valid; row validation owns required values.
            key = unicodedata.normalize("NFC", raw.strip()) if isinstance(raw, str) else None
            if (
                ref is not None
                and ref.entity == "qualification"
                and "qualification_type" in mapping
            ):
                expected_type = qualification_type(row)
                count = sum(
                    expected_type is None or kind == expected_type
                    for kind in candidates.get(key or "", ())
                )
            else:
                count = counts.get(key or "", 0)
            sheet, number = (
                layout.sample_locations[index]
                if index < len(layout.sample_locations)
                else (layout.sheet_name, index + 2)
            )
            locator = f"sheet:{sheet}:row:{number}" if sheet else f"line:{number}"
            if count == 1:
                if on_match is not None:
                    on_match(catalog)
                if on_key_match is not None and key in matches:
                    on_key_match(catalog, matches[key][0], field, locator)
                continue
            code = (
                "IMPORT_REFERENCE_SAMPLE_AMBIGUOUS"
                if count > 1
                else "IMPORT_REFERENCE_SAMPLE_MISSING"
            )
            result.append(
                issue(
                    code,
                    field,
                    column=column or field,
                    catalog=catalog,
                    sheet=sheet,
                    row_number=number,
                    locator=locator,
                    value=str(raw)[:500],
                    **(
                        {"qualification_type": qualification_type(row)}
                        if on_match is not None
                        and catalog == "qualification"
                        and "qualification_type" in mapping
                        else {}
                    ),
                )
            )
    return result


def catalog_filters(catalog: str, table: Any) -> tuple[Any, ...]:
    if catalog in {"department", "faculty"}:
        return (table.c.status == "ACTIVE",)
    if catalog == "lecturer":
        return (table.c.employee_id.in_(select(MODELS["lecturer"].c.employee_id)),)
    return ()


async def search_reference_catalog(
    db: AsyncSession,
    contract: ImportContract,
    field: str,
    query: str,
    *,
    source_system_id: int,
) -> list[dict[str, str]]:
    term = query.strip()
    if not term:
        return []
    if field == "applicant_code" and "admission" in contract.lookups:
        result = await db.scalar(
            select(IDENTITIES.c.source_key).where(
                IDENTITIES.c.namespace == str(source_system_id),
                IDENTITIES.c.entity == "applicant",
                IDENTITIES.c.source_key == canonical([term]),
            )
        )
        return [{"code": term}] if result else []

    ref = reference_fields(contract, include_compound=True).get(field)
    if ref is None:
        return []
    table = MODELS[ref.entity]
    code = table.c[ref.code]
    catalog = (
        "lecturer" if ref.entity == "employee" and "lecturer" in contract.lookups else ref.entity
    )
    filters = catalog_filters(catalog, table)
    # Personal catalogs expose exact code membership, without enumerating names.
    if catalog in {"employee", "lecturer", "student"}:
        records = await db.scalars(select(code).where(code == term, *filters).limit(1))
        return [{"code": value} for value in records]
    label = table.c[ref.label] if ref.label else code
    candidates = await db.execute(
        select(code, label)
        .where(
            or_(code.icontains(term, autoescape=True), label.icontains(term, autoescape=True)),
            *filters,
        )
        .distinct()
        .order_by(code, label)
        .limit(15)
    )
    return [{"code": key, "name": name} for key, name in candidates]
