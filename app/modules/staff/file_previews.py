"""HTTP contracts for bounded reads of Staff file artifacts."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Cell = str | int | float | bool | date | datetime | time | timedelta | None
RecordState = Literal["VALID", "NORMALIZED", "MERGED", "NEEDS_CORRECTION"]


class PreviewQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=25, ge=1, le=100)
    search: str | None = Field(default=None, max_length=150)
    # Older File Explorer clients can use a zero-based window.
    limit: int | None = Field(default=None, ge=1, le=100)
    offset: int | None = Field(default=None, ge=0, le=1_000_000)

    @property
    def window(self) -> tuple[int, int]:
        size = self.limit or self.page_size
        return (self.offset if self.offset is not None else (self.page - 1) * size, size)


class SourcePreviewQuery(PreviewQuery):
    sheet: str | None = Field(default=None, min_length=1, max_length=128)


class NormalizedPreviewQuery(PreviewQuery):
    status: RecordState | None = None


class Pagination(BaseModel):
    page: int
    page_size: int
    offset: int
    total_rows: int
    total_pages: int


class Sheet(BaseModel):
    name: str
    kind: Literal["DATA", "INSTRUCTIONS", "SKIPPED", "UNKNOWN"]
    visibility: Literal["visible", "hidden", "veryHidden"] = "visible"
    header_row: int | None = None


class SourceColumn(BaseModel):
    index: int
    name: str | None
    redacted: bool


class SourceRow(BaseModel):
    row_number: int
    values: list[Cell]
    redacted_columns: list[int]


class SourcePreview(BaseModel):
    filename: str
    sheets: list[Sheet]
    sheet: str
    columns: list[SourceColumn]
    rows: list[SourceRow]
    pagination: Pagination


class BusinessColumn(BaseModel):
    field: str
    label: str


class SourceLocation(BaseModel):
    sheet: str | None = None
    row_number: int | None = None
    record_number: int | None = None


class ProcessingIssue(BaseModel):
    code: str
    level: Literal["ERROR", "WARNING", "INFO"]
    reason: str
    field: str | None = None
    label: str | None = None
    rule: str | None = None
    before: Cell = None
    after: Cell = None
    related_source: SourceLocation | None = None
    verification: Literal["RECORDED", "NOT_RECORDED"] = "NOT_RECORDED"


class NormalizedRow(BaseModel):
    status: RecordState
    source: SourceLocation
    values: dict[str, Cell]
    issues: list[ProcessingIssue]


class NormalizedPreview(BaseModel):
    filename: str
    state: Literal[
        "NOT_PROCESSED", "PROCESSING", "FAILED", "NO_DATA", "EVIDENCE_UNAVAILABLE", "AVAILABLE"
    ]
    records_available: bool
    report_available: bool
    valid_rows: int | None = None
    merged_rows: int | None = None
    rows_to_fix: int | None = None
    columns: list[BusinessColumn]
    rows: list[NormalizedRow]
    issues: list[ProcessingIssue]
    pagination: Pagination


class PreviewError(BaseModel):
    code: str
    message: str
    details: dict
    request_id: str | None


class PreviewErrorResponse(BaseModel):
    success: Literal[False]
    error: PreviewError
