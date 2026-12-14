"""Mart `gold.academic_entity_counts`: số thực thể Đào tạo theo mã nghiệp vụ không trùng.

Mỗi file Đào tạo được công bố thành một scope Gold riêng, nên cộng `record_count` giữa các
scope sẽ đếm trùng khi cùng một danh sách (vd 100 sinh viên) được tải lên nhiều lần. Mart này
đọc bản ghi chi tiết của mọi scope academic đang active và đã đồng bộ, rồi đếm mã không trùng
theo phòng sở hữu dữ liệu.

Chạy thủ công: ``python -m app.modules.pipeline.services.gold_academic_entity_counts [--force]``
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from app.modules.pipeline.services.gold_course_performance_mart import (
    _INSERT_SNAPSHOT_SQL,
    _MARK_PUBLISHED_SQL,
    _SUPERSEDE_PREVIOUS_SQL,
    _SWITCH_ACTIVE_SQL,
)
from app.modules.pipeline.services.gold_course_performance_refresh import (
    _ACTIVE_MART_SQL,
    _ACTIVE_SOURCES_SQL,
    load_source_records,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from sqlalchemy.engine import Connection, Engine

    from app.modules.pipeline.repositories.silver_storage import SilverObjectStore

logger = logging.getLogger(__name__)

MART_NAME = "gold.academic_entity_counts"
RECIPE_VERSION = "academic-entity-counts-v1"

# Mã nghiệp vụ xác định một thực thể; bản ghi thiếu mã không được đếm.
ENTITY_KEY_FIELDS: dict[str, tuple[str, ...]] = {
    "student": ("student_code",),
    "course": ("course_code",),
    "class": ("class_code",),
    "semester": ("semester_code",),
    "enrollment": ("student_code", "class_code"),
    "faculty": ("faculty_code",),
    "major": ("major_code",),
    "program": ("program_code",),
}

_IMPORT_ENTITY = re.compile(r"^import_academic_(?P<name>[a-z_]+?)_v\d+$")


def countable_entity(name: str) -> str | None:
    """`import_academic_student_v1` -> `student`; entity không đếm được -> None."""
    match = _IMPORT_ENTITY.fullmatch(name)
    base = match["name"] if match else name
    return base if base in ENTITY_KEY_FIELDS else None


def entity_key(entity: str, record: Mapping[str, Any]) -> str | None:
    parts: list[str] = []
    for field_name in ENTITY_KEY_FIELDS[entity]:
        value = record.get(field_name)
        text_value = str(value).strip() if value is not None else ""
        if not text_value:
            return None
        parts.append(text_value)
    return "|".join(parts)


@dataclass(frozen=True)
class EntityCountRow:
    entity: str
    distinct_count: int
    source_upload_count: int


@dataclass(frozen=True)
class EntityCountBuild:
    mart_snapshot_id: str
    rows: tuple[EntityCountRow, ...]
    source_gold_snapshot_ids: tuple[str, ...]
    source_dataset_ids: tuple[int, ...]
    source_manifest_refs: tuple[dict[str, Any], ...]
    quality_limitations: tuple[str, ...]


@dataclass(frozen=True)
class EntityCountOutcome:
    owner_department_id: int
    status: str  # PUBLISHED | UNCHANGED | SOURCES_CHANGED
    mart_snapshot_id: str | None = None
    row_count: int = 0


def build_entity_counts(
    sources: Iterable[tuple[Mapping[str, Any], Mapping[str, list[dict[str, Any]]]]],
) -> EntityCountBuild:
    """Đếm mã không trùng từ (nguồn, bản ghi theo entity) của một phòng."""
    keys: dict[str, set[str]] = defaultdict(set)
    uploads: dict[str, int] = defaultdict(int)
    skipped: dict[str, int] = defaultdict(int)
    job_ids: list[str] = []
    dataset_ids: set[int] = set()
    manifest_refs: list[dict[str, Any]] = []
    for source, records_by_entity in sources:
        job_ids.append(str(source["job_id"]))
        dataset_ids.add(int(source["dataset_id"]))
        ref = source["source_manifest_ref"]
        manifest_refs.append(json.loads(ref) if isinstance(ref, str) else dict(ref))
        for entity, records in records_by_entity.items():
            uploads[entity] += 1
            for record in records:
                key = entity_key(entity, record)
                if key is None:
                    skipped[entity] += 1
                else:
                    keys[entity].add(key)

    rows = tuple(
        EntityCountRow(entity, len(keys[entity]), uploads[entity]) for entity in sorted(uploads)
    )
    limitations = [
        "Số lượng được đếm theo mã không trùng trên mọi file đã công bố; "
        "một mã xuất hiện ở nhiều file chỉ được tính một lần."
    ]
    if skipped:
        detail = ", ".join(f"{entity}: {n}" for entity, n in sorted(skipped.items()))
        limitations.append(f"Bỏ qua bản ghi thiếu mã nghiệp vụ ({detail}).")
    return EntityCountBuild(
        mart_snapshot_id=str(uuid.uuid4()),
        rows=rows,
        source_gold_snapshot_ids=tuple(sorted(job_ids)),
        source_dataset_ids=tuple(sorted(dataset_ids)),
        source_manifest_refs=tuple(manifest_refs),
        quality_limitations=tuple(limitations),
    )


_INSERT_ROW_SQL = """
    INSERT INTO gold.academic_entity_count_history (
        mart_snapshot_id, owner_department_id, entity, distinct_count, source_upload_count
    ) VALUES (
        :mart_snapshot_id, :owner_department_id, :entity, :distinct_count, :source_upload_count
    )
