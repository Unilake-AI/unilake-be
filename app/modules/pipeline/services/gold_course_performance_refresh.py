"""Làm mới `gold.course_performance` từ bản ghi Gold chi tiết đang active.

Mỗi file Đào tạo được công bố thành một scope Gold riêng. Bước này gom mọi scope
academic đang active và đã đồng bộ (`gold_sync_job.status = 'SYNCED'`), đọc các
artifact `unilake-gold-records-v1` trên MinIO, khử trùng lặp theo mã nghiệp vụ
(file công bố sau ghi đè file trước) rồi build và publish mart theo phòng sở hữu.

Không đọc Bronze, Silver chưa công bố hay bảng nghiệp vụ `app.*`.

Chạy thủ công: ``python -m app.modules.pipeline.services.gold_course_performance_refresh``
(thêm ``--force`` để build lại dù nguồn không đổi).
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING, Any

import pyarrow.parquet as pq
from sqlalchemy import text

from app.modules.pipeline.repositories.silver_storage import ObjectRef, checksum
from app.modules.pipeline.services.gold_course_performance_mart import (
    MART_NAME,
    MART_RECIPE_VERSION,
    REQUIRED_ENTITIES,
    GoldMartSourceSnapshot,
    build_course_performance_mart,
    publish_course_performance_mart_sync,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from sqlalchemy.engine import Connection, Engine

    from app.modules.pipeline.repositories.silver_storage import SilverObjectStore

logger = logging.getLogger(__name__)

GOLD_RECORDS_FORMAT = "unilake-gold-records-v1"
_IMPORT_ENTITY = re.compile(r"^import_academic_(?P<name>[a-z_]+?)_v\d+$")

_ACTIVE_SOURCES_SQL = """
    SELECT
        j.job_id,
        j.scope,
        j.dataset_id,
        j.silver_snapshot_id,
        j.status,
        d.owner_department_id,
        q.source_manifest_ref,
        q.result -> 'entities' AS entity_counts,
        (
            SELECT c.publication_status
            FROM app.cleaning_run c
            WHERE c.silver_snapshot_id = j.silver_snapshot_id
            ORDER BY c.finished_at DESC NULLS LAST
            LIMIT 1
        ) AS publication_status
    FROM app.gold_scope s
    JOIN app.gold_job j
      ON j.job_id = s.active_job_id
     AND j.generation = s.generation
    JOIN app.gold_sync_job q
      ON q.gold_job_id = j.job_id
     AND q.status = 'SYNCED'
    JOIN app.dataset d ON d.dataset_id = j.dataset_id
    WHERE j.domain = 'academic'
      AND j.status = 'SUCCEEDED'
      AND d.owner_department_id IS NOT NULL
      AND q.source_manifest_ref IS NOT NULL
    ORDER BY j.created_at, j.job_id
"""

_ACTIVE_MART_SQL = """
    SELECT a.owner_department_id, s.recipe_version, s.source_gold_snapshot_ids
    FROM app.gold_mart_active a
    JOIN app.gold_mart_snapshot s
      ON s.mart_snapshot_id = a.active_mart_snapshot_id
     AND s.status = 'PUBLISHED'
    WHERE a.mart_name = :mart_name
"""


@dataclass(frozen=True)
class MartRefreshOutcome:
    owner_department_id: int
    status: str  # PUBLISHED | UNCHANGED | INCOMPLETE | SOURCES_CHANGED
    mart_snapshot_id: str | None = None
    row_count: int = 0
    missing_entities: tuple[str, ...] = ()


def canonical_entity(name: str) -> str | None:
    """`import_academic_enrollment_grade_v1` -> `enrollment_grade`; ngoài 5 entity mart cần thì None."""
    match = _IMPORT_ENTITY.fullmatch(name)
    base = match["name"] if match else name
    return base if base in REQUIRED_ENTITIES else None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def normalize_record(entity: str, record: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Chuyển bản ghi import theo mã nghiệp vụ sang dạng khóa mà bộ tính mart dùng.

    Trả về (khóa tự nhiên, bản ghi đã chuẩn hóa) hoặc None khi thiếu mã bắt buộc.
    """
    if entity == "course":
        code = _text(record.get("course_code"))
        if code is None:
            return None
        return code, {
            "course_id": code,
            "course_code": code,
            "course_name": _text(record.get("course_name")),
        }
    if entity == "semester":
        code = _text(record.get("semester_code"))
        if code is None:
            return None
        return code, {
            "semester_id": code,
            "semester_code": code,
            "academic_year": _text(record.get("academic_year")),
        }
    if entity == "class":
        code = _text(record.get("class_code"))
        if code is None:
            return None
        return code, {
            "class_id": code,
            "course_id": _text(record.get("course_code")),
            "semester_id": _text(record.get("semester_code")),
        }
    student = _text(record.get("student_code"))
    class_code = _text(record.get("class_code"))
    if student is None or class_code is None:
        return None
    key = f"{student}|{class_code}"
    if entity == "enrollment":
        return key, {
            "enrollment_id": key,
            "student_id": student,
            "class_id": class_code,
            "enrollment_status": _text(record.get("enrollment_status")),
        }
    if entity == "enrollment_grade":
        return key, {
            "enrollment_id": key,
            "total_score": record.get("total_score"),
            "letter_grade": _text(record.get("letter_grade")),
        }
    return None


