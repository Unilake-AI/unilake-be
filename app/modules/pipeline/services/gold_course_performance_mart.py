"""Gold Course Performance Data Mart builder & atomic publisher.

Builds `gold.course_performance` strictly from active, published Gold detailed
records (`unilake-gold-records-v1` artifacts in MinIO).
- Never reads Bronze, unpublished Silver, Quarantine, or `app.*` business tables.
- Reuses exact pass/fail/completion semantics from `app/modules/manager/metric_registry.py`.
- Publishes atomically via `app.gold_mart_snapshot` + `app.gold_mart_active`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection
    from sqlalchemy.ext.asyncio import AsyncSession

MART_NAME = "gold.course_performance"
# v2: bản ghi chỉ có điểm chữ được tính là đã có kết quả.
MART_RECIPE_VERSION = "course-performance-mart-v2"
REQUIRED_ENTITIES = frozenset({"course", "semester", "class", "enrollment", "enrollment_grade"})
EXCLUDED_ENROLLMENT_STATUSES = frozenset({"DROPPED", "CANCELLED", "WITHDRAWN"})


@dataclass(frozen=True)
class GoldMartSourceSnapshot:
    dataset_id: int
    scope: str
    gold_snapshot_id: str
    silver_snapshot_id: str
    status: str  # Must be "SUCCEEDED"
    is_active_scope_job: bool  # Must match app.gold_scope.active_job_id
    manifest_ref: dict[str, Any]
    entities: frozenset[str]
    publication_status: str | None = None  # e.g. PUBLISHED / PUBLISHED_WITH_QUARANTINE


@dataclass(frozen=True)
class CoursePerformanceRow:
    owner_department_id: int
    course_code: str
    course_name: str
    semester_code: str
    academic_year: str
    total_enrollments: int
    graded_count: int
    passed_count: int
    failed_count: int
    pending_count: int
    pass_rate: Decimal | None
    failure_rate: Decimal | None
    grade_completion_rate: Decimal | None


@dataclass(frozen=True)
class MartBuildResult:
    mart_snapshot_id: str
    rows: tuple[CoursePerformanceRow, ...]
    source_gold_snapshot_ids: tuple[str, ...]
    source_dataset_ids: tuple[int, ...]
    source_manifest_refs: tuple[dict[str, Any], ...]
    quality_limitations: tuple[str, ...] = field(default_factory=tuple)


def validate_mart_sources(
    sources: list[GoldMartSourceSnapshot],
) -> tuple[list[str], list[int], list[dict[str, Any]], list[str]]:
    """Validate pinned Gold sources before building the mart."""
    if not sources:
        raise ValueError("GOLD_MART_MISSING_REQUIRED_SOURCE: no Gold sources provided")

    covered_entities: set[str] = set()
    limitations: list[str] = []
    snapshot_ids: list[str] = []
    dataset_ids: list[int] = []
    manifest_refs: list[dict[str, Any]] = []

    for src in sources:
        if src.status != "SUCCEEDED":
            raise ValueError(
                f"GOLD_MART_UNPUBLISHED_SOURCE: snapshot {src.gold_snapshot_id} "
                f"has status={src.status}"
            )
        if not src.is_active_scope_job:
            raise ValueError(
                f"GOLD_MART_SUPERSEDED_SOURCE: snapshot {src.gold_snapshot_id} "
                f"is no longer the active job for scope={src.scope}"
            )
        covered_entities.update(src.entities)
        snapshot_ids.append(src.gold_snapshot_id)
        dataset_ids.append(src.dataset_id)
        manifest_refs.append(src.manifest_ref)

        if src.publication_status == "PUBLISHED_WITH_QUARANTINE":
            limitations.append(
                f"Dataset {src.dataset_id} (snapshot {src.gold_snapshot_id}) was published "
                "with quarantined rows excluded at Silver."
            )
        elif src.publication_status is None:
            limitations.append(
                f"Dataset {src.dataset_id} (snapshot {src.gold_snapshot_id}) lacks "
                "explicit quarantine metadata; quality coverage is not assumed to be 100%."
            )

    missing = REQUIRED_ENTITIES - covered_entities
    if missing:
        raise ValueError(f"GOLD_MART_MISSING_REQUIRED_SOURCE: missing entities {sorted(missing)}")

    return (
        sorted(set(snapshot_ids)),
        sorted(set(dataset_ids)),
        manifest_refs,
        limitations,
    )


def _to_float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _letter_or_none(value: Any) -> str | None:
    if value is None:
        return None
    letter = str(value).strip().upper()
    return letter or None


def _is_passing(total_score: float | None, letter_grade: str | None) -> bool:
    if letter_grade is not None:
        return letter_grade not in {"F", "FAIL"}
    return total_score is not None and total_score >= 4.0


def _pct(numerator: int, denominator: int) -> Decimal | None:
    if denominator <= 0:
        return None
    return Decimal(str(round(numerator * 100.0 / denominator, 2)))


def compute_course_performance_rows(
    *,
    owner_department_id: int,
    courses: list[dict[str, Any]],
    semesters: list[dict[str, Any]],
    classes: list[dict[str, Any]],
    enrollments: list[dict[str, Any]],
    grades: list[dict[str, Any]],
) -> list[CoursePerformanceRow]:
    """Compute course performance metrics deterministically from Gold detailed records.

    - Excludes DROPPED / CANCELLED / WITHDRAWN enrollments.
    - Deduplicates enrollments by enrollment_id (or (student_id, class_id)).
    - Deduplicates multiple grade records per enrollment_id (picks latest).
    - Never treats NULL total_score as 0 or failed.
    - Counts a grade as recorded when it has total_score or letter_grade.
    - Returns None (not 0%) when denominator is 0.
    """
    course_by_id = {str(c["course_id"]): c for c in courses if c.get("course_id") is not None}
    semester_by_id = {
        str(s["semester_id"]): s for s in semesters if s.get("semester_id") is not None
    }
    class_by_id = {str(cl["class_id"]): cl for cl in classes if cl.get("class_id") is not None}

    # Khử trùng lặp bản ghi điểm theo từng enrollment_id: luôn chọn bản ghi mới nhất theo (registration_date, id)
    latest_grade_by_enrollment: dict[str, dict[str, Any]] = {}
    for g in grades:
        enr_id = g.get("enrollment_id")
        if enr_id is None:
            continue
        key = str(enr_id)
        existing = latest_grade_by_enrollment.get(key)
        if existing is None:
            latest_grade_by_enrollment[key] = g
        else:
            new_sort = (
                str(g.get("registration_date") or ""),
                int(g.get("enrollment_grade_id") or 0),
            )
            old_sort = (
                str(existing.get("registration_date") or ""),
                int(existing.get("enrollment_grade_id") or 0),
            )
            if new_sort >= old_sort:
                latest_grade_by_enrollment[key] = g

    # Khử trùng lặp lượt đăng ký học phần và loại bỏ các lượt đã hủy/rút (DROPPED/CANCELLED/WITHDRAWN)
    dedup_enrollments: dict[str, dict[str, Any]] = {}
    for e in enrollments:
        status = str(e.get("enrollment_status") or "").strip().upper()
        if status in EXCLUDED_ENROLLMENT_STATUSES:
            continue
        if e.get("enrollment_id") is not None:
            enr_key = f"id:{e['enrollment_id']}"
        else:
            enr_key = f"sc:{e.get('student_id')}:{e.get('class_id')}"
        if enr_key not in dedup_enrollments:
            dedup_enrollments[enr_key] = e

    # Gom nhóm theo grain: (năm học, mã học kỳ, mã học phần, tên học phần)
    buckets: dict[tuple[str, str, str, str], dict[str, int]] = {}
    for e in dedup_enrollments.values():
        cl = class_by_id.get(str(e.get("class_id")))
        if cl is None:
            continue
        course = course_by_id.get(str(cl.get("course_id")))
        semester = semester_by_id.get(str(cl.get("semester_id")))
        if course is None or semester is None:
            continue

        group_key = (
            str(semester["academic_year"]),
            str(semester["semester_code"]),
            str(course["course_code"]),
            str(course["course_name"]),
        )
        bucket = buckets.setdefault(
            group_key,
            {"total": 0, "graded": 0, "passed": 0, "failed": 0, "pending": 0},
        )
        bucket["total"] += 1

        # Áp dụng quy tắc điểm từ metric_registry: NULL không phải 0 và không tính là không đạt.
        # File điểm có thể chỉ có điểm chữ; điểm chữ cũng là kết quả đã ghi nhận.
        grade = latest_grade_by_enrollment.get(str(e.get("enrollment_id")))
        total_score = _to_float_or_none(grade.get("total_score")) if grade else None
        letter_grade = _letter_or_none(grade.get("letter_grade")) if grade else None
        if total_score is None and letter_grade is None:
            bucket["pending"] += 1
        else:
            bucket["graded"] += 1
            if _is_passing(total_score, letter_grade):
                bucket["passed"] += 1
            else:
                bucket["failed"] += 1

    results: list[CoursePerformanceRow] = []
    for (academic_year, semester_code, course_code, course_name), counts in sorted(buckets.items()):
        evaluated = counts["passed"] + counts["failed"]
        results.append(
            CoursePerformanceRow(
                owner_department_id=owner_department_id,
                course_code=course_code,
                course_name=course_name,
                semester_code=semester_code,
                academic_year=academic_year,
                total_enrollments=counts["total"],
                graded_count=counts["graded"],
                passed_count=counts["passed"],
                failed_count=counts["failed"],
                pending_count=counts["pending"],
                pass_rate=_pct(counts["passed"], evaluated),
                failure_rate=_pct(counts["failed"], evaluated),
                grade_completion_rate=_pct(counts["graded"], counts["total"]),
            )
        )
    return results


def build_course_performance_mart(
    *,
    owner_department_id: int,
    sources: list[GoldMartSourceSnapshot],
    courses: list[dict[str, Any]],
    semesters: list[dict[str, Any]],
    classes: list[dict[str, Any]],
    enrollments: list[dict[str, Any]],
    grades: list[dict[str, Any]],
) -> MartBuildResult:
    """Validate Gold sources and build a deterministic MartBuildResult."""
    snapshot_ids, dataset_ids, manifest_refs, limitations = validate_mart_sources(sources)
    rows = compute_course_performance_rows(
        owner_department_id=owner_department_id,
        courses=courses,
        semesters=semesters,
        classes=classes,
        enrollments=enrollments,
        grades=grades,
    )
    return MartBuildResult(
        mart_snapshot_id=str(uuid4()),
        rows=tuple(rows),
        source_gold_snapshot_ids=tuple(snapshot_ids),
        source_dataset_ids=tuple(dataset_ids),
        source_manifest_refs=tuple(manifest_refs),
        quality_limitations=tuple(limitations),
    )


_INSERT_SNAPSHOT_SQL = """
    INSERT INTO app.gold_mart_snapshot (
        mart_snapshot_id, mart_name, domain, owner_department_id,
        recipe_version, status, source_gold_snapshot_ids,
        source_dataset_ids, source_manifest_refs, row_count,
        quality_limitations, created_at
    ) VALUES (
        :mart_snapshot_id, :mart_name, 'academic', :owner_department_id,
        :recipe_version, 'BUILDING', CAST(:source_gold_snapshot_ids AS jsonb),
        CAST(:source_dataset_ids AS jsonb), CAST(:source_manifest_refs AS jsonb),
        :row_count, CAST(:quality_limitations AS jsonb), :created_at
    )
