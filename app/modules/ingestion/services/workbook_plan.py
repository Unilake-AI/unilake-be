"""Discover workbook work without assigning business meaning from worksheet titles."""

from __future__ import annotations

from collections import defaultdict
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import CONTRACTS, ImportOptions
from app.modules.ingestion.mapping_engine import (
    layout_key,
    resolve,
    selected_configuration,
)
from app.modules.ingestion.reference_lookup import reference_fields
from app.modules.ingestion.services.dataset_policy import workflow_target_available
from app.modules.ingestion.services.upload_layout import read_upload_layout
from app.modules.ingestion.services.workbook_sheets import (
    MAX_SHEETS as MAX_SHEETS,
)
from app.modules.ingestion.services.workbook_sheets import (
    SheetInspection,
    documentation_sheet,
    recognized_contracts,
    require_business_sheet,
    workbook_sheets,
)
from app.modules.ingestion.services.workbook_sheets import (
    invalid_workbook_plan as invalid_workbook_plan,
)
from app.shared.publication_capabilities import enabled_capability

if TYPE_CHECKING:
    from typing import BinaryIO

    from app.modules.ingestion.business_imports import ImportContract


class WorkbookSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sheet: str = Field(min_length=1, max_length=200)
    dataset_id: int = Field(gt=0)
    import_type: str = Field(min_length=1, max_length=100)
    write_mode: Literal["INSERT", "UPDATE", "UPSERT"] | None = None
    quality_review: bool = False