def merge_records(
    target: dict[str, dict[str, Any]], entity: str, records: list[dict[str, Any]]
) -> None:
    """Gộp bản ghi vào `target`; giá trị khác None của file sau ghi đè file trước."""
    for record in records:
        normalized = normalize_record(entity, record)
        if normalized is None:
            continue
        key, values = normalized
        current = target.setdefault(key, {})
        current.update({name: value for name, value in values.items() if value is not None})


def _business_prefix(scope: str, job_id: str) -> str:
    return "gold/production/" + checksum(scope.encode()) + "/" + job_id + "/business/"


def load_source_records(
    store: SilverObjectStore,
    source: Mapping[str, Any],
    canonical: Callable[[str], str | None] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Đọc artifact Gold chi tiết của một job và trả về bản ghi theo entity cần.

    `canonical` ánh xạ tên entity Gold sang tên dùng nội bộ (None = bỏ qua entity đó);
    mặc định là các entity mart kết quả học phần cần.
    """
    to_entity = canonical or canonical_entity
    ref = source["source_manifest_ref"]
    manifest_ref = ObjectRef(**(json.loads(ref) if isinstance(ref, str) else ref))
    prefix = _business_prefix(source["scope"], source["job_id"])
    if not manifest_ref.key.startswith(prefix):
        raise ValueError("GOLD_MART_MANIFEST_INVALID")
    manifest = json.loads(store.get(manifest_ref))
    if (
        manifest.get("format") != GOLD_RECORDS_FORMAT
        or manifest.get("gold_job_id") != source["job_id"]
        or manifest.get("scope") != source["scope"]
    ):
        raise ValueError("GOLD_MART_MANIFEST_INVALID")
    records: dict[str, list[dict[str, Any]]] = {}
    for name, artifact in manifest.get("entities", {}).items():
        entity = to_entity(name)
        if entity is None:
            continue
        object_ref = ObjectRef(**artifact["object"])
        if not object_ref.key.startswith(prefix):
            raise ValueError("GOLD_MART_MANIFEST_INVALID")
        table = pq.read_table(BytesIO(store.get(object_ref)))
        if table.num_rows != artifact["rows"]:
            raise ValueError("GOLD_MART_ROW_COUNT_MISMATCH")
        records.setdefault(entity, []).extend(table.to_pylist())
    return records


def _source_entities(source: Mapping[str, Any]) -> frozenset[str]:
    counts = source.get("entity_counts") or {}
    if isinstance(counts, str):
        counts = json.loads(counts)
    return frozenset(e for name in counts if (e := canonical_entity(name)) is not None)


def _relevant_sources_by_department(conn: Connection) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in conn.execute(text(_ACTIVE_SOURCES_SQL)).mappings():
        source = dict(row)
        entities = _source_entities(source)
        if entities:
            source["entities"] = entities
            grouped[int(source["owner_department_id"])].append(source)
    return grouped


def _active_mart_fingerprints(conn: Connection) -> dict[int, tuple[str, list[str]]]:
    result: dict[int, tuple[str, list[str]]] = {}
    for row in conn.execute(text(_ACTIVE_MART_SQL), {"mart_name": MART_NAME}).mappings():
        ids = row["source_gold_snapshot_ids"]
        if isinstance(ids, str):
            ids = json.loads(ids)
        result[int(row["owner_department_id"])] = (str(row["recipe_version"]), sorted(ids or []))
    return result


def _refresh_department(
    engine: Engine,
    store: SilverObjectStore,
    department_id: int,
    sources: list[dict[str, Any]],
) -> MartRefreshOutcome:
    job_ids = sorted(str(s["job_id"]) for s in sources)
    merged: dict[str, dict[str, dict[str, Any]]] = {e: {} for e in REQUIRED_ENTITIES}
    snapshots: list[GoldMartSourceSnapshot] = []
    # Nguồn đã sắp theo thời điểm tạo job, nên file công bố sau ghi đè file trước.
    for source in sources:
        loaded = load_source_records(store, source)
        for entity, records in loaded.items():
            merge_records(merged[entity], entity, records)
        ref = source["source_manifest_ref"]
        snapshots.append(
            GoldMartSourceSnapshot(
                dataset_id=int(source["dataset_id"]),
                scope=str(source["scope"]),
                gold_snapshot_id=str(source["job_id"]),
                silver_snapshot_id=str(source["silver_snapshot_id"]),
                status=str(source["status"]),
                is_active_scope_job=True,
                manifest_ref=json.loads(ref) if isinstance(ref, str) else dict(ref),
                entities=frozenset(loaded),
                publication_status=source.get("publication_status"),
            )
        )

    build = build_course_performance_mart(
        owner_department_id=department_id,
        sources=snapshots,
        courses=list(merged["course"].values()),
        semesters=list(merged["semester"].values()),
        classes=list(merged["class"].values()),
        enrollments=list(merged["enrollment"].values()),
        grades=list(merged["enrollment_grade"].values()),
    )

    with engine.begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": f"{MART_NAME}:{department_id}"},
        )
        # Nguồn có thể đã đổi trong lúc đọc MinIO; khi đó để lượt sau build lại.
        current = _relevant_sources_by_department(conn).get(department_id, [])
        if sorted(str(s["job_id"]) for s in current) != job_ids:
            return MartRefreshOutcome(department_id, "SOURCES_CHANGED")
        snapshot_id = publish_course_performance_mart_sync(
            conn, owner_department_id=department_id, build=build
        )
    return MartRefreshOutcome(department_id, "PUBLISHED", snapshot_id, len(build.rows))


def refresh_course_performance_mart(
    engine: Engine,
    store: SilverObjectStore,
    *,
    force: bool = False,
) -> list[MartRefreshOutcome]:
    """Build lại mart cho phòng nào có nguồn Gold active khác với snapshot mart đang active."""
    with engine.connect() as conn:
        grouped = _relevant_sources_by_department(conn)
        active = _active_mart_fingerprints(conn)

    outcomes: list[MartRefreshOutcome] = []
    for department_id, sources in sorted(grouped.items()):
        covered = frozenset().union(*(s["entities"] for s in sources))
        missing = tuple(sorted(REQUIRED_ENTITIES - covered))
        if missing:
            outcomes.append(
                MartRefreshOutcome(department_id, "INCOMPLETE", missing_entities=missing)
            )
            continue
        job_ids = sorted(str(s["job_id"]) for s in sources)
        if not force and active.get(department_id) == (MART_RECIPE_VERSION, job_ids):
            outcomes.append(MartRefreshOutcome(department_id, "UNCHANGED"))
            continue
        outcomes.append(_refresh_department(engine, store, department_id, sources))
    return outcomes


def refresh_course_performance_mart_safely(engine: Engine) -> list[MartRefreshOutcome]:
    """Dùng trong worker: lỗi làm mới mart không được làm dừng vòng xử lý Gold."""
    from app.core.config import settings
    from app.modules.pipeline.repositories.silver_storage import MinioSilverStore
    from app.providers import gold_writer_client

    try:
        store = MinioSilverStore(gold_writer_client(), settings.minio_bucket_gold)
        outcomes = refresh_course_performance_mart(engine, store)
    except Exception as exc:
        logger.warning("Chưa làm mới được mart kết quả học phần (%s: %s)", type(exc).__name__, exc)
        return []
    for outcome in outcomes:
        if outcome.status == "PUBLISHED":
            logger.info(
                "Đã công bố mart kết quả học phần cho phòng %s: %s dòng (snapshot %s)",
                outcome.owner_department_id,
                outcome.row_count,
                outcome.mart_snapshot_id,
            )
    return outcomes


def _main(argv: list[str] | None = None) -> int:
    import argparse

    from sqlalchemy import URL, create_engine

    from app.core.config import settings
    from app.modules.pipeline.repositories.silver_storage import MinioSilverStore
    from app.providers import gold_writer_client

    parser = argparse.ArgumentParser(
        description="Build lại gold.course_performance từ Gold active."
    )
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
        outcomes = refresh_course_performance_mart(engine, store, force=args.force)
    finally:
        engine.dispose()
    if not outcomes:
        print("Chưa có nguồn Gold Đào tạo nào đang active và đã đồng bộ.")
    for outcome in outcomes:
        line = f"Phòng {outcome.owner_department_id}: {outcome.status}"
        if outcome.status == "PUBLISHED":
            line += f" ({outcome.row_count} dòng, snapshot {outcome.mart_snapshot_id})"
        if outcome.missing_entities:
            line += f" - thiếu {', '.join(outcome.missing_entities)}"
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
