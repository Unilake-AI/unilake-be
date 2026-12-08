"""Resolve business reference labels through allow-listed catalog columns."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import islice
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from app.modules.ingestion.business_imports import CONTRACTS, ImportOptions, issue
from app.modules.ingestion.mapping_engine import resolve

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from app.modules.ingestion.business_imports import ImportContract


@dataclass(frozen=True)
class Reference:
    entity: str
    code: str
    label: str | None
    fields: tuple[str, ...]


REFERENCES = (
    Reference("department", "department_code", "department_name", ("department_code",)),
    Reference("faculty", "faculty_code", "faculty_name", ("faculty_code",)),
    Reference("major", "major_code", "major_name", ("major_code",)),
    Reference("position", "position_code", "position_name", ("position_code",)),
    Reference("program", "program_code", "program_name", ("program_code",)),
    Reference("course", "course_code", "course_name", ("course_code", "prerequisite_course_code")),
    Reference("employee", "employee_code", "full_name", ("employee_code", "advisor_employee_code")),
    Reference("student", "student_code", "full_name", ("student_code",)),
    Reference("admission_method", "method_code", "method_name", ("method_code",)),
    Reference("admission_year", "year_label", None, ("year_label",)),
    Reference("class", "class_code", None, ("class_code",)),
    Reference("cohort_class", "cohort_code", "cohort_name", ("cohort_code",)),
    Reference("semester", "semester_code", None, ("semester_code",)),
    Reference("qualification", "qualification_name", None, ("qualification_name",)),
)


def reference_fields(
    contract: ImportContract, *, include_compound: bool = False
) -> dict[str, Reference]:
    entities = set(contract.lookups)
    if "lecturer" in entities:
        entities.add("employee")
    if "admission" in entities:
        entities.update(("program", "admission_method", "admission_year"))
    return {
        field: reference
        for reference in REFERENCES
        if reference.entity in entities
        and reference.entity not in contract.writes
        and (include_compound or reference.entity != "qualification")
        for field in reference.fields
        if any(item.name == field for item in contract.fields)
    }


def reference_workflow_mismatch(
    contract: ImportContract, columns: list[str], mapping: dict[str, str]
) -> dict[str, Any] | None:
    """Detect a business layout whose references would be discarded by the selected workflow."""
    if not set(contract.anchors) <= mapping.keys() or set(columns) <= set(mapping.values()):
        return None
    mismatch = None
    best_match = 0
    for candidate in CONTRACTS.values():
        if candidate.domain != contract.domain or not candidate.enabled:
            continue
        # A partial match is decisive only when every selected field also belongs to the
        # other workflow and its full business key adds a reference the selection would drop.
        if not set(contract.sheet_signature) < set(candidate.sheet_signature):
            continue
        references = reference_fields(candidate, include_compound=True)
        extra_references = (references.keys() & set(candidate.sheet_signature)) - mapping.keys()
        if not extra_references:
            continue
        alternative = resolve(
            candidate, columns, ImportOptions(import_type=candidate.name).intake_defaults()
        )
        if (
            alternative.issues
            or not mapping.items() <= alternative.mapping.items()
            or len(alternative.mapping) <= best_match
        ):
            continue
        best_match = len(alternative.mapping)
        field = min(extra_references)
        mismatch = issue(
            "IMPORT_WORKFLOW_LAYOUT_MISMATCH",
            field,
            column=alternative.mapping[field],
            catalog=references[field].entity,
            import_type=contract.name,
            suggested_workflow=candidate.name,
            suggested_workflow_label=candidate.label,
        )
    return mismatch


def resolve_codes(
    connection: Connection,
    table: Any,
    reference: Reference,
    values: set[str],
    *,
    lock_rows: bool = False,
    filters: tuple[Any, ...] = (),
) -> dict[str, tuple[str, ...]]:
    """Find exact codes first, then collect candidates for exact normalized labels."""
    if reference.entity == "faculty":
        filters = (*filters, table.c.status == "ACTIVE")
    codes = table.c[reference.code]
    matches: dict[str, tuple[str, ...]] = {}
    by_code: dict[str, list[str]] = defaultdict(list)

    def fetch(query: Any) -> Any:
        return connection.execute(query.with_for_update(read=True) if lock_rows else query)

    remaining = iter(sorted(values))
    while batch := list(islice(remaining, 500)):
        for code in fetch(select(codes).where(codes.in_(batch), *filters)).scalars():
            by_code[code].append(code)
    matches.update((code, tuple(results)) for code, results in by_code.items())
    if reference.label is None:
        return {value: matches.get(value, ()) for value in values}
    labels = func.lower(func.trim(table.c[reference.label]))
    unmatched = sorted(values - matches.keys())
    remaining = iter(unmatched)
    while batch := list(islice(remaining, 500)):
        by_label: dict[str, list[str]] = defaultdict(list)
        for code, label in fetch(
            select(codes, labels).where(labels.in_([func.lower(v) for v in batch]), *filters)
        ):
            by_label[label.lower()].append(code)
        matches.update((value, tuple(by_label[value.lower()])) for value in batch)
    return matches
