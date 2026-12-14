from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from app.modules.ingestion.mapping_engine import normalized_name

from .contract import ReadRequest, ReadResult

SUPPORTED_EXCEL_SUFFIXES = {".xlsx", ".xlsm"}


class ExcelReader:
    """Đọc dữ liệu Excel bằng openpyxl."""

    def read(self, request: ReadRequest) -> ReadResult:
        """Đọc một sheet trong file Excel local và chuẩn hóa về ReadResult."""

        # 1. Reader này chỉ xử lý nguồn Excel.
        # Dùng upper() để caller truyền "excel" hay "EXCEL" đều đọc được.
        if request.source_type.upper() != "EXCEL":
            raise ValueError("Source type phải là EXCEL")

        # 2. location là đường dẫn file Excel hoặc thư mục chứa file Excel.
        if not request.location:
            raise ValueError("Location không được để trống")

        # 3. Lấy cấu hình parser từ data_source.configuration.
        # sheet_name: sheet cần đọc; header_row: dòng header; skip_rows: số dòng metadata bỏ qua.
        config = request.configuration

        sheet_names = config.get("sheet_names") or [_required_text(config, "sheet_name")]
        header_row = _required_int(config, "header_row", minimum=1)
        skip_rows = _required_int(config, "skip_rows", minimum=0)

        # 4. Xác định đường dẫn file cần đọc.
        # Reader này chỉ đọc file local; S3/HTTP sẽ cần reader riêng.
        if "://" in request.location:
            raise ValueError("ExcelReader hiện chỉ hỗ trợ file local")

        path = Path(request.location).expanduser()

        if path.is_dir():
            if not request.source_table:
                raise ValueError("Thiếu source_table")

            # Khi location là thư mục, source_table phải là tên file trực tiếp.
            # Không nhận đường dẫn con để tránh đọc nhầm file ngoài thư mục nguồn.
            if Path(request.source_table).name != request.source_table:
                raise ValueError("source_table không hợp lệ")

            path = path / request.source_table

        elif request.source_table and path.name != request.source_table:
            raise ValueError("source_table không khớp với location")

        if not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy file Excel: {path}")

        if path.suffix.lower() not in SUPPORTED_EXCEL_SUFFIXES:
            raise ValueError("Chỉ hỗ trợ file .xlsx và .xlsm")

        # Đọc công thức tường minh: kết quả lưu đệm có thể thiếu hoặc đã cũ.
        workbook = load_workbook(
            filename=path,
            read_only=True,
            data_only=False,
        )

        try:
            columns: list[str] = []
            rows = []
            locators = []
            for name in sheet_names:
                if name not in workbook.sheetnames:
                    raise ValueError(f"Không tìm thấy sheet: {name}")
                sheet = workbook[name]
                sheet.reset_dimensions()
                with closing(sheet.iter_rows()) as iterator:
                    rows_to_skip = skip_rows + header_row - 1
                    for _ in range(rows_to_skip):
                        next(iterator, None)
                    cells = next(iterator, ())
                    if any(cell.data_type in {"f", "e"} for cell in cells):
                        raise ValueError("EXCEL_UNSUPPORTED_HEADER_CELL")
                    sheet_columns = excel_column_names(tuple(cell.value for cell in cells))
                    if not sheet_columns or any(not col for col in sheet_columns):
                        raise ValueError("Header chứa tên cột trống")
                    if len(sheet_columns) != len(set(sheet_columns)):
                        raise ValueError("Header chứa tên cột trùng nhau")
                    if not columns:
                        columns = sheet_columns
                    order = list(range(len(columns)))
                    if len(sheet_names) > 1:
                        layouts = config.get("sheet_layouts")
                        positions = {
                            key: i
                            for i, key in enumerate(
                                sheet_columns if layouts else map(normalized_name, sheet_columns)
                            )
                        }
                        keys = (
                            layouts[name] if layouts else [normalized_name(col) for col in columns]
                        )
                        if (
                            len(positions) != len(sheet_columns)
                            or len(set(keys)) != len(keys)
                            or set(positions) != set(keys)
                        ):
                            raise ValueError("IMPORT_SHEET_LAYOUT_MISMATCH")
                        order = [positions[key] for key in keys]
                    for row_number, row in enumerate(iterator, start=rows_to_skip + 2):
                        for cell in row:
                            if cell.data_type in {"f", "e"}:
                                code = (
                                    "EXCEL_FORMULA_UNSUPPORTED"
                                    if cell.data_type == "f"
                                    else "EXCEL_CELL_ERROR"
                                )
                                raise ValueError(
                                    f"{code}: row={row_number}, cell={cell.coordinate}"
                                )
                        if any(cell.value is not None for cell in row[len(columns) :]):
                            raise ValueError(f"EXCEL_UNNAMED_COLUMN: row={row_number}")
                        values = tuple(row[i].value if i < len(row) else None for i in order)
                        if any(value is not None for value in values):
                            rows.append(values)
                            locators.append(f"sheet:{name}:row:{row_number}")
            return ReadResult(
                columns=columns,
                rows=rows,
                source_table=request.source_table or path.name,
                record_locators=tuple(locators),
                workbook_epoch="1904" if workbook.epoch.year == 1904 else "1900",
            )
        finally:
            workbook.close()


def _required_text(config: dict[str, Any], key: str) -> str:
    """Lấy một field cấu hình dạng chuỗi và báo lỗi nếu thiếu hoặc rỗng."""

    value = config.get(key)

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} không hợp lệ")

    return value.strip()


def _required_int(config: dict[str, Any], key: str, *, minimum: int) -> int:
    """Lấy một field cấu hình dạng int và kiểm tra giá trị nhỏ nhất."""

    value = config.get(key)

    # bool là subclass của int trong Python, nên cần loại riêng True/False.
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{key} phải >= {minimum}")

    return value


def excel_column_names(values: tuple[Any, ...]) -> list[str]:
    """Chuyển dòng header trong Excel thành danh sách tên cột sạch."""

    columns = [str(value).strip() if value is not None else "" for value in values]

    # Bỏ các ô header trống ở cuối vì chúng thường chỉ là vùng Excel dư.
    while columns and not columns[-1]:
        columns.pop()

    return columns
