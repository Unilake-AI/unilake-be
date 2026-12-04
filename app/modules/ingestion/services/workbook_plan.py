"""Discover workbook work without assigning business meaning from worksheet titles."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import CONTRACTS, ImportOptions
from app.modules.ingestion.mapping_engine import layout_key, resolve, selected_configuration
from app.modules.ingestion.reference_lookup import reference_fields
from app.modules.ingestion.services.dataset_policy import workflow_target_available
from app.modules.ingestion.services.input_validator import InputValidationError, check_excel_size
from app.modules.ingestion.services.upload_layout import read_upload_layout, sheet_layout

if TYPE_CHECKING:
    from typing import BinaryIO

    from app.modules.ingestion.business_imports import ImportContract

MAX_SHEETS = 50


class WorkbookSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sheet: str = Field(min_length=1, max_length=200)
    dataset_id: int = Field(gt=0)
    import_type: str = Field(min_length=1, max_length=100)
    write_mode: Literal["INSERT", "UPDATE", "UPSERT"] | None = None


def invalid_workbook_plan(message: str) -> AppException:
    return AppException(message, code="IMPORT_WORKBOOK_PLAN_INVALID", status_code=422)


def workbook_sheets(stream: BinaryIO, parser: dict[str, Any]) -> dict[str, list[str]]:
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
            headers = {}
            for sheet in workbook.worksheets:
                check_budget()
                if sheet.sheet_state != "visible":
                    headers[sheet.title] = []
                    continue
                try:
                    columns, sample, _ = sheet_layout(sheet, parser, check_budget)
                except AppException as exc:
                    if exc.code != "UPLOAD_HEADER_CELL_INVALID":
                        raise
                    columns, sample = [], []
                keys = layout_key(columns)
                headers[sheet.title] = (
                    columns if sample and keys and all(keys) and len(set(keys)) == len(keys) else []
                )
            return headers
    except (BadZipFile, InputValidationError, InvalidFileException, OSError, ParseError):
        raise invalid_workbook_plan("Không đọc được cấu trúc workbook.") from None


def recognized_contracts(
    columns: list[str],
    contracts: list[ImportContract],
    revisions: dict[str, dict[str, Any]],
    destination_revisions: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[list[ImportContract], list[ImportContract]]:
    matched, unsupported = [], []
    if not columns:
        return matched, unsupported
    for contract in contracts:
        options = ImportOptions(import_type=contract.name, unmapped_policy="bronze")
        configurations = [revisions.get(contract.name)]
        if destination_revisions:
            configurations.extend(destination_revisions.get(contract.name, []))
        # Similarity only suggests mappings. It never identifies a worksheet's workflow.
        if any(
            set(contract.anchors)
            <= resolve(
                contract, columns, options, selected_configuration(revision, columns)
            ).mapping.keys()
            for revision in configurations
        ):
            target = (
                matched if contract.enabled and workflow_target_available(contract) else unsupported
            )
            target.append(contract)
    return matched, unsupported


def discover_workbook(
    stream: BinaryIO,
    parser: dict[str, Any],
    contracts: list[ImportContract],
    revisions: dict[str, dict[str, Any]],
    destination_revisions: dict[str, list[dict[str, Any]]] | None = None,
    source_type: str = "EXCEL",
    blocked_contracts: list[ImportContract] | None = None,
) -> dict[str, Any]:
    sheets = []
    headers = (
        workbook_sheets(stream, parser)
        if source_type == "EXCEL"
        else {"CSV": read_upload_layout(stream, source_type, parser).columns}
    )
    for name, columns in headers.items():
        matches, unsupported = recognized_contracts(
            columns, contracts, revisions, destination_revisions
        )
        matched_names = {contract.name for contract in matches}
        matches = [
            contract
            for contract in matches
            if matched_names.isdisjoint(contract.workbook_superseded_by)
        ]
        foreign, _ = (
            recognized_contracts(columns, blocked_contracts, {})
            if blocked_contracts and not matches and not unsupported
            else ([], [])
        )
        sheets.append(
            {
                "name": name,
                "status": "recognized"
                if len(matches) == 1
                else "confirm"
                if matches
                else "forbidden_domain"
                if foreign
                else "unsupported",
                "candidates": [c.name for c in matches],
                "unsupported_workflows": [c.name for c in unsupported],
            }
        )
    workflows = {item["candidates"][0] for item in sheets if item["status"] == "recognized"}
    unresolved = any(item["status"] == "confirm" for item in sheets)
    if len(sheets) == 1:
        kind = "single"
    elif len(workflows) > 1 or (
        workflows and any(s["status"] == "forbidden_domain" for s in sheets)
    ):
        kind = "mixed"
    elif workflows and not unresolved:
        kind = "same"
    else:
        kind = "needs_review"
    groups: list[list[str]] = []
    if kind == "same":
        workflow = next(iter(workflows))
        recognized = [item["name"] for item in sheets if item["status"] == "recognized"]
        if len(recognized) > 1:
            layout = read_upload_layout(
                stream,
                "EXCEL",
                {**parser, "sheet_name": None, "sheet_names": recognized},
                contract=CONTRACTS[workflow],
                import_options=ImportOptions(import_type=workflow, unmapped_policy="bronze"),
                mapping_revision=revisions.get(workflow),
                allow_partial_groups=True,
            )
            groups = layout.sheet_groups

    if source_type == "CSV":
        return {"kind": kind, "sheets": sheets, "groups": [], "legacy_relational": False}

    # Compatibility for relational extracts with workbook-local IDs. Normal
    # Excel imports always use the generic classifier and original workbook.
    from app.modules.ingestion.services.academic_workbook import CATALOGS, REFERENCES, STEPS

    source_headers = {name: set(layout_key(columns)) for name, columns in headers.items()}
    relational_steps = {
        item["name"]
        for item in sheets
        if item["status"] == "unsupported"
        and any(
            set(layout_key(list(signature))) <= source_headers[item["name"]]
            for _, signature in STEPS.values()
        )
    }
    catalog_signatures = [[id_field, code] for _, id_field, code in REFERENCES.values()] + [
        [spec.id_field, spec.key] for spec in CATALOGS.values()
    ]
    legacy_relational = (
        bool(relational_steps)
        and any(c.domain == "academic" for c in contracts)
        and parser["header_row"] == 1
        and parser["skip_rows"] == 0
        and all(
            item["status"] == "unsupported"
            or any(
                set(layout_key(signature)) <= source_headers[item["name"]]
                for signature in catalog_signatures
            )
            or any(
                set(layout_key(list(signature))) <= source_headers[item["name"]]
                for _, signature in STEPS.values()
            )
            for item in sheets
        )
    )
    return {
        "kind": kind,
        "sheets": sheets,
        "groups": groups,
        "legacy_relational": legacy_relational,
    }


def prioritize_workbook_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order by actual reference providers plus dependencies between state transitions."""
    waiting = list(steps)
    ordered = []
    while waiting:
        for step in waiting:
            contract = CONTRACTS[step["import_type"]]
            requires = {
                ref.entity for ref in reference_fields(contract, include_compound=True).values()
            }
            requires.update(set(contract.lookups) - set(contract.writes))
            # Checking existing admissions while editing a method does not create
            # a prerequisite on importing new applications from this workbook.
            requires.difference_update(contract.workbook_reference_exclusions)
            blocked = any(
                previous is not step
                and (
                    requires.intersection(CONTRACTS[previous["import_type"]].writes)
                    or previous["import_type"] in contract.workbook_after
                )
                for previous in waiting
            )
            if not blocked:
                ordered.append(step)
                waiting.remove(step)
                break
        else:
            raise invalid_workbook_plan(
                "Các công việc đã chọn có phụ thuộc vòng. Hãy chọn kế hoạch khác."
            )
    return ordered


