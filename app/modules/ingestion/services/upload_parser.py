"""Options and file type validation used by preview and upload."""

from __future__ import annotations

import codecs
import re
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.exceptions import AppException


class UploadParser(BaseModel):
    """Nhận lựa chọn cách đọc file; không nhận đường dẫn hoặc thông tin kết nối."""

    model_config = ConfigDict(extra="forbid")
    delimiter: str = Field(default=",", min_length=1, max_length=1)
    encoding: str = Field(default="utf-8", min_length=1, max_length=100)
    quote_char: str = Field(default='"', min_length=1, max_length=1)
    sheet_name: str | None = Field(default=None, min_length=1, max_length=200)
    sheet_names: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(
        default=None, min_length=2, max_length=50
    )
    header_row: int = Field(default=1, ge=1)
    skip_rows: int = Field(default=0, ge=0)

    def options(self, source_type: str) -> dict[str, Any]:
        if self.sheet_names and (
            source_type != "EXCEL"
            or self.sheet_name
            or len(set(self.sheet_names)) != len(self.sheet_names)
        ):
            raise ValueError("INVALID_SHEET_SELECTION")
        if source_type == "CSV":
            codecs.lookup(self.encoding)
            if self.delimiter in {"\r", "\n", "\x00", self.quote_char} or self.quote_char in {
                "\r",
                "\n",
                "\x00",
            }:
                raise ValueError("INVALID_CSV_OPTIONS")
            return {
                "delimiter": self.delimiter,
                "encoding": self.encoding,
                "quote_char": self.quote_char,
                "has_header": True,
                "skip_rows": self.skip_rows,
            }
        return {
            "sheet_name": self.sheet_name,
            "header_row": self.header_row,
            "skip_rows": self.skip_rows,
            **({"sheet_names": self.sheet_names} if self.sheet_names else {}),
        }


def parse_options(raw: str, source_type: str) -> dict[str, Any]:
    try:
        return UploadParser.model_validate_json(raw).options(source_type)
    except (ValueError, LookupError, ValidationError):
        raise AppException(
            "Cách đọc file không hợp lệ", code="UPLOAD_PARSER_INVALID", status_code=422
        ) from None


def file_type(filename: str | None) -> tuple[str, str]:
    # Giữ tên gốc khi an toàn; không nhận đường dẫn con hoặc tên có thể thoát khỏi thư mục.
    if not filename or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}", filename):
        raise AppException(
            "Tên file chỉ được chứa chữ không dấu, số, dấu gạch và dấu chấm",
            code="UPLOAD_FILENAME_INVALID",
            status_code=422,
        )
    extension = Path(filename).suffix.lower()
    if extension not in {".csv", ".xlsx", ".xlsm"}:
        raise AppException(
            "Chỉ hỗ trợ CSV, XLSX và XLSM", code="UPLOAD_FILE_TYPE_UNSUPPORTED", status_code=415
        )
    return filename, "CSV" if extension == ".csv" else "EXCEL"
