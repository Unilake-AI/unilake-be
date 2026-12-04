"""Prepare the three related Academic imports from a relational Excel workbook."""

from __future__ import annotations

import csv
from contextlib import closing
from io import StringIO
from time import monotonic
from typing import TYPE_CHECKING, Any
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import text

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import (
    ImportOptions,
    ImportValidationError,
    contract_for,
    header,
    normalize_row,
)
from app.modules.ingestion.services.academic_catalog import (
    CATALOGS,
    ISSUE_CODE,
    WorkbookRows,
    reconcile_catalog,
    workbook_catalog,
)
from app.modules.ingestion.services.access import upload_domains
from app.modules.ingestion.services.input_validator import InputValidationError, check_excel_size
from app.modules.ingestion.services.uploads import file_type
from app.repositories.upload_repo import upload_target
from app.shared.async_io import run_io

if TYPE_CHECKING:
    from typing import BinaryIO

    from fastapi import UploadFile
    from sqlalchemy.ext.asyncio import AsyncSession


STEPS = {
    "student": (
        "academic_student",
        ("student_id", "student_code", "program_id", "admission_year_id"),
    ),
    "class": ("academic_class", ("class_id", "class_code", "course_id", "semester_id")),
    "enrollment": (
        "academic_enrollment",
        ("student_id", "class_id", "enrollment_date", "enrollment_status"),
    ),
}
REFERENCES = {
    "program_code": ("program", "program_id", "program_code"),
    "year_label": ("admission_year", "admission_year_id", "year_label"),
    "course_code": ("course", "course_id", "course_code"),
    "semester_code": ("semester", "semester_id", "semester_code"),
}
REQUIRED_VALUES = {
    "student": ("full_name", "student_status"),
    "class": ("class_status",),
    "enrollment": ("enrollment_date", "enrollment_status"),
}
JOINS = {
    "student": {"program_code": "program", "year_label": "admission_year"},
    "class": {"course_code": "course", "semester_code": "semester"},
    "enrollment": {"student_code": "student", "class_code": "class"},
}

MAX_ROWS = 10_000


def invalid(message: str) -> AppException:
    return AppException(message, code="ACADEMIC_WORKBOOK_INVALID", status_code=422)


