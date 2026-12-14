"""Reconcile the reference data needed by an Academic workbook."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import ImportOptions, contract_for, normalize_row
from app.modules.users.contracts import AdmissionYear, Course, Faculty, Major, Program, Semester

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


WorkbookRows = dict[str, tuple[str, list[tuple[int, dict[str, Any]]]]]
ISSUE_CODE = "ACADEMIC_WORKBOOK_CATALOG_CONFLICT"


@dataclass(frozen=True)
class CatalogSpec:
    model: Any
    key: str
    label: str
    required: tuple[str, ...]
    optional: tuple[str, ...] = ()
    parent: str | None = None

    @property
    def id_field(self) -> str:
        return f"{self.model.__tablename__}_id"


CATALOGS = {
    "faculty": CatalogSpec(
        Faculty, "faculty_code", "Khoa", ("faculty_name",), ("faculty_type", "status")
    ),
    "major": CatalogSpec(
        Major, "major_code", "Ngành đào tạo", ("major_name",), ("status",), "faculty"
    ),
    "program": CatalogSpec(
        Program,
        "program_code",
        "Chương trình đào tạo",
        ("program_name", "degree_level"),
        ("duration_years", "tuition_fee_per_credit", "status"),
        "major",
    ),
    "admission_year": CatalogSpec(
        AdmissionYear, "year_label", "Năm tuyển sinh", ("start_date", "end_date", "status")
    ),
    "course": CatalogSpec(
        Course, "course_code", "Học phần", ("course_name", "credit_hours"), ("status",)
    ),
    "semester": CatalogSpec(
        Semester,
        "semester_code",
        "Học kỳ",
        ("academic_year", "start_date", "end_date"),
        ("status",),
    ),
}


@dataclass
class CatalogRow:
    table: str
    code: str
    location: str
    values: dict[str, Any]
    parent_code: str | None = None


def workbook_catalog(
    data: WorkbookRows, used: dict[str, dict[str, str]]
) -> dict[str, dict[str, CatalogRow]]:
    index: dict[str, dict[str, tuple[int, dict[str, Any]]]] = {}
    for table, spec in CATALOGS.items():
        if table not in data:
            continue
        title, rows = data[table]
        codes: dict[str, tuple[int, dict[str, Any]]] = {}
        for line, row in rows:
            raw_code = row.get(spec.key)
            code = raw_code.strip() if isinstance(raw_code, str) else ""
            if not code:
                raise AppException(
                    f"Sheet {title}, dòng {line}: thiếu hoặc sai kiểu {spec.key}.",
                    code="ACADEMIC_WORKBOOK_INVALID",
                    status_code=422,
                )
            if code in codes:
                raise AppException(
                    f"Sheet {title}, dòng {line}: trùng {spec.key}.",
                    code="ACADEMIC_WORKBOOK_INVALID",
                    status_code=422,
                )
            codes[code] = (line, row)
        index[table] = codes

    selected: dict[str, dict[str, CatalogRow]] = {name: {} for name in CATALOGS}

    def add(table: str, line: int, raw: dict[str, Any]) -> str:
        spec = CATALOGS[table]
        code = raw[spec.key].strip()
        if code in selected[table]:
            return code
        location = f"Sheet {data[table][0]}, dòng {line}"
        values = {
            k: raw[k] for k in (*spec.required, *spec.optional) if raw.get(k) not in (None, "")
        }
        row = CatalogRow(table, code, location, values)
        if spec.parent is not None:
            parent = CATALOGS[spec.parent]
            raw_parent = raw.get(parent.key)
            parent_code = raw_parent.strip() if isinstance(raw_parent, str) else ""
            if parent_code:
                if spec.parent in index:
                    entry = index[spec.parent].get(parent_code)
                    if not entry:
                        raise AppException(
                            f"{location}: không tra được {parent.key} từ sheet {spec.parent}.",
                            code="ACADEMIC_WORKBOOK_INVALID",
                            status_code=422,
                        )
                    row.parent_code = add(spec.parent, *entry)
                else:
                    row.parent_code = parent_code
        selected[table][code] = row
        return code

    for table, spec in CATALOGS.items():
        if spec.key not in used:
            continue
        for line, raw in index.get(table, {}).values():
            if raw[spec.key].strip() in used[spec.key]:
                add(table, line, raw)
    return selected


def normalize_fields(row: CatalogRow, spec: CatalogSpec) -> dict[str, Any]:
    result = {}
    for field, raw in row.values.items():
        field_type = spec.model.__table__.c[field].type
        if field in {"start_date", "end_date"}:
            value = raw.date() if isinstance(raw, datetime) else raw
            result[field] = value if isinstance(value, date) else date.fromisoformat(value)
        elif field in {"credit_hours", "duration_years", "tuition_fee_per_credit"}:
            value = Decimal(str(raw))
            scale = getattr(field_type, "scale", 0)
            if (
                not value.is_finite()
                or value < 0
                or value != value.quantize(Decimal(1).scaleb(-scale))
            ):
                raise ValueError(field)
            if field != "tuition_fee_per_credit" and value == 0:
                raise ValueError(field)
            precision = getattr(field_type, "precision", 10)
            if value >= 10 ** (precision - scale) or (
                field == "credit_hours" and value > 2_147_483_647
            ):
                raise ValueError(field)
            result[field] = int(value) if field == "credit_hours" else value
        else:
            if not isinstance(raw, str):
                raise ValueError(field)
            value = unicodedata.normalize("NFC", raw.strip())
            if not value or len(value) > field_type.length or "\x00" in value:
                raise ValueError(field)
            if row.table == "admission_year" and field == "status":
                year = contract_for(
                    ImportOptions(import_type="admissions_year_catalog"), "admissions"
                )
                aliases = next(
                    entry.accepted_values for entry in year.fields if entry.name == "status"
                )
                value = aliases[value.casefold()]
            result[field] = value
    if (
        result.get("start_date")
        and result.get("end_date")
        and result["start_date"] >= result["end_date"]
    ):
        raise ValueError("start_date/end_date")
    return result


def equivalent(field: str, current: Any, incoming: Any) -> bool:
    if isinstance(current, str) and isinstance(incoming, str):
        current = unicodedata.normalize("NFC", current.strip())
        if field in {"status", "degree_level"}:
            return current.casefold() == incoming.casefold()
    return current == incoming


async def reconcile_catalog(
    db: AsyncSession,
    selected: dict[str, dict[str, CatalogRow]],
    *,
    apply: bool,
) -> dict[str, list[Any]]:
    result: dict[str, list[Any]] = {
        "to_create": [],
        "unchanged": [],
        "created": [],
        "conflicts": [],
    }
    ids: dict[tuple[str, str], int | None] = {}
    proposed_windows: list[tuple[date, date]] | None = None
    for table, spec in CATALOGS.items():
        rows = selected[table]
        if not rows:
            continue
        key = getattr(spec.model, spec.key)
        stmt = select(spec.model).where(key.in_(rows)).order_by(key)
        if apply:
            stmt = stmt.with_for_update()
        existing = {getattr(entry, spec.key): entry for entry in (await db.scalars(stmt)).all()}
        for code, row in sorted(rows.items()):
            item = {"label": spec.label, "code": code, "location": row.location}
            target = existing.get(code)
            if len(code) > key.type.length or "\x00" in code:
                result["conflicts"].append(f"{row.location}: mã {spec.label} không hợp lệ.")
                continue
            try:
                values = normalize_fields(row, spec)
                if table == "faculty":
                    contract = contract_for(
                        ImportOptions(import_type="academic_faculty"), "academic"
                    )
                    normalized = normalize_row(
                        contract,
                        {**values, "faculty_code": code},
                        {field: field for field in (*values, "faculty_code")},
                        ImportOptions(import_type=contract.name),
                        row.location,
                    )
                    values = {
                        field: value
                        for field, value in normalized.items()
                        if field != "faculty_code"
                    }
            except (ValueError, TypeError, InvalidOperation, KeyError) as exc:
                result["conflicts"].append(f"{row.location}: trường danh mục không hợp lệ ({exc}).")
                continue
            if table == "faculty" and (
                (target is not None and target.status != "ACTIVE")
                or values.get("status", "ACTIVE") != "ACTIVE"
            ):
                result["conflicts"].append(f"{row.location}: khoa {code} chưa hoạt động.")
                continue
            if spec.parent and row.parent_code is not None:
                key_parent = (spec.parent, row.parent_code)
                if key_parent not in ids:
                    result["conflicts"].append(
                        f"{row.location}: chưa xác nhận được mã {row.parent_code} của danh mục {CATALOGS[spec.parent].label}."
                    )
                    continue
                values[CATALOGS[spec.parent].id_field] = ids[key_parent]
            if target is None:
                required = (
                    (*spec.required, CATALOGS[spec.parent].id_field)
                    if spec.parent
                    else spec.required
                )
                missing = [field for field in required if field not in values]
                if missing:
                    result["conflicts"].append(
                        f"{row.location}: thiếu trường để tạo {spec.label} {code} ({', '.join(missing)})."
                    )
                    continue
                if table == "admission_year" and values["status"] == "OPEN":
                    if proposed_windows is None:
                        proposed_windows = list(
                            (
                                await db.execute(
                                    select(AdmissionYear.start_date, AdmissionYear.end_date).where(
                                        func.upper(AdmissionYear.status) == "OPEN"
                                    )
                                )
                            )
                            .tuples()
                            .all()
                        )
                    start, end = values["start_date"], values["end_date"]
                    if any(
                        start <= other_end and other_start <= end
                        for other_start, other_end in proposed_windows
                    ):
                        result["conflicts"].append(
                            f"{row.location}: kỳ tuyển sinh {code} trùng thời gian với một kỳ đang mở."
                        )
                        continue
                    proposed_windows.append((start, end))
                if not apply or result["conflicts"]:
                    ids[table, code] = None
                    result["to_create"].append(item)
                    continue
                created_id = await db.scalar(
                    insert(spec.model)
                    .values({**values, spec.key: code})
                    .on_conflict_do_nothing(index_elements=[key])
                    .returning(getattr(spec.model, spec.id_field))
                )
                if created_id is not None:
                    ids[table, code] = created_id
                    result["created"].append(item)
                    continue
                target = (
                    await db.scalars(select(spec.model).where(key == code).with_for_update())
                ).one()
            differences = [
                f"{field} (DB: {getattr(target, field)}; tệp: {value})"
                for field, value in values.items()
                if not equivalent(field, getattr(target, field), value)
            ]
            if differences:
                result["conflicts"].append(
                    f"{row.location}: {spec.label} {code} xung đột ở {', '.join(differences)}."
                )
            else:
                ids[table, code] = getattr(target, spec.id_field)
                result["unchanged"].append(item)
    return result
