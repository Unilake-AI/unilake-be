"""Read selected source records in bounded batches for reference preflight."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import closing
from io import TextIOWrapper
from itertools import islice
from time import monotonic
from typing import TYPE_CHECKING, Any

from openpyxl import load_workbook

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.ingestion.schemas import UploadFileLayout
from app.modules.ingestion.services.input_validator import csv_records
from app.modules.ingestion.validation import CSVOptions

if TYPE_CHECKING:
    from typing import BinaryIO


def scan_reference_rows(
    stream: BinaryIO,
    source_type: str,
    parser: dict[str, Any],
    layout: UploadFileLayout,
    columns: set[str],
) -> Generator[UploadFileLayout]:
    started = monotonic()
    stream.seek(0)

    def budget() -> None:
        if monotonic() - started > settings.upload_timeout_seconds:
            raise AppException(
                "Tệp vượt thời gian kiểm tra.", code="RESOURCE_LIMIT_EXCEEDED", status_code=422
            )

    def rows() -> Generator[tuple[str | None, int, tuple[Any, ...]]]:
        if source_type == "CSV":
            reader_options = CSVOptions.model_validate({"kind": "CSV", **parser})
            wrapper = TextIOWrapper(stream, encoding=reader_options.encoding, newline="")
            try:
                reader = csv_records(wrapper, reader_options, budget)
                next(reader, None)
                for row in reader:
                    yield None, reader.line_num, tuple(row)
            finally:
                wrapper.detach()
            return
        with closing(load_workbook(stream, read_only=True, data_only=False)) as book:
            names = list(layout.sheet_layouts) or ([layout.sheet_name] if layout.sheet_name else [])
            for name in names:
                sheet = book[name]
                sheet.reset_dimensions()
                header_line = parser["skip_rows"] + parser["header_row"]
                with closing(sheet.iter_rows(min_row=header_line, values_only=True)) as source:
                    headers = next(source, ())
                    aligned = layout.sheet_layouts.get(name, layout.columns)
                    positions = {
                        str(value).strip(): i
                        for i, value in enumerate(headers)
                        if value is not None
                    }
                    selected = [positions[column] for column in aligned]
                    for number, raw in enumerate(source, header_line + 1):
                        if any(value is not None for value in raw):
                            yield (
                                name,
                                number,
                                tuple(raw[i] if i < len(raw) else None for i in selected),
                            )
                        budget()

    indices = [index for index, column in enumerate(layout.columns) if column in columns]
    with closing(rows()) as source:
        count = 0
        while batch := list(islice(source, 500)):
            count += len(batch)
            budget()
            if count > settings.upload_max_records:
                raise AppException(
                    "Tệp vượt giới hạn số dòng.", code="RESOURCE_LIMIT_EXCEEDED", status_code=422
                )
            yield UploadFileLayout(
                columns=layout.columns,
                sheet_name=layout.sheet_name,
                sample_locations=[(sheet, number) for sheet, number, _ in batch],
                sample=[
                    tuple(
                        row[index] if index in indices and index < len(row) else None
                        for index in range(len(layout.columns))
                    )
                    for _, _, row in batch
                ],
            )