def read_plan(
    stream: BinaryIO,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]], WorkbookRows]:
    size = stream.seek(0, 2)
    stream.seek(0)
    deadline = monotonic() + settings.upload_timeout_seconds
    if size > min(settings.upload_max_bytes, 10 * 1024 * 1024):
        raise invalid("Workbook Đào tạo vượt giới hạn 10 MB.")
    if not size:
        raise invalid("Workbook không có nội dung.")
    check_excel_size(stream, min(settings.upload_max_expanded_bytes, 50 * 1024 * 1024))
    signatures = {name: columns for name, (_, columns) in STEPS.items()}
    signatures.update({name: (id_column, code) for name, id_column, code in REFERENCES.values()})
    signatures.update({name: (spec.id_field, spec.key) for name, spec in CATALOGS.items()})
    data: WorkbookRows = {}
    budget = min(settings.upload_max_records, MAX_ROWS)
    with closing(load_workbook(stream, read_only=True, data_only=False)) as book:
        if len(book.worksheets) > 100:
            raise invalid("Workbook vượt giới hạn 100 sheet.")
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            sheet.reset_dimensions()
            with closing(sheet.iter_rows()) as rows:
                titles = next(rows, ())
                columns = {
                    header(cell.value): index
                    for index, cell in enumerate(titles)
                    if isinstance(cell.value, str) and cell.data_type not in {"f", "e"}
                }
                matching = [
                    name
                    for name, fields in signatures.items()
                    if all(header(field) in columns for field in fields)
                ]
                if not matching:
                    continue
                # Student/class also match the IDs and codes consumed as enrollment references.
                if len(matching) != 1 or matching[0] in data:
                    raise invalid(
                        f"Sheet {sheet.title} trùng hoặc không xác định được vai trò duy nhất."
                    )
                if len(columns) != sum(bool(cell.value) for cell in titles):
                    raise invalid(
                        f"Sheet {sheet.title}, dòng 1: tiêu đề cột trùng hoặc không hợp lệ."
                    )
                kind = matching[0]
                if kind in STEPS:
                    contract = contract_for(ImportOptions(import_type=STEPS[kind][0]), "academic")
                    wanted = {*signatures[kind], *(field.name for field in contract.fields)}
                else:
                    spec = CATALOGS[kind]
                    wanted = {*signatures[kind], *spec.required, *spec.optional}
                    if spec.parent:
                        wanted.add(CATALOGS[spec.parent].id_field)
                indexes = {
                    field: columns[header(field)] for field in wanted if header(field) in columns
                }
                items = []
                for number, cells in enumerate(rows, start=2):
                    if number > MAX_ROWS + 1 or monotonic() > deadline:
                        raise invalid(f"Sheet {sheet.title} vượt giới hạn kiểm tra workbook.")
                    row = {}
                    for field, index in indexes.items():
                        if index >= len(cells):
                            continue
                        cell = cells[index]
                        if cell.data_type in {"f", "e"}:
                            raise invalid(
                                f"Sheet {sheet.title}, dòng {number}: ô {field} có công thức hoặc lỗi."
                            )
                        if isinstance(cell.value, str) and len(cell.value) > min(
                            4096, settings.upload_max_cell_chars
                        ):
                            raise invalid(f"Sheet {sheet.title}, dòng {number}: ô {field} quá dài.")
                        row[field] = cell.value
                    if any(value is not None and value != "" for value in row.values()):
                        budget -= 1
                        if budget < 0:
                            raise invalid("Workbook vượt số dòng cho phép.")
                        items.append((number, row))
                data[kind] = (sheet.title, items)
    active_steps = [kind for kind in STEPS if kind in data]
    if not active_steps:
        raise invalid("Workbook chưa có sheet nghiệp vụ dùng mã liên kết.")
    required_sheets = {table for kind in active_steps for table in JOINS[kind].values()}
    if missing := required_sheets - data.keys():
        raise invalid(
            "Thiếu sheet tham chiếu của công việc đã chọn: " + ", ".join(sorted(missing)) + "."
        )

    indexes_by_table: dict[str, dict[str, str]] = {}
    for table, id_column, code in (
        *REFERENCES.values(),
        ("student", "student_id", "student_code"),
        ("class", "class_id", "class_code"),
    ):
        if table not in required_sheets:
            continue
        title, rows = data[table]
        lookup: dict[str, str] = {}
        codes: set[str] = set()
        for line, row in rows:
            raw_id = row.get(id_column)
            row_id = str(raw_id).strip() if raw_id is not None else ""
            value = row.get(code)
            if not row_id or not isinstance(value, str) or not value.strip():
                raise invalid(
                    f"Sheet {title}, dòng {line}: thiếu hoặc sai kiểu {id_column}/{code}."
                )
            value = value.strip()
            if row_id in lookup or value in codes:
                raise invalid(f"Sheet {title}, dòng {line}: trùng {id_column} hoặc {code}.")
            lookup[row_id] = value
            codes.add(value)
        indexes_by_table[table] = lookup

    required_catalog: dict[str, dict[str, str]] = {field: {} for field in REFERENCES}
    steps: list[dict[str, Any]] = []
    for kind in active_steps:
        workflow, _ = STEPS[kind]
        title, rows = data[kind]
        if not rows:
            raise invalid(f"Sheet {title} không có dữ liệu.")
        options = ImportOptions(import_type=workflow)
        contract = contract_for(options, "academic")
        field_names = [field.name for field in contract.fields]
        mapping = {name: name for name in field_names}
        output = StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=field_names)
        writer.writeheader()
        seen: set[tuple[Any, ...]] = set()
        for line, raw in rows:
            location = f"Sheet {title}, dòng {line}"
            for field, table in JOINS[kind].items():
                id_column = REFERENCES[field][1] if field in REFERENCES else f"{table}_id"
                raw_id = raw.get(id_column)
                value = indexes_by_table[table].get(str(raw_id).strip())
                if value is None:
                    raise invalid(
                        f"{location}: không tìm thấy {id_column} trong sheet {data[table][0]}."
                    )
                supplied = raw.get(field)
                if supplied is not None and str(supplied).strip() not in {"", value}:
                    raise invalid(f"{location}: {field} không khớp với {id_column}.")
                raw[field] = value
                if field in required_catalog:
                    required_catalog[field].setdefault(value, location)
            try:
                row = normalize_row(contract, raw, mapping, options, str(line))
            except ImportValidationError as exc:
                fields = ", ".join(dict.fromkeys(i["field"] for i in exc.issues))
                raise invalid(
                    f"{location}: cột thiếu giá trị hoặc sai định dạng ({fields})."
                ) from None
            if any(row.get(field) is None for field in REQUIRED_VALUES[kind]):
                raise invalid(
                    f"{location}: thiếu giá trị bắt buộc ({', '.join(REQUIRED_VALUES[kind])})."
                )
            key = tuple(row[field] for field in contract.anchors)
            if key in seen:
                raise invalid(f"{location}: trùng khóa nghiệp vụ trong workbook.")
            seen.add(key)
            writer.writerow(row)
        steps.append(
            {
                "import_type": workflow,
                "label": contract.label,
                "sheet": title,
                "rows": len(rows),
                "csv": output.getvalue(),
            }
        )
    return steps, required_catalog, data


