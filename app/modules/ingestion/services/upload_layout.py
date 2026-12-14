"""Read headers and a bounded structural sample using ingestion parser settings."""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from contextlib import closing
from datetime import date
from io import TextIOWrapper
from itertools import islice
from time import monotonic
from typing import TYPE_CHECKING, Any
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import (
    ImportContract,
    ImportOptions,
    ImportValidationError,
    normalize_row,
    value_labels,
)
from app.modules.ingestion.mapping_engine import layout_key, normalized_name, resolve
from app.modules.ingestion.readers.excel_reader import excel_column_names
from app.modules.ingestion.schemas import UploadFileLayout
from app.modules.ingestion.services.input_validator import (
    InputValidationError,
    check_excel_size,
    csv_records,
)
from app.modules.ingestion.services.mapping_configuration import selected_configuration
from app.modules.ingestion.validation import CSVOptions

if TYPE_CHECKING:
    from typing import BinaryIO


def read_upload_layout(
    stream: BinaryIO,
    source_type: str,
    options: dict[str, Any],
    *,
    contract: ImportContract | None = None,
    import_options: ImportOptions | None = None,
    mapping_revision: dict[str, Any] | None = None,
    discover_groups: bool = True,
    allow_partial_groups: bool = False,
) -> UploadFileLayout:
    size = stream.seek(0, 2)
    stream.seek(0)
    if size > settings.upload_max_bytes:
        raise AppException(
            "File vượt dung lượng cho phép", code="UPLOAD_TOO_LARGE", status_code=413
        )
    if not size:
        raise AppException("File không có nội dung", code="UPLOAD_EMPTY", status_code=422)

    deadline = monotonic() + settings.upload_timeout_seconds

    def check_budget() -> None:
        if monotonic() > deadline:
            raise InputValidationError("IN-COM-005", "RESOURCE_LIMIT_EXCEEDED")

    sheet_names: list[str] = []
    sheet_name = None
    sample: list[tuple[Any, ...]] = []
    locations: list[tuple[str | None, int]] = []
    accepted_group: list[str] = []
    aligned_columns: dict[str, list[str]] = {}
    try:
        if source_type == "CSV":
            parser = CSVOptions.model_validate({"kind": "CSV", **options})
            text = TextIOWrapper(stream, encoding=parser.encoding, newline="")
            try:
                rows = csv_records(text, parser, check_budget)
                columns = next(rows, [])
                if contract:
                    for row in islice(rows, 20):
                        locations.append((None, rows.line_num))
                        sample.append(tuple(row))
            finally:
                text.detach()
            if columns:
                columns[0] = columns[0].removeprefix("\ufeff")
        else:
            check_excel_size(stream, settings.upload_max_expanded_bytes)
            workbook = load_workbook(stream, read_only=True, data_only=False)
            try:
                sheet_names = [sheet.title for sheet in workbook.worksheets]
                sheet_name = options["sheet_name"]
                selected = options.get("sheet_names") or []
                if selected or (
                    discover_groups
                    and contract
                    and import_options
                    and sheet_name is None
                    and len(sheet_names) > 1
                ):
                    if not contract or not import_options:
                        raise incompatible_sheets()
                    groups: dict[tuple[str, ...], list[str]] = defaultdict(list)
                    layouts = {}
                    for name in (
                        selected
                        or [
                            sheet.title
                            for sheet in workbook.worksheets
                            if sheet.sheet_state == "visible"
                        ][:50]
                    ):
                        if name not in sheet_names:
                            raise incompatible_sheets()
                        try:
                            columns, sample, locations = sheet_layout(
                                workbook[name], options, check_budget
                            )
                        except AppException:
                            if selected:
                                raise
                            continue
                        keys = tuple(layout_key(columns))
                        if not keys or not all(keys) or len(set(keys)) != len(keys) or not sample:
                            continue
                        by_key = {normalized_name(c): c for c in columns}
                        local = import_options.model_copy(
                            update={
                                "field_mapping": {
                                    field: by_key.get(normalized_name(column), column)
                                    for field, column in import_options.field_mapping.items()
                                    if not selected
                                    or name == selected[0]
                                    or normalized_name(column) in by_key
                                },
                                "ignored_columns": [
                                    by_key.get(normalized_name(column), column)
                                    for column in import_options.ignored_columns
                                    if not selected
                                    or name == selected[0]
                                    or normalized_name(column) in by_key
                                ],
                            }
                        )
                        configuration = selected_configuration(mapping_revision, columns)
                        layout = resolve(contract, columns, local, configuration)
                        if layout.issues:
                            continue
                        dictionaries = {
                            field.name: value_labels(
                                field, configuration.get("value_aliases", {}).get(field.name)
                            )
                            for field in contract.fields
                            if field.accepted_values or field.kind == "boolean"
                        }
                        compatible = True
                        for row in sample:
                            try:
                                normalize_row(
                                    contract,
                                    dict(zip(columns, row, strict=False)),
                                    layout.mapping,
                                    local,
                                    name,
                                    dictionaries,
                                )
                            except ImportValidationError as exc:
                                # Report invalid enum labels separately in full-file preflight.
                                invalid_labels = {
                                    item["field"]
                                    for item in exc.issues
                                    if item["code"] == "IMPORT_VALUE_INVALID"
                                    and item["field"] in dictionaries
                                    and item["field"] not in local.context
                                }
                                if any(
                                    item["code"]
                                    not in {
                                        "IMPORT_VALUE_REQUIRED",
                                        "IMPORT_FIXED_VALUE_CONFLICT",
                                        "IMPORT_FACULTY_SYSTEM_CODE",
                                    }
                                    and (
                                        item["field"] not in invalid_labels
                                        or item["code"] != "IMPORT_VALUE_INVALID"
                                    )
                                    for item in exc.issues
                                ):
                                    compatible = False
                                    break
                        if not compatible:
                            continue
                        targets = {
                            column: "field:" + field for field, column in layout.mapping.items()
                        }
                        extensions = set(layout.extensions)
                        semantic_keys = {
                            column: targets.get(column)
                            or ("extension:" if column in extensions else "bronze:")
                            + normalized_name(column)
                            for column in columns
                        }
                        groups[tuple(sorted(semantic_keys.values()))].append(name)
                        layouts[name] = (columns, sample, semantic_keys, locations)
                    if selected and not allow_partial_groups:
                        if not any(group == selected for group in groups.values()):
                            raise incompatible_sheets()
                        columns, sample, primary_keys, _ = layouts[selected[0]]
                        for name in selected:
                            by_semantic_key = {
                                key: column for column, key in layouts[name][2].items()
                            }
                            aligned_columns[name] = [
                                by_semantic_key[primary_keys[column]] for column in columns
                            ]
                        group_sample = []
                        locations = []
                        for name in selected:
                            headers, rows, _, row_locations = layouts[name]
                            locations.extend(row_locations)
                            positions = [headers.index(column) for column in aligned_columns[name]]
                            group_sample.extend(
                                tuple(row[pos] if pos < len(row) else None for pos in positions)
                                for row in rows
                            )
                        sample = group_sample
                        accepted_group = selected
                    else:
                        return UploadFileLayout(
                            columns=[],
                            sheet_names=sheet_names,
                            sheet_name=None,
                            sheet_groups=[group for group in groups.values() if len(group) > 1],
                        )
                else:
                    if discover_groups and sheet_name is None and len(sheet_names) > 1:
                        return UploadFileLayout(
                            columns=[], sheet_names=sheet_names, sheet_name=None
                        )
                    if sheet_name is None and sheet_names:
                        sheet_name = sheet_names[0]
                    if sheet_name not in sheet_names:
                        raise AppException(
                            "Không tìm thấy sheet cần đọc", code="SHEET_NOT_FOUND", status_code=422
                        )
                    columns, sample, locations = sheet_layout(
                        workbook[sheet_name], options, check_budget
                    )
            finally:
                workbook.close()
        check_budget()
    except InputValidationError as exc:
        raise AppException("Tệp vượt giới hạn kiểm tra", code=exc.code, status_code=413) from None
    except (BadZipFile, InvalidFileException, ParseError, ValueError, KeyError, csv.Error, OSError):
        raise AppException(
            "Không đọc được tệp với cách đọc đã chọn",
            code="UPLOAD_FILE_LAYOUT_INVALID",
            status_code=422,
        ) from None

    if not columns or any(not name.strip() for name in columns):
        raise AppException(
            "Dòng tiêu đề trống hoặc có cột chưa đặt tên", code="HEADER_EMPTY", status_code=422
        )
    if len(set(columns)) != len(columns):
        raise AppException(
            "Dòng tiêu đề có tên cột trùng nhau", code="HEADER_DUPLICATE", status_code=422
        )
    if len(columns) > settings.upload_max_columns or any(
        len(name) > settings.upload_max_cell_chars for name in columns
    ):
        raise AppException(
            "Dòng tiêu đề vượt giới hạn kiểm tra", code="RESOURCE_LIMIT_EXCEEDED", status_code=413
        )
    details: dict[str, Any] = (
        {
            "column_kinds": column_kinds(columns, sample),
            "sample": sample,
            "sample_locations": locations,
        }
        if contract
        else {}
    )
    if accepted_group:
        details["sheet_groups"] = [accepted_group]
        details["sheet_layouts"] = aligned_columns
    return UploadFileLayout(
        columns=columns, sheet_names=sheet_names, sheet_name=sheet_name, **details
    )


