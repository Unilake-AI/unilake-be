"""Biến lỗi theo dòng ở bước đồng bộ nghiệp vụ thành hồ sơ cách ly và yêu cầu sửa lỗi.

Silver chỉ cách ly được những gì hồ sơ làm sạch biết. Một số xung đột (ví dụ hai dòng cùng mã
học phần nhưng khác tên) chỉ lộ ra khi đồng bộ vào bảng nghiệp vụ. Trước đây lượt đồng bộ chỉ
ghi BLOCKED nên không có hồ sơ cách ly, Data Admin không tạo được yêu cầu và người nạp không
được báo. Module này ghi các dòng đó thành hồ sơ cách ly của lần làm sạch đã tạo snapshot rồi
dùng lại luồng tự trả lỗi về người nạp. Lượt đồng bộ vẫn giữ BLOCKED như trước.
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import insert, select, text

from app.modules.pipeline.cleaning.quarantine import file_parser_options
from app.modules.pipeline.models import QUARANTINE_RECORDS
from app.repositories.upload_auto_return_repo import auto_return_quarantine

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

# Chỉ các lỗi gắn được với một dòng nguồn cụ thể mới chuyển thành hồ sơ cách ly.
ROW_SYNC_CODES = frozenset({"IMPORT_CONFLICTING_ROWS"})
STAGE = "BUSINESS_SYNC"
SOURCE_KEYS = (
    "parser_fingerprint",
    "columns_fingerprint",
    "source_system_id",
    "data_source_id",
    "dataset_id",
)
_SHEET_ROW = re.compile(r"^sheet:.+:row:(\d+)$")
_LINE = re.compile(r"^line:(\d+)$")
_RECORD = re.compile(r"^record:(\d+)$")


def row_conflicts(report: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """Gom lỗi xung đột theo dòng; cả dòng sau lẫn dòng gốc đều cần người nạp xem lại."""
    by_locator: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[str, str, str | None, tuple[str, ...]]] = set()

    def add(locator: str, item: dict[str, Any], related: list[str]) -> None:
        key = (locator, item["code"], item.get("field"), tuple(related))
        if key in seen:
            return
        seen.add(key)
        by_locator[locator].append(
            {
                "code": item["code"],
                "field": item.get("field"),
                "column": item.get("column"),
                "entity": item.get("entity"),
                "stage": STAGE,
                "severity": "ERROR",
                "disposition": "QUARANTINED",
                "related_locators": related,
            }
        )

    for item in (report or {}).get("issues") or []:
        if item.get("code") not in ROW_SYNC_CODES or not _is_row(item.get("locator")):
            continue
        related = [p for p in item.get("previous_locators") or [] if _is_row(p)]
        add(item["locator"], item, related)
        for previous in related:
            add(previous, item, [item["locator"]])
    return dict(by_locator)


def record_position(locator: str) -> int:
    """Vị trí dự kiến trong tệp Bronze; trình đọc hồ sơ đối chiếu lại bằng locator."""
    if match := _RECORD.match(locator):
        return max(int(match.group(1)), 1)
    match = _SHEET_ROW.match(locator) or _LINE.match(locator)
    return max(int(match.group(1)) - 1, 1) if match else 1


def build_quarantine_source(
    output: dict[str, Any] | None,
    source_type: str | None,
    file_name: str | None,
    provenance: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Dựng lại bằng chứng nguồn giống lần làm sạch, từ job nạp và lineage của snapshot."""
    output = output or {}
    provenance = provenance or {}
    kind = output.get("source_type") or source_type
    parser = output.get("parser_options")
    required = (output.get(key) for key in ("uri", "version_id", "sha256", "size_bytes"))
    if (
        not all(value is not None for value in required)
        or not kind
        or not file_name
        or not isinstance(parser, dict)
        or any(provenance.get(key) in (None, "") for key in SOURCE_KEYS)
    ):
        return None
    return {
        "uri": output["uri"],
        "version_id": output["version_id"],
        "sha256": output["sha256"],
        "size_bytes": output["size_bytes"],
        "source_type": kind,
        "file_name": file_name,
        "parser_options": file_parser_options(kind, parser),
        **{key: provenance[key] for key in SOURCE_KEYS},
    }