"""

_INSERT_ROW_SQL = """
    INSERT INTO gold.course_performance_history (
        mart_snapshot_id, owner_department_id, course_code, course_name,
        semester_code, academic_year, total_enrollments, graded_count,
        passed_count, failed_count, pending_count,
        pass_rate, failure_rate, grade_completion_rate
    ) VALUES (
        :mart_snapshot_id, :owner_department_id, :course_code, :course_name,
        :semester_code, :academic_year, :total_enrollments, :graded_count,
        :passed_count, :failed_count, :pending_count,
        :pass_rate, :failure_rate, :grade_completion_rate
    )
"""

_SUPERSEDE_PREVIOUS_SQL = """
    UPDATE app.gold_mart_snapshot
    SET status = 'SUPERSEDED'
    WHERE mart_name = :mart_name
      AND owner_department_id = :owner_department_id
      AND status = 'PUBLISHED'
      AND mart_snapshot_id <> :mart_snapshot_id
"""

_MARK_PUBLISHED_SQL = """
    UPDATE app.gold_mart_snapshot
    SET status = 'PUBLISHED', published_at = :published_at
    WHERE mart_snapshot_id = :mart_snapshot_id
"""

_SWITCH_ACTIVE_SQL = """
    INSERT INTO app.gold_mart_active (
        mart_name, owner_department_id, active_mart_snapshot_id, updated_at
    ) VALUES (
        :mart_name, :owner_department_id, :mart_snapshot_id, :updated_at
    )
    ON CONFLICT (mart_name, owner_department_id)
    DO UPDATE SET
        active_mart_snapshot_id = EXCLUDED.active_mart_snapshot_id,
        updated_at = EXCLUDED.updated_at
