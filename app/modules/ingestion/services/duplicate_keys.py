"""Phát hiện trong cùng một tệp các dòng trùng khóa nghiệp vụ nhưng khác nội dung.

Bước đồng bộ vẫn chặn những dòng này (IMPORT_CONFLICTING_ROWS), nhưng khi đó tệp đã đi hết
Bronze, Silver và Gold. Kiểm tra ở bước nạp báo ngay dòng nào trùng với dòng nào để người nạp
sửa tệp. Hai dòng trùng khóa và giống hệt nhau vẫn hợp lệ: bước đồng bộ gộp chúng như trước.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.modules.ingestion.business_imports import ImportContract

CONFLICT_CODE = "IMPORT_CONFLICTING_ROWS"
MAX_VALUE_CHARS = 500


@dataclass
class _FirstRow:
    locator: str
    sheet: str | None
    row_number: int | None
    values: dict[str, Any]


@dataclass
class DuplicateKeyTracker:
    """Nhớ dòng đầu tiên của mỗi khóa, xuyên suốt các lô đọc của cùng một tệp."""

    contract: ImportContract
    mapping: dict[str, str]
    seen: dict[tuple[Any, ...], _FirstRow] = field(default_factory=dict)

    def check(
        self,
        values: dict[str, Any],
        locator: str,
        sheet: str | None,
        row_number: int | None,
    ) -> list[dict[str, Any]]:
        anchors = self.contract.anchors
        key = tuple(values.get(name) for name in anchors)
        if not anchors or any(part is None or part == "" for part in key):
            return []
        first = self.seen.get(key)
        if first is None:
            self.seen[key] = _FirstRow(locator, sheet, row_number, dict(values))
            return []
        definitions = {item.name: item for item in self.contract.fields}
        key_label = ", ".join(
            f"{_label(definitions[name])}: {_text(value)}"
            for name, value in zip(anchors, key, strict=True)
        )
        issues = []
        for name, value in values.items():
            previous = first.values.get(name)
            if name in anchors or value is None or previous is None or value == previous:
                continue
            definition = definitions.get(name)
            if definition is None:
                continue
            item: dict[str, Any] = {
                "code": CONFLICT_CODE,
                "field": name,
                "column": self.mapping.get(name),
                "locator": locator,
                "sheet": sheet,
                "row_number": row_number,
                "field_label": _label(definition),
                "key_label": key_label,
                "previous_locators": [first.locator],
                "previous_row_number": first.row_number,
                "previous_sheet": first.sheet,
            }
            if not definition.private:
                item.update(value=_text(value), previous_value=_text(previous))
            issues.append(item)
        return issues


def _label(definition: Any) -> str:
    return definition.aliases[0] if definition.aliases else definition.name


def _text(value: Any) -> str:
    return str(value)[:MAX_VALUE_CHARS]