def lineage_provenance(manifest: dict[str, Any]) -> dict[str, Any] | None:
    for artifact in (manifest.get("entities") or {}).values():
        for batch in artifact.get("lineage") or []:
            if batch.get("provenance"):
                return batch["provenance"]
    return None


def quarantine_sync_conflicts(
    conn: Connection,
    job: dict[str, Any],
    report: dict[str, Any] | None,
    load_provenance: Callable[[], dict[str, Any] | None],
) -> dict[str, Any]:
    """Ghi hồ sơ cách ly cho các dòng xung đột rồi tự trả về người nạp; không đổi lượt đồng bộ."""
    by_locator = row_conflicts(report)
    if not by_locator:
        return {"status": "SKIPPED", "reason": "NO_ROW_LEVEL_CONFLICTS"}
    savepoint = conn.begin_nested()
    try:
        result = _quarantine(conn, job, by_locator, load_provenance)
    except Exception:
        savepoint.rollback()
        logger.exception("Không ghi được hồ sơ cách ly từ lượt đồng bộ %s", job.get("gold_job_id"))
        return {"status": "FAILED", "reason": "SYNC_QUARANTINE_FAILED"}
    savepoint.commit()
    return result


def _quarantine(
    conn: Connection,
    job: dict[str, Any],
    by_locator: dict[str, list[dict[str, Any]]],
    load_provenance: Callable[[], dict[str, Any] | None],
) -> dict[str, Any]:
    run = (
        conn.execute(
            text("""
                SELECT c.run_id, c.quarantine_source, j.output, j.source_table, ds.source_type
                FROM app.cleaning_run c
                JOIN app.ingestion_job j ON j.ingestion_job_id=c.ingestion_job_id
                JOIN app.data_source ds ON ds.data_source_id=j.data_source_id
                WHERE c.silver_snapshot_id=:silver_snapshot_id AND j.dataset_id=:dataset_id
                    AND c.publication_status IN ('PUBLISHED','PUBLISHED_WITH_QUARANTINE')
                ORDER BY c.finished_at DESC NULLS LAST, c.run_id DESC
                LIMIT 1
                FOR UPDATE OF c
            """),
            job,
        )
        .mappings()
        .first()
    )
    if run is None:
        return {"status": "SKIPPED", "reason": "CLEANING_RUN_NOT_FOUND"}
    run_id = run["run_id"]
    if run["quarantine_source"] is None:
        output = run["output"]
        source = build_quarantine_source(
            json.loads(output) if isinstance(output, str) else output,
            run["source_type"],
            run["source_table"],
            load_provenance(),
        )
        if source is None:
            return {"status": "SKIPPED", "reason": "QUARANTINE_SOURCE_UNAVAILABLE"}
        conn.execute(
            text(
                "UPDATE app.cleaning_run SET quarantine_source=CAST(:source AS json) "
                "WHERE run_id=:run_id"
            ),
            {"source": json.dumps(source), "run_id": run_id},
        )
    existing = set(
        conn.scalars(
            select(QUARANTINE_RECORDS.c.locator).where(
                QUARANTINE_RECORDS.c.cleaning_run_id == run_id
            )
        )
    )
    records = [
        {
            "record_id": str(uuid4()),
            "cleaning_run_id": run_id,
            "locator": locator,
            "record_position": record_position(locator),
            "issues": issues,
            "error_codes": sorted({item["code"] for item in issues}),
        }
        for locator, issues in sorted(by_locator.items(), key=lambda pair: _order(pair[0]))
        if locator not in existing
    ]
    if records:
        conn.execute(insert(QUARANTINE_RECORDS), records)
    summary = (
        f"Có {len(by_locator)} dòng trùng khóa nghiệp vụ nhưng khác nội dung nên cả tệp chưa "
        "được lưu vào hệ thống. Sửa các dòng này rồi nộp lại tệp."
    )
    return {
        "status": "QUARANTINED",
        "cleaning_run_id": run_id,
        "records": len(records),
        "upload_return": auto_return_quarantine(conn, run_id, summary=summary),
    }


def _is_row(locator: Any) -> bool:
    return isinstance(locator, str) and bool(locator.strip()) and locator not in {"*", "batch"}


def _order(locator: str) -> tuple[int, str]:
    return (record_position(locator), locator)