"""


def publication_statements(
    *,
    owner_department_id: int,
    build: MartBuildResult,
    now: datetime,
) -> list[tuple[str, dict[str, Any]]]:
    """Ordered SQL statements that publish one mart snapshot; run them in one transaction."""
    snapshot_id = build.mart_snapshot_id
    statements: list[tuple[str, dict[str, Any]]] = [
        (
            _INSERT_SNAPSHOT_SQL,
            {
                "mart_snapshot_id": snapshot_id,
                "mart_name": MART_NAME,
                "owner_department_id": owner_department_id,
                "recipe_version": MART_RECIPE_VERSION,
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
                "owner_department_id": row.owner_department_id,
                "course_code": row.course_code,
                "course_name": row.course_name,
                "semester_code": row.semester_code,
                "academic_year": row.academic_year,
                "total_enrollments": row.total_enrollments,
                "graded_count": row.graded_count,
                "passed_count": row.passed_count,
                "failed_count": row.failed_count,
                "pending_count": row.pending_count,
                "pass_rate": row.pass_rate,
                "failure_rate": row.failure_rate,
                "grade_completion_rate": row.grade_completion_rate,
            },
        )
        for row in build.rows
    )
    scope = {
        "mart_name": MART_NAME,
        "owner_department_id": owner_department_id,
        "mart_snapshot_id": snapshot_id,
    }
    statements.append((_SUPERSEDE_PREVIOUS_SQL, scope))
    statements.append((_MARK_PUBLISHED_SQL, {"published_at": now, "mart_snapshot_id": snapshot_id}))
    statements.append((_SWITCH_ACTIVE_SQL, {**scope, "updated_at": now}))
    return statements


async def publish_course_performance_mart(
    db: AsyncSession,
    *,
    owner_department_id: int,
    build: MartBuildResult,
) -> str:
    """Atomically publish a built mart snapshot.

    On any failure, the transaction rolls back and the previously active mart
    snapshot in `app.gold_mart_active` remains untouched.
    """
    statements = publication_statements(
        owner_department_id=owner_department_id, build=build, now=datetime.now(UTC)
    )
    async with db.begin_nested():
        for sql, params in statements:
            await db.execute(text(sql), params)
    return build.mart_snapshot_id


def publish_course_performance_mart_sync(
    conn: Connection,
    *,
    owner_department_id: int,
    build: MartBuildResult,
) -> str:
    """Publish a built mart snapshot inside the caller's open transaction."""
    statements = publication_statements(
        owner_department_id=owner_department_id, build=build, now=datetime.now(UTC)
    )
    for sql, params in statements:
        conn.execute(text(sql), params)
    return build.mart_snapshot_id
