"""Resolve dependencies from actual selected, normalized workbook rows."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.core.config import settings
from app.modules.ingestion.business_imports import (
    CONTRACTS,
    ImportOptions,
    WorkbookKey,
    normalize_value,
)
from app.modules.ingestion.mapping_engine import resolve, selected_configuration
from app.modules.ingestion.reference_lookup import REFERENCES, resolve_codes
from app.modules.ingestion.services.compound_targets import existing_compound_keys
from app.modules.ingestion.services.reference_preview import scan_import_issues
from app.modules.ingestion.services.upload_layout import read_upload_layout
from app.modules.ingestion.services.value_issue_groups import ValueIssueGroups
from app.modules.ingestion.services.workbook_plan import invalid_workbook_plan
from app.repositories.business_identity import MODELS, text_column_lengths
from app.repositories.workbook_key_proof import KEY_FIELDS, PROOF_VERSION, read_catalog_rows
from app.shared.async_io import run_io
from app.shared.publication_capabilities import enabled_capability
from app.shared.quality_policy import row_can_be_isolated

if TYPE_CHECKING:
    from typing import BinaryIO

    from sqlalchemy.engine import Connection
    from sqlalchemy.ext.asyncio import AsyncSession

CATALOGS = {ref.entity: (ref.code, ref.label) for ref in REFERENCES}
CATALOGS.update({"lecturer": CATALOGS["employee"], "applicant": ("applicant_code", None)})
MAX_PLANNED_ROWS = 100_000
MISSING = "IMPORT_REFERENCE_SAMPLE_MISSING"
MAX_ISSUE_DETAILS = 20


@dataclass(frozen=True)
class Provider:
    step: int
    code: str
    label: str | None
    qualifier: str | None


class ReferenceProblems:
    def __init__(self) -> None:
        self.groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.missing_rows: set[str] = set()

    def add(self, item: dict[str, Any]) -> bool:
        code, catalog, value = item["code"], item["catalog"], item["value"]
        group = self.groups.setdefault(
            (code, catalog, value), {"occurrences": set(), "rows": set(), "locations": []}
        )
        locator = item["locator"]
        occurrence = (locator, item.get("field"))
        if occurrence in group["occurrences"]:
            return False
        group["occurrences"].add(occurrence)
        if locator not in group["rows"] and len(group["locations"]) < MAX_ISSUE_DETAILS:
            group["locations"].append(
                {
                    "locator": locator,
                    "sheet": item.get("sheet"),
                    "row_number": item.get("row_number"),
                }
            )
        group["rows"].add(locator)
        if code == MISSING:
            self.missing_rows.add(locator)
        return True

    def summary(self) -> list[dict[str, Any]]:
        catalogs: dict[tuple[str, str], dict[str, Any]] = {}
        for (code, catalog, value), group in self.groups.items():
            summary = catalogs.setdefault(
                (catalog, code),
                {
                    "catalog": catalog,
                    "code": code,
                    "unique_values": 0,
                    "occurrences": 0,
                    "rows": set(),
                    "values": [],
                },
            )
            summary["unique_values"] += 1
            summary["occurrences"] += len(group["occurrences"])
            summary["rows"].update(group["rows"])
            if len(summary["values"]) < MAX_ISSUE_DETAILS:
                summary["values"].append(
                    {
                        "value": value,
                        "occurrences": len(group["occurrences"]),
                        "affected_rows": len(group["rows"]),
                        "locations": group["locations"],
                    }
                )
        return [
            {**{k: v for k, v in group.items() if k != "rows"}, "affected_rows": len(group["rows"])}
            for group in catalogs.values()
        ]


def provider_catalogs(step: dict[str, Any], row: dict[str, Any]) -> set[str]:
    contract = CONTRACTS[step["import_type"]]
    if step.get("write_mode") == "UPDATE":
        return set()
    return {
        entity
        for entity in set(contract.writes) & CATALOGS.keys()
        if (entity != "lecturer" or row.get("is_lecturer") is True)
        and (entity != "faculty" or row.get("status", "ACTIVE") == "ACTIVE")
        and (entity != "admission_method" or row.get("is_active", True) is True)
    }


def dependency_order(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = []
    visited: set[int] = set()
    pending = {step["step_id"]: step for step in steps}
    blocked = set()
    while pending:
        ready = [key for key, step in pending.items() if set(step["depends_on"]) <= visited]
        if not ready:
            raise invalid_workbook_plan("Các bước đã chọn có phụ thuộc vòng.")
        for key in ready:
            visited.add(key)
            step = pending.pop(key)
            step["blocked_by"] = sorted(set(step["depends_on"]) & blocked)
            if step["issue_count"] or step["blocked_by"]:
                blocked.add(key)
            ordered.append(step)
    return ordered


async def inspect_dependencies(
    db: AsyncSession,
    stream: BinaryIO,
    steps: list[dict[str, Any]],
    configurations: dict[tuple[int, str], dict[str, Any]],
    namespaces: dict[tuple[int, str], int],
) -> list[dict[str, Any]]:
    quarantine_candidates: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    by_code: dict[tuple[str, str], set[Provider]] = defaultdict(set)
    by_name: dict[tuple[str, str], set[Provider]] = defaultdict(set)
    unresolved: dict[int, dict[tuple[Any, ...], list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    compounds: dict[int, list[tuple[tuple[str, ...], str]]] = defaultdict(list)
    problems = {index: ReferenceProblems() for index in range(1, len(steps) + 1)}
    rows_seen = 0
    for index, step in enumerate(steps, 1):
        key = (step["dataset_id"], step["import_type"])
        revision = configurations.get(key)
        namespace = namespaces[key]
        contract = CONTRACTS[key[1]]
        value_groups = ValueIssueGroups(contract)
        capability = (
            enabled_capability(contract.name, step["dataset_id"])
            if step.get("quality_review")
            else None
        )
        parser = {"sheet_name": None, **step["parser_options"]}
        options = ImportOptions(
            import_type=contract.name,
            unmapped_policy="bronze",
            write_mode=step.get("write_mode") if settings.workbook_key_proof_enabled else None,
        )
        step.update(
            step_id=index,
            depends_on=[],
            issue_count=0,
            issues=[],
            reference_counts={"existing": 0, "planned": 0, "missing": 0, "ambiguous": 0},
        )
        if settings.workbook_key_proof_enabled:
            step["dependency_proof"] = {"version": PROOF_VERSION, "requirements": []}
        layout = await run_io(
            read_upload_layout,
            stream,
            "EXCEL",
            parser,
            contract=contract,
            import_options=options,
            mapping_revision=revision,
            discover_groups=False,
        )
        mapped = resolve(
            contract, layout.columns, options, selected_configuration(revision, layout.columns)
        )
        for item in mapped.issues:
            add_issue(step, item)
        contract_fields = {field.name for field in contract.fields}
        required = {
            entity: tuple(
                col.name
                for col in MODELS[entity].c
                if col.name in contract_fields
                and not col.nullable
                and not col.primary_key
                and col.default is None
                and col.server_default is None
            )
            for entity in set(contract.writes) & CATALOGS.keys()
        }

        def collect_row(
            row: dict[str, Any],
            locator: str,
            *,
            step: dict[str, Any] = step,
            required: dict[str, tuple[str, ...]] = required,
            namespace: int = namespace,
            index: int = index,
            compound: WorkbookKey | None = contract.workbook_provides or contract.workbook_requires,
        ) -> None:
            nonlocal rows_seen
            rows_seen += 1
            if rows_seen > MAX_PLANNED_ROWS:
                raise invalid_workbook_plan(f"Mỗi kế hoạch hỗ trợ tối đa {MAX_PLANNED_ROWS} dòng.")
            if compound:
                parts = tuple(row.get(field) for field, _ in compound.fields)
                key_parts = tuple(value for value in parts if isinstance(value, str) and value)
                if len(key_parts) == len(parts):
                    compounds[index].append((key_parts, locator))
            for catalog in provider_catalogs(step, row):
                code_field, label_field = CATALOGS[catalog]
                code = row.get(code_field)
                if not isinstance(code, str) or not code:
                    continue
                if any(row.get(field) is None for field in required[catalog]):
                    continue
                label = row.get(label_field) if label_field else None
                qualifier = (
                    str(namespace)
                    if catalog == "applicant"
                    else row.get("qualification_type")
                    if catalog == "qualification"
                    else None
                )
                item = Provider(index, code, label, qualifier)
                by_code[catalog, code].add(item)
                if label:
                    by_name[catalog, label.lower()].add(item)

        quarantinable = set()

        def collect_invalid(
            raw,
            issues,
            locator,
            *,
            capability=capability,
            contract=contract,
            mapped=mapped,
            options=options,
            index=index,
            quarantinable=quarantinable,
        ):
            if capability is None or not all(
                row_can_be_isolated(issue, capability.isolatable_fields) for issue in issues
            ):
                return
            name = capability.key[0]
            field = next(field for field in contract.fields if field.name == name)
            try:
                code = normalize_value(field, raw.get(mapped.mapping[name]), options.date_format)
            except (ValueError, KeyError):
                return
            if not code or len(code) > MODELS[capability.target].c[name].type.length:
                return
            quarantine_candidates[capability.target, code].append((index, locator))
            quarantinable.add(locator)

        def collect_issue(
            item: dict[str, Any],
            *,
            index: int = index,
            step: dict[str, Any] = step,
            capability=capability,
            quarantinable=quarantinable,
            value_groups: ValueIssueGroups = value_groups,
        ) -> None:
            value_groups.add(item)
            if (
                capability
                and item.get("locator") in quarantinable
                and row_can_be_isolated(item, capability.isolatable_fields)
            ):
                return
            if item["code"] == MISSING:
                token = (item["catalog"], item["value"], item.get("qualification_type"))
                unresolved[index][token].append(item)
            else:
                if item["code"] == "IMPORT_REFERENCE_SAMPLE_AMBIGUOUS":
                    if not problems[index].add(item):
                        return
                    step["reference_counts"]["ambiguous"] += 1
                add_issue(step, item)

        def count_match(_catalog: str, *, step: dict[str, Any] = step) -> None:
            step["reference_counts"]["existing"] += 1

        def collect_existing(catalog, code, field, locator, *, step=step):
            if catalog in KEY_FIELDS:
                step["dependency_proof"]["requirements"].append(
                    {"catalog": catalog, "code": code, "field": field, "locator": locator}
                )

        await scan_import_issues(
            db,
            contract,
            options,
            layout,
            revision,
            stream=stream,
            source_type="EXCEL",
            parser=parser,
            source_system_id=namespace,
            on_row=collect_row,
            on_invalid_row=collect_invalid if capability else None,
            on_match=count_match,
            on_key_match=collect_existing if settings.workbook_key_proof_enabled else None,
            on_issue=collect_issue,
            check_display_bounds=True,
            text_limits=text_column_lengths(capability.target) if capability else None,
        )
        step["value_issue_groups"] = value_groups.summaries()
        step["value_issue_groups_truncated"] = value_groups.truncated

    # The row scan indexes valid source rows even if another row prevents their step
    # from running. The dependency edge carries that blockage to consumers.
    for step in steps:
        contract = CONTRACTS[step["import_type"]]
        key = (step["dataset_id"], step["import_type"])
        index = step["step_id"]
        depends_on: set[int] = set()
        for (catalog, raw, qualifier), items in unresolved[index].items():
            raw = raw.strip()
            if catalog == "applicant":
                qualifier = str(namespaces[key])

            def eligible(
                providers: set[Provider], index: int = index, qualifier: str | None = qualifier
            ) -> set[Provider]:
                return {
                    p
                    for p in providers
                    if p.step != index and (qualifier is None or qualifier == p.qualifier)
                }

            matches = eligible(by_code.get((catalog, raw), set())) or eligible(
                by_name.get((catalog, raw.lower()), set())
            )
            if len(matches) == 1:
                (provider,) = matches
                depends_on.add(provider.step)
                if settings.workbook_key_proof_enabled and catalog in KEY_FIELDS:
                    step["dependency_proof"]["requirements"].extend(
                        {
                            "catalog": catalog,
                            "code": provider.code,
                            "field": item["field"],
                            "locator": item["locator"],
                            "provider_step": provider.step,
                        }
                        for item in items
                    )
                step["reference_counts"]["planned"] += len(
                    {(i["locator"], i["field"]) for i in items}
                )
            elif (
                settings.workbook_key_proof_enabled
                and not matches
                and (candidates := quarantine_candidates.get((catalog, raw)))
                and len(candidates) == 1
                and candidates[0][0] != index
            ):
                provider_step, provider_locator = candidates[0]
                depends_on.add(provider_step)
                step["dependency_proof"]["requirements"].extend(
                    {
                        "catalog": catalog,
                        "code": raw,
                        "field": item["field"],
                        "locator": item["locator"],
                        "provider_step": provider_step,
                        "provider_locator": provider_locator,
                    }
                    for item in items
                )
            else:
                ambiguous = len(matches) > 1
                report_reference(step, problems[index], items, ambiguous)
        step["depends_on"] = sorted(depends_on)
    if compounds:
        await db.run_sync(
            lambda session: compound_dependencies(
                session.connection(), steps, compounds, namespaces, by_code, by_name, problems
            )
        )
    if settings.workbook_key_proof_enabled:
        existing = defaultdict(set)
        for step in steps:
            for item in step["dependency_proof"]["requirements"]:
                if "provider_step" not in item:
                    existing[item["catalog"]].add(item["code"])
        targets = await db.run_sync(
            lambda session: read_catalog_rows(session.connection(), existing, lock=False)
        )
        for step in steps:
            for item in step["dependency_proof"]["requirements"]:
                if "provider_step" not in item:
                    item["target_id"] = targets.get((item["catalog"], item["code"]), {}).get("id")
                    candidates = quarantine_candidates.get((item["catalog"], item["code"]), [])
                    if len(candidates) == 1 and candidates[0][0] != step["step_id"]:
                        provider_step, provider_locator = candidates[0]
                        item.update(provider_step=provider_step, provider_locator=provider_locator)
                        step["depends_on"] = sorted({*step["depends_on"], provider_step})
    for step in steps:
        references = problems[step["step_id"]]
        step["reference_problems"] = references.summary()
        step["missing_reference_rows"] = len(references.missing_rows)
    return steps


def report_reference(
    step: dict[str, Any], problems: ReferenceProblems, items: list[dict[str, Any]], ambiguous: bool
) -> None:
    if ambiguous:
        items = [{**item, "code": "IMPORT_REFERENCE_WORKBOOK_AMBIGUOUS"} for item in items]
    count = sum(problems.add(item) for item in items)
    step["reference_counts"]["ambiguous" if ambiguous else "missing"] += count
    if count:
        add_issue(step, items[0], count)


def add_issue(step: dict[str, Any], item: dict[str, Any], count: int = 1) -> None:
    step["issue_count"] += count
    if len(step["issues"]) < MAX_ISSUE_DETAILS:
        step["issues"].append(item)


def compound_dependencies(
    connection: Connection,
    steps: list[dict[str, Any]],
    raw_keys: dict[int, list[tuple[tuple[str, ...], str]]],
    namespaces: dict[tuple[int, str], int],
    by_code: dict[tuple[str, str], set[Provider]],
    by_name: dict[tuple[str, str], set[Provider]],
    problems: dict[int, ReferenceProblems],
) -> None:
    normalized: dict[int, dict[tuple[str, ...], list[str]]] = {}
    groups: dict[tuple[WorkbookKey, int | None], list[dict[str, Any]]] = defaultdict(list)
    for step in steps:
        contract = CONTRACTS[step["import_type"]]
        key = contract.workbook_provides or contract.workbook_requires
        if not key:
            continue
        namespace = namespaces[step["dataset_id"], step["import_type"]] if key.namespaced else None
        groups[key, namespace].append(step)
    references = {ref.entity: ref for ref in REFERENCES}
    for (key, namespace), grouped in groups.items():
        codes: dict[tuple[str, str], str] = {}
        for column, (_, catalog) in enumerate(key.fields):
            candidates = {
                value[column] for step in grouped for value, _ in raw_keys[step["step_id"]]
            }
            ref = references.get(catalog)
            if ref is None:
                continue
            existing = resolve_codes(connection, MODELS[catalog], ref, candidates)
            for value in candidates:
                matches = existing[value]
                if not matches:
                    providers = by_code.get((catalog, value)) or by_name.get(
                        (catalog, value.lower()), set()
                    )
                    matches = tuple({provider.code for provider in providers})
                if len(matches) == 1:
                    codes[catalog, value] = matches[0]

        for step in grouped:
            step_id = step["step_id"]
            result: dict[tuple[str, ...], list[str]] = defaultdict(list)
            for parts, locator in raw_keys[step_id]:
                resolved = tuple(
                    codes.get((catalog, value), value)
                    for (_, catalog), value in zip(key.fields, parts, strict=True)
                )
                result[resolved].append(locator)
            normalized[step_id] = result
        existing = existing_compound_keys(
            connection,
            key,
            namespace,
            {
                parts
                for step in grouped
                if CONTRACTS[step["import_type"]].workbook_requires
                for parts in normalized[step["step_id"]]
            },
        )
        for step in grouped:
            contract = CONTRACTS[step["import_type"]]
            if not contract.workbook_requires:
                continue
            step_id = step["step_id"]
            parents = set(step["depends_on"])
            for parts, locators in normalized[step_id].items():
                transitions = [
                    other
                    for other in grouped
                    if other["import_type"] in contract.workbook_after
                    and parts in normalized[other["step_id"]]
                ]
                parents.update(other["step_id"] for other in transitions)
                providers = [
                    other
                    for other in grouped
                    if CONTRACTS[other["import_type"]].workbook_provides
                    and other["write_mode"] != "UPDATE"
                    and parts in normalized[other["step_id"]]
                ]
                if parts in existing:
                    step["reference_counts"]["existing"] += len(set(locators))
                elif len(providers) == 1:
                    parents.add(providers[0]["step_id"])
                    step["reference_counts"]["planned"] += len(set(locators))
                else:
                    report_reference(
                        step,
                        problems[step_id],
                        [
                            {
                                "code": MISSING,
                                "catalog": key.entity,
                                "value": " / ".join(parts),
                                "locator": locator,
                            }
                            for locator in locators
                        ],
                        len(providers) > 1,
                    )
            step["depends_on"] = sorted(parents)
