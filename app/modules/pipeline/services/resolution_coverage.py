"""Bản sửa phải giữ lại các dòng đúng của file gốc khi lần nạp gốc chưa xuất bản được dòng nào.

Lần nạp có dòng lỗi mà không được xuất bản một phần thì cả file bị chặn: các dòng đúng chỉ còn
nằm trong file Bronze của lần nạp đó. Silver ghép bản sửa vào snapshot đang dùng, nên nếu bản
sửa chỉ gồm dòng đã sửa thì các dòng đúng của file gốc không bao giờ vào kho. Kiểm tra này so
bản sửa với file gốc trước khi nhận báo cáo sửa.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import create_engine, text

from app.modules.pipeline.services.source_cleaning import _job_context, read_bronze_snapshot
from app.modules.pipeline.services.source_profiles import SourceProfile

if TYPE_CHECKING:
    from sqlalchemy.engine import URL, Engine

    from app.modules.ingestion.contracts.readers import ReadResult

PUBLISHED = ("PUBLISHED", "PUBLISHED_WITH_QUARANTINE")
SAMPLE_LIMIT = 10


@dataclass(frozen=True)
class ResolutionCoverage:
    required: bool
    mode: Literal["key", "row"] | None = None
    missing: int = 0
    samples: tuple[str, ...] = ()


def _cell(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _bronze(engine: Engine, job_id: int) -> ReadResult:
    context = _job_context(engine, job_id)
    # Đọc theo đúng cách đã đọc lúc nạp, không gắn lại cấu hình làm sạch của lần chạy khác.
    context["parser_options"] = context["output"]["parser_options"]
    context["configuration"] = context["output"]["parser_options"]
    return read_bronze_snapshot(context)


def _project(parsed: ReadResult, columns: list[str]) -> list[tuple[str, ...]]:
    index = {name: position for position, name in enumerate(parsed.columns)}
    if any(name not in index for name in columns):
        raise ValueError("RESOLUTION_LAYOUT_MISMATCH")
    return [tuple(_cell(row[index[name]]) for name in columns) for row in parsed.rows]


def _label(values: tuple[str, ...]) -> str:
    return " | ".join(values)


def compare_rows(
    original: ReadResult,
    fix: ReadResult,
    *,
    quarantined: set[str],
    key: list[str],
    mapped: list[str],
) -> ResolutionCoverage:
    """Tìm các dòng không bị cách ly của file gốc mà bản sửa không còn giữ."""
    columns = key or mapped
    # Hồ sơ cách ly lưu đúng vị trí dòng mà reader trả về cho từng dòng của file.
    good = [
        values
        for values, locator in zip(
            _project(original, columns), original.record_locators, strict=True
        )
        if locator not in quarantined
    ]
    supplied = _project(fix, columns)
    if key:
        present = set(supplied)
        missing = list(dict.fromkeys(values for values in good if values not in present))
    else:
        # Không có khóa nguồn: mỗi dòng đúng của file gốc phải có mặt nguyên vẹn trong bản sửa.
        remaining = Counter(supplied)
        missing = []
        for values in good:
            if remaining[values]:
                remaining[values] -= 1
            else:
                missing.append(values)
    return ResolutionCoverage(
        required=True,
        mode="key" if key else "row",
        missing=len(missing),
        samples=tuple(_label(values) for values in missing[:SAMPLE_LIMIT]),
    )


def resolution_coverage(
    engine: Engine, *, original_job_id: int, fix_job_id: int
) -> ResolutionCoverage:
    """So bản sửa với các dòng không bị cách ly của file gốc khi file gốc bị chặn hoàn toàn."""
    with engine.connect() as connection:
        runs = (
            connection.execute(
                text("""
                SELECT run_id, publication_status, profile_evidence
                FROM app.cleaning_run WHERE ingestion_job_id=:job_id
                ORDER BY started_at DESC
                """),
                {"job_id": original_job_id},
            )
            .mappings()
            .all()
        )
        if not runs or any(run["publication_status"] in PUBLISHED for run in runs):
            # Dòng đúng của file gốc đã vào kho, hoặc file gốc chưa từng làm sạch.
            return ResolutionCoverage(required=False)
        latest = runs[0]
        quarantined = set(
            connection.execute(
                text("SELECT locator FROM app.quarantine_record WHERE cleaning_run_id=:run_id"),
                {"run_id": latest["run_id"]},
            ).scalars()
        )
    definition = (latest["profile_evidence"] or {}).get("definition")
    if not definition:
        raise ValueError("RESOLUTION_PROFILE_EVIDENCE_REQUIRED")
    profile = SourceProfile.model_validate(definition)
    mapped = list(profile.field_mapping.values())
    key = [
        profile.field_mapping.get(name, name)
        for name in profile.source_schema["entities"][profile.entity]["primary_key"]
    ]

    return compare_rows(
        _bronze(engine, original_job_id),
        _bronze(engine, fix_job_id),
        quarantined=quarantined,
        key=key,
        mapped=mapped,
    )


def resolution_coverage_for(
    url: URL, *, original_job_ids: list[int], fix_job_id: int
) -> list[ResolutionCoverage]:
    """Chạy kiểm tra trên kết nối riêng để đọc Bronze mà không giữ phiên bất đồng bộ của API."""
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"),
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
    try:
        return [
            resolution_coverage(engine, original_job_id=job_id, fix_job_id=fix_job_id)
            for job_id in original_job_ids
        ]
    finally:
        engine.dispose()