async def preview_workbook(
    file: UploadFile,
    db: AsyncSession,
    user: dict[str, Any],
    *,
    dataset_ids: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Confirm creates only missing references and commits before returning prepared rows."""
    try:
        allowed = upload_domains(user)
        if allowed is not None and "academic" not in allowed:
            raise AppException(
                "Bạn không có quyền nạp dữ liệu Đào tạo.",
                code="UPLOAD_DOMAIN_FORBIDDEN",
                status_code=403,
            )
        if file_type(file.filename)[1] != "EXCEL":
            raise invalid("Hãy chọn tệp Excel .xlsx hoặc .xlsm.")
        try:
            steps, references, data = await run_io(read_plan, file.file)
            catalog = workbook_catalog(data, references)
        except (
            BadZipFile,
            InvalidFileException,
            InputValidationError,
            ParseError,
            OSError,
            ValueError,
        ):
            raise invalid("Không đọc được workbook hoặc tệp vượt giới hạn kiểm tra.") from None
        if dataset_ids is None:
            # Keep the derived records on the server until confirmation.
            checked = await reconcile_catalog(db, catalog, apply=False)
            return {
                "steps": [{k: v for k, v in step.items() if k != "csv"} for step in steps],
                "catalog": checked,
            }

        if set(dataset_ids) != {step["import_type"] for step in steps} or len(
            set(dataset_ids.values())
        ) != len(steps):
            raise invalid("Hãy chọn bộ tiếp nhận riêng cho từng bước trong workbook.")

        async with db.begin_nested():
            # The Gold writer uses the same lock, including for shared open admission periods.
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended('gold.business.sync',0))")
            )
            checked = await reconcile_catalog(db, catalog, apply=False)
            if checked["conflicts"]:
                raise AppException(
                    "Có xung đột danh mục. Chưa tạo mục nào.",
                    code=ISSUE_CODE,
                    status_code=409,
                    details={"issues": checked["conflicts"]},
                )
            for workflow, dataset_id in sorted(dataset_ids.items(), key=lambda pair: pair[1]):
                _, dataset = await upload_target(
                    db, dataset_id, "CSV", str(user.get("sub", ""))[:100], allowed_domains=allowed
                )
                if dataset.domain != "academic" or workflow not in (
                    dataset.upload_import_types or []
                ):
                    raise invalid(
                        f"Bộ dữ liệu được chọn không hỗ trợ bước {contract_for(ImportOptions(import_type=workflow), 'academic').label}."
                    )
            checked = await reconcile_catalog(db, catalog, apply=True)
            if checked["conflicts"]:
                raise AppException(
                    "Có xung đột danh mục. Chưa tạo mục nào.",
                    code=ISSUE_CODE,
                    status_code=409,
                    details={"issues": checked["conflicts"]},
                )
        await db.commit()
        return {
            "steps": [{**step, "dataset_id": dataset_ids[step["import_type"]]} for step in steps],
            "catalog": checked,
        }
    finally:
        await file.close()
