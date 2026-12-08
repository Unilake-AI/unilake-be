"""Inspect sheets in an immutable workbook before discovery or upload."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING, Any
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import CONTRACTS, ImportOptions
from app.modules.ingestion.mapping_engine import (
    layout_key,
    normalized_name,
    resolve,
    selected_configuration,
)
from app.modules.ingestion.readers.excel_reader import excel_column_names
from app.modules.ingestion.reference_lookup import reference_workflow_mismatch
from app.modules.ingestion.services.dataset_policy import workflow_target_available
from app.modules.ingestion.services.input_validator import InputValidationError, check_excel_size
from app.modules.ingestion.services.upload_layout import has_sheet_values

if TYPE_CHECKING:
    from typing import BinaryIO

    from app.modules.ingestion.business_imports import ImportContract

MAX_SHEETS = 50


@dataclass
class SheetInspection:
    columns: list[str]
    sample: list[tuple[Any, ...]]
    reason: str | None = None


def inspect_sheet(sheet: Any, header_line: int, check_budget: Any) -> SheetInspection:
    if sheet.sheet_state != "visible":
        return SheetInspection([], [], "hidden")
    sheet.reset_dimensions()
    columns: list[str] = []
    sample = []
    has_content = False
    invalid = False
    with closing(sheet.iter_rows()) as rows:
        for number, row in enumerate(rows, 1):
            check_budget()
            values = tuple(cell.value for cell in row)
            populated = has_sheet_values(values)
            has_content |= populated
            if number == header_line:
                columns = excel_column_names(values)
                keys = layout_key(columns)
                invalid = any(cell.data_type in {"f", "e"} for cell in row) or (
                    bool(keys) and (not all(keys) or len(keys) != len(set(keys)))
                )
            elif number > header_line and populated:
                sample.append(values)
                if len(sample) == 20:
                    break
    if not has_content:
        return SheetInspection([], [], "empty")
    if not sample:
        return SheetInspection(columns, [], "no_data")
    if not columns or invalid:
        return SheetInspection(columns, sample, "invalid_header")
    return SheetInspection(columns, sample)


def documentation_sheet(sheet: SheetInspection) -> bool:
    # Unstructured prose, or compact tables whose columns describe the workbook itself.
    labels = {normalized_name(column) for column in sheet.columns}
    metadata = {
        normalized_name(label)
        for label in (
            "Nội dung",
            "Ghi chú",
            "Hướng dẫn",
            "Mô tả",
            "Chỉ tiêu",
            "Tổng số",
            "Tổng cộng",
            "Số lượng",
            "Section",
            "Instructions",
            "Notes",
            "Summary",
            "Total",
        )
    }
    if labels and labels <= metadata:
        return True
    return len(sheet.columns) == 1 and all(
        isinstance(row[0], str) and len(row[0].split()) >= 4 for row in sheet.sample
    )


def invalid_workbook_plan(message: str) -> AppException:
    return AppException(message, code="IMPORT_WORKBOOK_PLAN_INVALID", status_code=422)


def require_business_sheet(
    inspection: SheetInspection | None, name: str, allowed_domains: frozenset[str] | None
) -> None:
    if inspection is None or inspection.reason is not None:
        raise invalid_workbook_plan(f"Sheet {name} không có bảng dữ liệu có thể nạp.")
    matches, unsupported = recognized_contracts(inspection.columns, list(CONTRACTS.values()), {})
    known = [*matches, *unsupported]
    if not known and documentation_sheet(inspection):
        raise invalid_workbook_plan(f"Sheet {name} là hướng dẫn, ghi chú hoặc tổng hợp.")
    if (
        allowed_domains is not None
        and known
        and all(contract.domain not in allowed_domains for contract in known)
    ):
        raise AppException(
            "Sheet thuộc lĩnh vực ngoài quyền nạp.",
            code="UPLOAD_DOMAIN_FORBIDDEN",
            status_code=403,
        )


def validate_upload_sheets(
    stream: BinaryIO,
    parser: dict[str, Any],
    contract: ImportContract,
    options: ImportOptions,
    revision: dict[str, Any] | None,
    allowed_domains: frozenset[str] | None,
) -> str | None:
    inspections = workbook_sheets(stream, parser)
    selected = parser.get("sheet_names") or (
        [parser["sheet_name"]] if parser.get("sheet_name") else []
    )
    if selected:
        for name in selected:
            require_business_sheet(inspections.get(name), name, allowed_domains)
        return None
    if len(inspections) == 1:
        name, inspection = next(iter(inspections.items()))
        require_business_sheet(inspection, name, allowed_domains)
        return name
    candidates = []
    for name, inspection in inspections.items():
        if inspection.reason is not None:
            continue
        layout = resolve(
            contract,
            inspection.columns,
            options,
            selected_configuration(revision, inspection.columns),
        )
        if not layout.issues:
            require_business_sheet(inspection, name, allowed_domains)
            candidates.append(name)
    if len(candidates) != 1:
        raise invalid_workbook_plan("Hãy chọn các sheet nghiệp vụ cần nạp.")
    return candidates[0]


def workbook_sheets(stream: BinaryIO, parser: dict[str, Any]) -> dict[str, SheetInspection]:
    size = stream.seek(0, 2)
    stream.seek(0)
    if not 0 < size <= settings.upload_max_bytes:
        raise invalid_workbook_plan("Tệp rỗng hoặc vượt dung lượng cho phép.")
    deadline = monotonic() + settings.upload_timeout_seconds

    def check_budget() -> None:
        if monotonic() > deadline:
            raise AppException(
                "Tệp vượt thời gian kiểm tra.", code="RESOURCE_LIMIT_EXCEEDED", status_code=422
            )

    try:
        check_excel_size(stream, settings.upload_max_expanded_bytes)
        with closing(load_workbook(stream, read_only=True, data_only=False)) as workbook:
            if len(workbook.worksheets) > MAX_SHEETS:
                raise invalid_workbook_plan(f"Tệp có quá {MAX_SHEETS} sheet.")
            header_line = parser["skip_rows"] + parser["header_row"]
            return {
                sheet.title: inspect_sheet(sheet, header_line, check_budget)
                for sheet in workbook.worksheets
            }
    except (BadZipFile, InputValidationError, InvalidFileException, OSError, ParseError):
        raise invalid_workbook_plan("Không đọc được cấu trúc workbook.") from None


def recognized_contracts(
    columns: list[str],
    contracts: list[ImportContract],
    revisions: dict[str, dict[str, Any]],
    destination_revisions: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[list[ImportContract], list[ImportContract]]:
    matched, unsupported = [], []
    evidence = {}
    if not columns:
        return matched, unsupported
    for contract in contracts:
        options = ImportOptions(import_type=contract.name, unmapped_policy="bronze")
        configurations = [revisions.get(contract.name)]
        if destination_revisions:
            configurations.extend(destination_revisions.get(contract.name, []))
        # Similarity only suggests mappings. It never identifies a worksheet's workflow.
        layouts = [
            resolve(contract, columns, options, selected_configuration(revision, columns))
            for revision in configurations
        ]
        anchored = [
            layout for layout in layouts if set(contract.sheet_signature) <= layout.mapping.keys()
        ]
        if not anchored:
            continue
        if contract.enabled and workflow_target_available(contract):
            matched.append(contract)
            evidence[contract.name] = anchored
        else:
            unsupported.append(contract)

    if len(matched) < 2:
        return matched, unsupported

    complete = {
        contract.name: [
            layout
            for layout in evidence[contract.name]
            if set(contract.required_on_intake)
            <= layout.mapping.keys() | dict(contract.fixed_values)
        ]
        for contract in matched
    }
    strong_columns: dict[str, list[set[str]]] = defaultdict(list)
    for contract in matched:
        for layout in complete[contract.name]:
            if not layout.issues and layout.mapping.keys() - set(contract.anchors):
                strong_columns[contract.domain].append(set(layout.mapping.values()))

    # Keep incomplete workflows visible if their own data columns supply independent evidence.
    eligible = [
        contract
        for contract in matched
        if complete[contract.name]
        or not all(
            any(
                {
                    column
                    for field, column in layout.mapping.items()
                    if field not in contract.anchors
                }
                <= columns
                for columns in strong_columns[contract.domain]
            )
            for layout in evidence[contract.name]
        )
    ]
    names = {contract.name for contract in eligible}
    return [
        contract
        for contract in eligible
        if not all(
            (mismatch := reference_workflow_mismatch(contract, columns, layout.mapping))
            and mismatch["suggested_workflow"] in names
            for layout in (complete[contract.name] or evidence[contract.name])
        )
    ], unsupported
