"""Deterministic layout resolution shared by import analysis and execution."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Protocol

from app.shared.fingerprints import fingerprint


class FieldDefinition(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def aliases(self) -> tuple[str, ...]: ...
    @property
    def kind(self) -> str: ...
    @property
    def input_aliases(self) -> tuple[str, ...]: ...
    @property
    def header_v2_aliases(self) -> tuple[str, ...]: ...


class ContractDefinition(Protocol):
    @property
    def fields(self) -> tuple[FieldDefinition, ...]: ...
    @property
    def anchors(self) -> tuple[str, ...]: ...
    def synonyms_for(self, field: str) -> tuple[str, ...]: ...


class MappingOptions(Protocol):
    @property
    def field_mapping(self) -> dict[str, str]: ...
    @property
    def ignored_columns(self) -> list[str]: ...
    @property
    def context(self) -> dict[str, str]: ...
    @property
    def unmapped_policy(self) -> str: ...


def normalized_name(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value).casefold().replace("đ", "d")
    return "".join(c for c in unicodedata.normalize("NFKD", folded) if c.isalnum())


@dataclass
class Layout:
    mapping: dict[str, str] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)
    suggestions: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    extensions: list[str] = field(default_factory=list)
    bronze_only: list[str] = field(default_factory=list)


def layout_key(columns: list[str]) -> list[str]:
    return sorted(normalized_name(column) for column in columns)


def abbreviations(value: str) -> set[str]:
    words = [normalized_name(word) for word in re.findall(r"[^\W_]+", value)]
    if len(words) < 2:
        return set()
    return {
        "".join(word[0] for word in words),
        words[0] + "".join(word[0] for word in words[1:]),
    }


def resolve(
    contract: ContractDefinition,
    columns: list[str],
    options: MappingOptions,
    configuration: dict[str, Any] | None = None,
    column_kinds: dict[str, str] | None = None,
    *,
    header_version: int = 2,
) -> Layout:
    config = configuration or {}
    result = Layout()
    fields = {item.name: item for item in contract.fields}
    names: dict[str, list[str]] = defaultdict(list)
    for column in dict.fromkeys(columns):
        names[normalized_name(column)].append(column)

    def report(code: str, target: str | None = None, **location: Any) -> None:
        result.issues.append({"code": code, "field": target, **location})

    ignored = set(options.ignored_columns)
    ignored.update(
        names[key][0]
        for key in config.get("profile_ignored", ())
        if len(names[key]) == 1 and names[key][0] not in options.field_mapping.values()
    )
    if len(set(options.ignored_columns)) != len(options.ignored_columns) or ignored - set(columns):
        report("IMPORT_COLUMN_USED_TWICE_OR_UNKNOWN")
    if len(set(columns)) != len(columns):
        report("IMPORT_MAPPING_AMBIGUOUS")

    def bind(target: str, column: str) -> None:
        if target not in fields or column not in columns:
            report("IMPORT_MAPPING_INVALID", target, column=column)
        elif column in ignored or column in result.mapping.values():
            report("IMPORT_COLUMN_USED_TWICE_OR_UNKNOWN", target, column=column)
        else:
            result.mapping[target] = column

    for target, column in options.field_mapping.items():
        bind(target, column)
    for target, key in config.get("profile", {}).items():
        if target not in options.field_mapping and not ignored.intersection(names[key]):
            if len(names[key]) == 1:
                bind(target, names[key][0])
            else:
                report("IMPORT_MAPPING_AMBIGUOUS", target, columns=names[key])

    blocked = set(options.field_mapping) | set(config.get("profile", {}))
    claimed = ignored | set(result.mapping.values())
    configured = config.get("aliases", {})
    synonyms = config.get("synonyms", {})
    levels = (
        {target: {normalized_name(target)} for target in fields},
        {
            target: {
                normalized_name(alias)
                for alias in (
                    *item.input_aliases,
                    *(item.header_v2_aliases if header_version >= 2 else ()),
                )
            }
            | {key for key, value in configured.items() if value == target}
            for target, item in fields.items()
        },
        {
            target: {normalized_name(alias) for alias in contract.synonyms_for(target)}
            | {key for key, value in synonyms.items() if value == target}
            for target in fields
        },
    )
    for level in levels:
        candidates = {
            target: [
                column
                for column in columns
                if column not in claimed and normalized_name(column) in keys
            ]
            for target, keys in level.items()
            if target not in blocked
        }
        counts: dict[str, int] = defaultdict(int)
        for matches in candidates.values():
            for column in matches:
                counts[column] += 1
        for target, matches in candidates.items():
            if not matches:
                continue
            blocked.add(target)
            if len(matches) != 1 or counts[matches[0]] != 1:
                report("IMPORT_MAPPING_AMBIGUOUS", target, columns=matches)
            else:
                bind(target, matches[0])
            claimed.update(matches)

    # Detect a lower-priority competing header even when the canonical header won.
    confirmed = set(options.field_mapping) | set(config.get("profile", {}))
    used = ignored | set(result.mapping.values())
    for target, selected in result.mapping.items():
        if target in confirmed:
            continue
        keys = set().union(*(level.get(target, set()) for level in levels))
        competitors = [
            column for column in columns if column not in used and normalized_name(column) in keys
        ]
        if competitors:
            report("IMPORT_MAPPING_AMBIGUOUS", target, columns=[selected, *competitors])
            claimed.update(competitors)

    for target in contract.anchors:
        if target not in result.mapping and target not in options.context:
            occupied = set(result.mapping.values())
            if any(
                column in occupied and normalized_name(column) in level.get(target, set())
                for column in columns
                for level in levels
            ):
                report("IMPORT_COLUMN_USED_TWICE_OR_UNKNOWN", target)
            else:
                report("IMPORT_COLUMN_REQUIRED", target)

    labels_by_field = {
        target: (target, *item.input_aliases, *contract.synonyms_for(target))
        for target, item in fields.items()
    }
    covered = ignored | set(result.mapping.values())
    for column in columns:
        if column in covered:
            continue
        key = normalized_name(column)
        candidates_with_scores = []
        kind = (column_kinds or {}).get(column)
        for target, item in fields.items():
            if target in result.mapping:
                continue
            keys = {choice for level in levels for choice in level[target]}
            score = max(
                SequenceMatcher(None, key, choice, autojunk=False).ratio() for choice in keys
            )
            if any(key in abbreviations(label) for label in labels_by_field[target]):
                score = max(score, 0.9)
            sample_kind = "string" if kind == "identifier" else kind
            if (
                sample_kind
                and sample_kind != item.kind
                and (sample_kind, item.kind) != ("integer", "decimal")
            ):
                score *= 0.7
            elif kind == "identifier" and item.kind == "string" and target.endswith("_code"):
                score = min(score + 0.08, 1.0)
            if score >= 0.58:
                candidates_with_scores.append({"field": target, "score": round(score, 3)})
        if candidates_with_scores:
            result.suggestions[column] = sorted(
                candidates_with_scores, key=lambda entry: (-entry["score"], entry["field"])
            )[:3]
        if key in config.get("extensions", ()) and len(names[key]) == 1 and column not in claimed:
            result.extensions.append(column)
        elif options.unmapped_policy == "bronze" and column not in claimed:
            result.bronze_only.append(column)
        else:
            report("IMPORT_MAPPING_REQUIRED", column=column)
    return result


def selected_configuration(
    row: dict[str, Any] | None, columns: list[str] | None = None
) -> dict[str, Any]:
    if not row:
        return {}
    configuration = row["configuration"]
    result = {
        "revision": row["revision"],
        **{
            key: {
                normalized_name(name): field for name, field in configuration.get(key, {}).items()
            }
            for key in ("aliases", "synonyms")
        },
        "extensions": [normalized_name(name) for name in configuration.get("extensions", [])],
    }
    if "value_aliases" in configuration:
        result["value_aliases"] = configuration["value_aliases"]
    if columns is not None:
        profile = configuration.get("profiles", {}).get(layout_fingerprint(columns), {})
        result["profile"] = {
            field: normalized_name(column) for field, column in profile.get("fields", {}).items()
        }
        result["profile_ignored"] = [
            normalized_name(column) for column in profile.get("ignored", [])
        ]
    return result


def layout_fingerprint(columns: list[str]) -> str:
    return fingerprint(layout_key(columns))
