"""Versioned interpretation of existing validation evidence."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal

QUALITY_POLICY_VERSION = "quality-v1"
SUPPORTED_QUALITY_POLICY_VERSIONS = frozenset({"quality-v1"})
Severity = Literal["CRITICAL", "ERROR", "WARNING", "INFO"]


@dataclass(frozen=True)
class QualityRule:
    severity: Severity
    scope: str
    action: str
    reason: str


ROW_CODES = frozenset(
    {
        "IMPORT_VALUE_INVALID",
        "IMPORT_VALUE_OUT_OF_RANGE",
        "IMPORT_VALUE_REQUIRED",
    }
)
STRUCTURE_CODES = frozenset(
    {
        "IMPORT_COLUMN_REQUIRED",
        "IMPORT_MAPPING_AMBIGUOUS",
        "IMPORT_WORKFLOW_LAYOUT_MISMATCH",
        "IMPORT_COLUMN_USED_TWICE_OR_UNKNOWN",
        "IMPORT_MAPPING_INVALID",
        "IMPORT_CONTRACT_VERSION_CHANGED",
        "IMPORT_CONTEXT_MISMATCH",
        "IMPORT_FIXED_VALUE_CONFLICT",
    }
)
SAFE_CHANGES = frozenset({"NORMALIZED", "COLLAPSED", "DEFAULTED", "FILLED"})
MAX_GROUPS = 100
MAX_LOCATIONS = 5


def rule_v1(code: str, item: dict[str, Any]) -> QualityRule:
    level = str(item.get("severity", "")).upper()
    disposition = str(item.get("disposition", "")).upper()
    has_row = row_locator(item) is not None
    if (
        code in STRUCTURE_CODES
        or code.startswith(("IMPORT_REFERENCE_", "PARTIAL_KEY_"))
        or level == "CRITICAL"
    ):
        return QualityRule("CRITICAL", "DATASET" if not has_row else "DEPENDENCY", "BLOCK", code)
    if disposition in SAFE_CHANGES:
        return QualityRule("INFO", "ROW", disposition, code)
    if code in ROW_CODES or disposition == "QUARANTINED" or (has_row and level == "ERROR"):
        return QualityRule("ERROR", "ROW", "QUARANTINE", code)
    if level in {"WARNING", "WARN"}:
        return QualityRule("WARNING", "FIELD" if has_row else "DATASET", "REVIEW", code)
    if level == "INFO" or disposition == "PRESERVED":
        return QualityRule("INFO", "FIELD" if has_row else "DATASET", "RECORD", code)
    return QualityRule("CRITICAL", "DATASET", "BLOCK", code)


def row_locator(item: dict[str, Any]) -> str | None:
    locator = item.get("locator")
    if isinstance(locator, str) and locator not in {"", "*", "batch"}:
        return locator
    return None


class QualityEvidenceBuilder:
    def __init__(
        self,
        *,
        stage: str,
        version: str = QUALITY_POLICY_VERSION,
        visible_fields: frozenset[str] = frozenset(),
    ) -> None:
        if version not in SUPPORTED_QUALITY_POLICY_VERSIONS:
            raise ValueError("QUALITY_POLICY_VERSION_UNSUPPORTED")
        self.version = version
        self.stage = stage
        self.visible_fields = visible_fields
        self.groups: dict[tuple[str, str | None, str, str, str], dict[str, Any]] = {}
        self.severity: Counter[str] = Counter()
        self.actions: dict[str, set[str]] = {}
        self.affected: set[str] = set()
        self.blocking_groups: set[tuple[str, str | None, str, str, str]] = set()

    def add(self, item: dict[str, Any]) -> None:
        code = str(item.get("code") or "QUALITY_RULE_UNKNOWN")
        rule = rule_v1(code, item)
        field = item.get("target_field") or item.get("field")
        step = str(item.get("stage") or self.stage)
        loc = row_locator(item)
        key = (code, field, step, rule.action, rule.scope)
        self.severity[rule.severity] += 1
        if rule.action == "BLOCK":
            self.blocking_groups.add(key)
        if loc:
            self.actions.setdefault(rule.action, set()).add(loc)
            self.affected.add(loc)
        if key not in self.groups:
            if len(self.groups) == MAX_GROUPS:
                return
            self.groups[key] = {
                "rule_id": code,
                "rule_version": self.version,
                "severity": rule.severity,
                "scope": rule.scope,
                "action": rule.action,
                "reason": rule.reason,
                "field": field,
                "stage": step,
                "occurrences": 0,
                "locations": [],
                "rows": set(),
            }
        group = self.groups[key]
        group["occurrences"] += 1
        if loc and loc not in group["rows"]:
            group["rows"].add(loc)
            if len(group["locations"]) < MAX_LOCATIONS:
                sheet = item.get("sheet")
                row = item.get("row_number")
                if match := re.fullmatch(r"(?:sheet:(.+):row:|line:)(\d+)", loc):
                    sheet, row = match[1], int(match[2])
                location = {"locator": loc, "sheet": sheet, "row_number": row}
                if field in self.visible_fields and item.get("value") is not None:
                    location["value"] = str(item["value"])[:150]
                group["locations"].append(location)

    def report(
        self,
        *,
        rows_read: int | None = None,
        rows_valid: int | None = None,
        publication: str | None = None,
        binding: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        normalized = set().union(*(self.actions.get(action, set()) for action in SAFE_CHANGES))
        return {
            "version": self.version,
            "binding": binding or {},
            "counts": {
                "source_rows": rows_read,
                "valid_rows": rows_valid,
                "normalized_rows": len(normalized),
                "quarantined_rows": len(self.actions.get("QUARANTINE", set())),
                "blocked_rows": len(self.actions.get("BLOCK", set())),
                "blocking_groups": len(self.blocking_groups),
                "affected_rows": len(self.affected),
            },
            "severity": {
                name: self.severity[name] for name in ("CRITICAL", "ERROR", "WARNING", "INFO")
            },
            "groups": [
                {
                    **{k: v for k, v in group.items() if k != "rows"},
                    "affected_rows": len(group["rows"]),
                }
                for group in self.groups.values()
            ],
            "groups_truncated": sum(self.severity.values())
            > sum(g["occurrences"] for g in self.groups.values()),
            "publication": publication,
        }


def build_quality_evidence(
    issues: list[dict[str, Any]],
    *,
    version: str = QUALITY_POLICY_VERSION,
    stage: str,
    rows_read: int | None = None,
    rows_valid: int | None = None,
    publication: str | None = None,
    binding: dict[str, Any] | None = None,
    visible_fields: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    builder = QualityEvidenceBuilder(version=version, stage=stage, visible_fields=visible_fields)
    for issue in issues:
        builder.add(issue)
    return builder.report(
        rows_read=rows_read, rows_valid=rows_valid, publication=publication, binding=binding
    )


def row_can_be_isolated(item: dict[str, Any], isolatable_fields: frozenset[str]) -> bool:
    return (
        item.get("code") in ROW_CODES
        and item.get("field") in isolatable_fields
        and row_locator(item) is not None
    )