def incompatible_sheets() -> AppException:
    return AppException(
        "Các sheet không cùng cấu trúc hoặc không phù hợp với công việc đã chọn.",
        code="IMPORT_SHEET_LAYOUT_MISMATCH",
        status_code=422,
    )


def has_sheet_values(row: tuple[Any, ...]) -> bool:
    return any(value is not None and (not isinstance(value, str) or value.strip()) for value in row)


def sheet_layout(
    sheet: Any, options: dict[str, Any], check_budget: Any
) -> tuple[list[str], list[tuple[Any, ...]], list[tuple[str | None, int]]]:
    sheet.reset_dimensions()
    sample = []
    locations = []
    with closing(sheet.iter_rows()) as rows:
        for _ in range(options["skip_rows"] + options["header_row"] - 1):
            if next(rows, None) is None:
                break
            check_budget()
        cells = next(rows, ())
        if any(cell.data_type in {"f", "e"} for cell in cells):
            raise AppException(
                "Dòng tiêu đề có ô công thức hoặc ô lỗi",
                code="UPLOAD_HEADER_CELL_INVALID",
                status_code=422,
            )
        columns = excel_column_names(tuple(cell.value for cell in cells))
        first_row = options["skip_rows"] + options["header_row"] + 1
        for number, row in enumerate(rows, first_row):
            check_budget()
            values = tuple(cell.value for cell in row)
            if has_sheet_values(values):
                sample.append(values)
                locations.append((sheet.title, number))
                if len(sample) == 20:
                    break
    return columns, sample, locations


def column_kinds(columns: list[str], sample: list[tuple[Any, ...]]) -> dict[str, str]:
    def kind(value: Any) -> str:
        if isinstance(value, bool):
            return "boolean"
        if isinstance(value, int):
            return "integer"
        if isinstance(value, float):
            return "decimal"
        if isinstance(value, str):
            value = value.strip()
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}/[0-9]{2}/[0-9]{4}", value):
                return "date"
            if re.fullmatch(r"[\w.-]+", value) and any(char.isdigit() for char in value):
                return "identifier"
        return "date" if isinstance(value, date) else "string"

    observed: dict[str, set[str]] = defaultdict(set)
    for row in sample:
        for name, value in zip(columns, row, strict=False):
            if value is not None and value != "":
                observed[name].add(kind(value))
    return {
        name: "string" if kinds == {"string", "identifier"} else next(iter(kinds))
        for name, kinds in observed.items()
        if len(kinds) == 1 or kinds == {"string", "identifier"}
    }