"""


def publication_statements(
    *, owner_department_id: int, build: EntityCountBuild, now: datetime
) -> list[tuple[str, dict[str, Any]]]:
    """Các câu lệnh công bố một snapshot; chạy trong cùng một transaction."""
    snapshot_id = build.mart_snapshot_id
    scope = {
        "mart_name": MART_NAME,
        "owner_department_id": owner_department_id,
        "mart_snapshot_id": snapshot_id,
    }
    statements: list[tuple[str, dict[str, Any]]] = [
        (
            _INSERT_SNAPSHOT_SQL,
            {
                **scope,
                "recipe_version": RECIPE_VERSION,
                "source_gold_snapshot_ids": json.dumps(list(build.source_gold_snapshot_ids)),
                "source_dataset_ids": json.dumps(list(build.source_dataset_ids)),
                "source_manifest_refs": json.dumps(list(build.source_manifest_refs)),
                "row_count": len(build.rows),
                "quality_limitations": json.dumps(list(build.quality_limitations)),
                "created_at": now,
            },
        )
    ]
    statements.extend(
        (
            _INSERT_ROW_SQL,
            {
                "mart_snapshot_id": snapshot_id,
                "owner_department_id": owner_department_id,
                "entity": row.entity,
                "distinct_count": row.distinct_count,
                "source_upload_count": row.source_upload_count,
            },
        )
        for row in build.rows
    )
    statements.append((_SUPERSEDE_PREVIOUS_SQL, scope))
    statements.append((_MARK_PUBLISHED_SQL, {"published_at": now, "mart_snapshot_id": snapshot_id}))
    statements.append((_SWITCH_ACTIVE_SQL, {**scope, "updated_at": now}))
    return statements


def _source_entities(source: Mapping[str, Any]) -> frozenset[str]:
    counts = source.get("entity_counts") or {}
    if isinstance(counts, str):
        counts = json.loads(counts)
    return frozenset(e for name in counts if (e := countable_entity(name)) is not None)


def _sources_by_department(conn: Connection) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in conn.execute(text(_ACTIVE_SOURCES_SQL)).mappings():
        source = dict(row)
        if _source_entities(source):
            grouped[int(source["owner_department_id"])].append(source)
    return grouped


def _active_fingerprints(conn: Connection) -> dict[int, tuple[str, list[str]]]:
    result: dict[int, tuple[str, list[str]]] = {}
    for row in conn.execute(text(_ACTIVE_MART_SQL), {"mart_name": MART_NAME}).mappings():
        ids = row["source_gold_snapshot_ids"]
        if isinstance(ids, str):
            ids = json.loads(ids)
        result[int(row["owner_department_id"])] = (str(row["recipe_version"]), sorted(ids or []))
    return result


def _refresh_department(
    engine: Engine, store: SilverObjectStore, department_id: int, sources: list[dict[str, Any]]
) -> EntityCountOutcome:
    job_ids = sorted(str(s["job_id"]) for s in sources)
    build = build_entity_counts(
        (source, load_source_records(store, source, countable_entity)) for source in sources
    )
    with engine.begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": f"{MART_NAME}:{department_id}"},
        )
        current = _sources_by_department(conn).get(department_id, [])
        if sorted(str(s["job_id"]) for s in current) != job_ids:
            return EntityCountOutcome(department_id, "SOURCES_CHANGED")
        for sql, params in publication_statements(
            owner_department_id=department_id, build=build, now=datetime.now(UTC)
        ):
            conn.execute(text(sql), params)
    return EntityCountOutcome(department_id, "PUBLISHED", build.mart_snapshot_id, len(build.rows))


def refresh_academic_entity_counts(
    engine: Engine, store: SilverObjectStore, *, force: bool = False
) -> list[EntityCountOutcome]:
    """Build lại mart cho phòng nào có nguồn Gold active khác với snapshot đang active."""
    with engine.connect() as conn:
        grouped = _sources_by_department(conn)
        active = _active_fingerprints(conn)
    outcomes: list[EntityCountOutcome] = []
    for department_id, sources in sorted(grouped.items()):
        job_ids = sorted(str(s["job_id"]) for s in sources)
        if not force and active.get(department_id) == (RECIPE_VERSION, job_ids):
            outcomes.append(EntityCountOutcome(department_id, "UNCHANGED"))
            continue
        outcomes.append(_refresh_department(engine, store, department_id, sources))
    return outcomes


def refresh_academic_entity_counts_safely(engine: Engine) -> list[EntityCountOutcome]:
    """Dùng trong worker: lỗi làm mới mart không được làm dừng vòng xử lý Gold."""
    from app.core.config import settings
    from app.modules.pipeline.repositories.silver_storage import MinioSilverStore
    from app.providers import gold_writer_client

    try:
        store = MinioSilverStore(gold_writer_client(), settings.minio_bucket_gold)
        outcomes = refresh_academic_entity_counts(engine, store)
    except Exception as exc:
        logger.warning("Chưa làm mới được mart số lượng Đào tạo (%s: %s)", type(exc).__name__, exc)
        return []
    for outcome in outcomes:
        if outcome.status == "PUBLISHED":
            logger.info(
                "Đã công bố mart số lượng Đào tạo cho phòng %s (snapshot %s)",
                outcome.owner_department_id,
                outcome.mart_snapshot_id,
            )
    return outcomes


def _main(argv: list[str] | None = None) -> int:
    import argparse

    from sqlalchemy import URL, create_engine

    from app.core.config import settings
    from app.modules.pipeline.repositories.silver_storage import MinioSilverStore
    from app.providers import gold_writer_client

    parser = argparse.ArgumentParser(description="Build lại gold.academic_entity_counts.")
    parser.add_argument("--force", action="store_true", help="Build lại dù nguồn không đổi")
    args = parser.parse_args(argv)
    engine = create_engine(
        URL.create(
            "postgresql+psycopg",
            username=settings.db_user,
            password=settings.db_password,
            host=settings.db_host,
            port=settings.db_port,
            database=settings.db_name,
        ),
        pool_pre_ping=True,
    )
    try:
        store = MinioSilverStore(gold_writer_client(), settings.minio_bucket_gold)
        outcomes = refresh_academic_entity_counts(engine, store, force=args.force)
    finally:
        engine.dispose()
    if not outcomes:
        print("Không có nguồn Gold Đào tạo nào đang active.")
    for outcome in outcomes:
        print(f"Phòng {outcome.owner_department_id}: {outcome.status} ({outcome.row_count} dòng)")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