def build_workbook_steps(
    stream: BinaryIO,
    parser: dict[str, Any],
    selections: list[WorkbookSelection],
    revisions: dict[tuple[int, str], dict[str, Any]],
    *,
    use_default_order: bool = True,
) -> list[dict[str, Any]]:
    headers = workbook_sheets(stream, parser)
    if not selections or len({item.sheet for item in selections}) != len(selections):
        raise invalid_workbook_plan("Mỗi sheet chỉ được chọn một lần.")
    assignments: dict[tuple[int, str, str | None], list[str]] = defaultdict(list)
    for item in selections:
        key = (item.dataset_id, item.import_type)
        contract = CONTRACTS[item.import_type]
        matches, _ = recognized_contracts(
            headers.get(item.sheet, []),
            [contract],
            {
                item.import_type: revisions[key],
            }
            if key in revisions
            else {},
        )
        if not matches:
            raise invalid_workbook_plan(
                f"Sheet {item.sheet} chưa ánh xạ được vào công việc đã chọn."
            )
        mode = item.write_mode or contract.default_write_mode
        if mode not in contract.allowed_write_modes:
            raise invalid_workbook_plan(f"Công việc {contract.label} không hỗ trợ chế độ {mode}.")
        assignments[(*key, mode)].append(item.sheet)

    steps = []
    deadline = monotonic() + settings.upload_timeout_seconds
    for key, names in assignments.items():
        dataset_id, workflow, mode = key
        revision = revisions.get((dataset_id, workflow))
        contract = CONTRACTS[workflow]
        options = ImportOptions(import_type=workflow, unmapped_policy="bronze")
        pending = list(names)
        while pending:
            if monotonic() > deadline:
                raise AppException(
                    "Tệp vượt thời gian lập kế hoạch.",
                    code="RESOURCE_LIMIT_EXCEEDED",
                    status_code=422,
                )
            selected = pending[:1]
            if len(pending) > 1:
                layout = read_upload_layout(
                    stream,
                    "EXCEL",
                    {**parser, "sheet_name": None, "sheet_names": pending},
                    contract=contract,
                    import_options=options,
                    mapping_revision=revision,
                    discover_groups=False,
                    allow_partial_groups=True,
                )
                selected = next(
                    (group for group in layout.sheet_groups if pending[0] in group), selected
                )
            selector = (
                {"sheet_names": selected} if len(selected) > 1 else {"sheet_name": selected[0]}
            )
            steps.append(
                {
                    "import_type": workflow,
                    "dataset_id": dataset_id,
                    "sheets": selected,
                    "parser_options": {**parser, **selector},
                    "mapping_revision": revision["revision"] if revision else 0,
                    "workbook_step": True,
                    "write_mode": mode,
                }
            )
            pending = [name for name in pending if name not in selected]
    return prioritize_workbook_steps(steps) if use_default_order else steps