def discover_workbook(
    stream: BinaryIO,
    parser: dict[str, Any],
    contracts: list[ImportContract],
    revisions: dict[str, dict[str, Any]],
    destination_revisions: dict[str, list[dict[str, Any]]] | None = None,
    source_type: str = "EXCEL",
    blocked_contracts: list[ImportContract] | None = None,
    other_contracts: list[ImportContract] | None = None,
    scoped_destination: bool = False,
) -> dict[str, Any]:
    sheets = []
    in_scope = {contract.name for contract in contracts}
    inspections = (
        workbook_sheets(stream, parser)
        if source_type == "EXCEL"
        else {"CSV": SheetInspection(read_upload_layout(stream, source_type, parser).columns, [])}
    )
    for name, inspection in inspections.items():
        reason = inspection.reason
        columns = inspection.columns if reason is None else []
        matches, unsupported = recognized_contracts(
            columns, [*contracts, *(other_contracts or ())], revisions, destination_revisions
        )
        matched_names = {contract.name for contract in matches}
        matches = [
            contract
            for contract in matches
            if matched_names.isdisjoint(contract.workbook_superseded_by)
        ]
        other = [contract for contract in matches if contract.name not in in_scope]
        matches = [contract for contract in matches if contract.name in in_scope]
        unsupported = [contract for contract in unsupported if contract.name in in_scope]
        foreign, _ = (
            recognized_contracts(columns, blocked_contracts, {})
            if blocked_contracts and not matches and not unsupported
            else ([], [])
        )
        mapping_needed = {}
        if scoped_destination and source_type == "EXCEL" and columns and not foreign:
            other_columns = {
                column
                for contract in other
                for column in resolve(
                    contract,
                    columns,
                    ImportOptions(import_type=contract.name, unmapped_policy="bronze"),
                ).mapping.values()
            }
            for contract in matches or contracts:
                if not contract.enabled or not workflow_target_available(contract):
                    continue
                layout = resolve(
                    contract,
                    columns,
                    ImportOptions(import_type=contract.name, unmapped_policy="bronze"),
                    selected_configuration(revisions.get(contract.name), columns),
                )
                mapped = set(layout.mapping.values())
                if contract not in matches and (
                    not mapped or not mapped - other_columns or len(mapped) < 2
                ):
                    continue
                missing = [
                    field
                    for field in dict.fromkeys((*contract.anchors, *contract.required_on_intake))
                    if field not in layout.mapping and field not in dict(contract.fixed_values)
                ]
                issues = [
                    item
                    for item in layout.issues
                    if item["code"] in {"IMPORT_COLUMN_REQUIRED", "IMPORT_MAPPING_AMBIGUOUS"}
                ]
                issues.extend(
                    {"code": "IMPORT_COLUMN_REQUIRED", "field": field}
                    for field in missing
                    if not any(item["field"] == field for item in issues)
                )
                if issues:
                    mapping_needed[contract.name] = issues
        status = "unsupported"
        if mapping_needed and not any(c.name not in mapping_needed for c in matches):
            status, reason = "manual", "needs_mapping"
        elif matches:
            status = "recognized" if len(matches) == 1 else "confirm"
            reason = "multiple_workflows" if len(matches) > 1 else None
        elif foreign:
            status, reason = "forbidden_domain", "forbidden_domain"
        elif other:
            status, reason = "skipped", "incompatible_destination"
        elif reason:
            status = "skipped" if reason != "invalid_header" else "unsupported"
        elif not unsupported and source_type == "EXCEL":
            if documentation_sheet(inspection):
                status, reason = "skipped", "documentation"
            else:
                status, reason = "manual", "unrecognized_layout"
        sheets.append(
            {
                "name": name,
                "status": status,
                **({"reason": reason} if reason else {}),
                "candidates": list(mapping_needed)
                if reason == "needs_mapping"
                else [c.name for c in matches],
                **({"mapping_issues": mapping_needed} if reason == "needs_mapping" else {}),
                "unsupported_workflows": [c.name for c in unsupported],
                # Gợi ý sửa: tệp khớp công việc của bộ dữ liệu khác / thuộc phân hệ khác.
                **(
                    {"matching_workflows": [c.name for c in other]}
                    if reason == "incompatible_destination"
                    else {}
                ),
                **(
                    {"foreign_domains": sorted({c.domain for c in foreign})}
                    if reason == "forbidden_domain"
                    else {}
                ),
            }
        )
    recognized_sheets = [item for item in sheets if item["status"] == "recognized"]
    workflows = {item["candidates"][0] for item in recognized_sheets}
    pending = sum(
        item["status"] in {"confirm", "manual"} or item.get("reason") == "invalid_header"
        for item in sheets
    )
    if source_type == "CSV" or len(recognized_sheets) == 1:
        kind = "single"
    elif len(workflows) > 1:
        kind = "mixed"
    elif workflows:
        kind = "same"
    else:
        kind = "needs_review" if pending else "none"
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

    source_headers = {
        name: set(layout_key(inspection.columns)) for name, inspection in inspections.items()
    }
    relational_steps = {
        item["name"]
        for item in sheets
        if item["status"] in {"unsupported", "manual"}
        and any(
            set(layout_key(list(signature))) <= source_headers[item["name"]]
            for _, signature in STEPS.values()
        )
    }
    catalog_signatures = [[code] for _, code in REFERENCES.values()] + [
        [spec.key, *spec.required] for spec in CATALOGS.values()
    ]
    legacy_relational = (
        bool(relational_steps)
        and any(c.domain == "academic" for c in contracts)
        and parser["header_row"] == 1
        and parser["skip_rows"] == 0
        and all(
            item["status"] in {"unsupported", "manual", "skipped"}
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
        "summary": {
            "recognized": len(recognized_sheets),
            "skipped": len(sheets) - len(recognized_sheets) - pending,
            "requires_confirmation": pending,
        },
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
    allowed_domains: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    headers = workbook_sheets(stream, parser)
    if not selections or len({item.sheet for item in selections}) != len(selections):
        raise invalid_workbook_plan("Mỗi sheet chỉ được chọn một lần.")
    assignments: dict[tuple[int, str, str | None, bool], list[str]] = defaultdict(list)
    for item in selections:
        key = (item.dataset_id, item.import_type)
        contract = CONTRACTS[item.import_type]
        inspection = headers.get(item.sheet)
        require_business_sheet(inspection, item.sheet, allowed_domains)
        assert inspection is not None
        matches, _ = recognized_contracts(
            inspection.columns,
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
        if item.quality_review and not (
            settings.workbook_key_proof_enabled
            and enabled_capability(item.import_type, item.dataset_id)
        ):
            raise invalid_workbook_plan("Sheet chưa được bật kiểm tra chất lượng workbook.")
        assignments[(*key, mode, item.quality_review)].append(item.sheet)

    steps = []
    deadline = monotonic() + settings.upload_timeout_seconds
    for key, names in assignments.items():
        dataset_id, workflow, mode, quality_review = key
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
            if len(pending) > 1 and not quality_review:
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
                    **({"quality_review": True} if quality_review else {}),
                }
            )
            pending = [name for name in pending if name not in selected]
    return prioritize_workbook_steps(steps) if use_default_order else steps
