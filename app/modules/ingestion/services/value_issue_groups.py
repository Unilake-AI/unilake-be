"""Group validation results from staged upload previews without exposing private inputs."""

from __future__ import annotations

from typing import Any

from app.modules.ingestion.business_imports import ROW_VALUE_ISSUE_CODES, ImportContract, value_key
from app.repositories.business_identity import MODELS

MAX_GROUPS = 100
MAX_LOCATIONS = 25


class ValueIssueGroups:
    def __init__(self, contract: ImportContract) -> None:
        self.contract = contract
        self.fields = {field.name: field for field in contract.fields}
        self.groups: dict[tuple[str, str | None, str], dict[str, Any]] = {}
        self.truncated = False

    def add(self, item: dict[str, Any]) -> bool:
        field = self.fields.get(item.get("field"))
        if field is None or item["code"] not in ROW_VALUE_ISSUE_CODES:
            return False
        raw = item.get("value") if not field.private else None
        normal = value_key(raw) if isinstance(raw, str) else None
        key = (field.name, normal, item["code"])
        if key not in self.groups:
            if len(self.groups) == MAX_GROUPS:
                self.truncated = True
                return True
            choices: dict[str, str] = {}
            for label, target in field.accepted_values.items():
                if target not in choices or any(ord(char) > 127 for char in label):
                    choices[target] = label.capitalize() if label != target else label
            if field.kind == "boolean":
                choices = {"true": "Có", "false": "Không"}
            fixed = dict(self.contract.fixed_values).get(field.name)
            columns = [
                MODELS[entity].c[field.name]
                for entity in self.contract.writes
                if entity in MODELS and field.name in MODELS[entity].c
            ]
            lengths = [length for col in columns if (length := getattr(col.type, "length", None))]
            self.groups[key] = {
                "field": field.name,
                "label": field.aliases[0] if field.aliases else field.name,
                "code": item["code"],
                "kind": field.kind,
                "value": raw,
                "normalized_value": normal,
                "required": field.name
                in (*self.contract.anchors, *self.contract.required_on_intake)
                or any(
                    not c.nullable and c.server_default is None and c.default is None
                    for c in columns
                ),
                "minimum": field.minimum,
                "maximum": field.maximum,
                "max_length": min(lengths, default=None),
                "choices": [
                    {"value": value, "label": label}
                    for value, label in choices.items()
                    if fixed is None or value == fixed
                ],
                "can_propose": bool(
                    raw
                    and choices
                    and item.get("value_is_text", True)
                    and not item.get("value_truncated")
                    and item["code"] == "IMPORT_VALUE_INVALID"
                ),
                "locations": [],
                "rows": set(),
            }
        group = self.groups[key]
        if not item.get("value_is_text", True) or item.get("value_truncated"):
            group["can_propose"] = False
        locator = item["locator"]
        if locator not in group["rows"] and len(group["locations"]) < MAX_LOCATIONS:
            group["locations"].append({k: item.get(k) for k in ("locator", "sheet", "row_number")})
        group["rows"].add(locator)
        return True

    def summaries(self) -> list[dict[str, Any]]:
        return [
            {**{k: v for k, v in group.items() if k != "rows"}, "affected_rows": len(group["rows"])}
            for group in self.groups.values()
        ]
