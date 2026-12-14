"""Parameterized read-only Gold Repository for AI Decision Support.

- Uses ONLY pre-defined SQL templates against whitelisted published Gold views.
- Never accepts raw SQL from clients or LLMs.
- Never queries `gold.aggregate` or `app.*`.
- Always enforces AIAuthContext, DatasetRegistry, PublicationGate, and bounded limits.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.ai.access import AIAuthContext
from app.modules.ai.gold_access.dataset_registry import validate_query_spec
from app.modules.ai.gold_access.evidence import EvidenceItem, build_evidence_items
from app.modules.ai.gold_access.publication_gate import (
    PublicationGateStatus,
    validate_published_rows,
)

logger = logging.getLogger(__name__)

MAX_RESULT_ROWS = 500

# Static mapping from approved dataset_key -> parameterized SQL templates.
# Eliminates any possibility of dynamic table/view name interpolation.
_APPROVED_VIEW_BASE_SELECT: dict[str, str] = {
    "gold.academic_summary": """
        SELECT
            dataset_id, domain, scope, gold_snapshot_id, silver_snapshot_id,
            recipe_version, finished_at, entity, metric, dimensions, value
        FROM gold.academic_summary
        WHERE dataset_id = ANY(:allowed_dataset_ids)
          AND entity = :entity
          AND metric = :metric
    """,
    "gold.admissions_summary": """
        SELECT
            dataset_id, domain, scope, gold_snapshot_id, silver_snapshot_id,
            recipe_version, finished_at, entity, metric, dimensions, value
        FROM gold.admissions_summary
        WHERE dataset_id = ANY(:allowed_dataset_ids)
          AND entity = :entity
          AND metric = :metric
    """,
    "gold.hr_summary": """
        SELECT
            dataset_id, domain, scope, gold_snapshot_id, silver_snapshot_id,
            recipe_version, finished_at, entity, metric, dimensions, value
        FROM gold.hr_summary
        WHERE dataset_id = ANY(:allowed_dataset_ids)
          AND entity = :entity
          AND metric = :metric
    """,
}

_APPROVED_VIEW_EXISTS_SQL: dict[str, str] = {
    "gold.academic_summary": (
        "SELECT 1 FROM gold.academic_summary WHERE dataset_id = ANY(:allowed_dataset_ids) LIMIT 1"
    ),
    "gold.admissions_summary": (
        "SELECT 1 FROM gold.admissions_summary WHERE dataset_id = ANY(:allowed_dataset_ids) LIMIT 1"
    ),
    "gold.hr_summary": (
        "SELECT 1 FROM gold.hr_summary WHERE dataset_id = ANY(:allowed_dataset_ids) LIMIT 1"
    ),
}


@dataclass(frozen=True)
class GoldQueryResult:
    status: PublicationGateStatus
    rows: tuple[dict[str, Any], ...]
    evidence: list[EvidenceItem]
    limitations: tuple[str, ...]
    freshness_warning: bool


async def query_gold_metric(
    session: AsyncSession,
    auth: AIAuthContext,
    *,
    dataset_key: str,
    entity: str,
    metric: str,
    dimension: str | None = None,
    dataset_id: int | None = None,
    scope: str | None = None,
    counting_unit: str = "records",
    limit: int = MAX_RESULT_ROWS,
) -> GoldQueryResult:
    """Thực thi truy vấn chỉ-đọc, đã xác thực allowlist + phân quyền + giới hạn dòng trên Gold."""
    # Bước 1: Kiểm tra dataset, entity, metric, dimension có nằm trong allowlist không
    spec = validate_query_spec(dataset_key, entity, metric, dimension)
    # Bước 2: Kiểm tra user có quyền trên domain và dataset_id yêu cầu không
    auth.require_domain(spec.domain)
    auth.require_dataset(dataset_id)

    # Bước 3: Giới hạn số dòng trả về (tối đa MAX_RESULT_ROWS = 500)
    bounded_limit = max(1, min(limit, MAX_RESULT_ROWS))
    filters_applied = {
        "dataset_key": dataset_key,
        "entity": entity,
        "metric": metric,
        "dimension": dimension,
        "dataset_id": dataset_id,
        "scope": scope,
        "limit": bounded_limit,
    }

    domain_dataset_ids = auth.dataset_ids_for_domain(spec.domain)
    if not domain_dataset_ids:
        validation = validate_published_rows(
            rows=[],
            spec=spec,
            has_any_published_in_domain=False,
        )
        return GoldQueryResult(
            status=validation.status,
            rows=(),
            evidence=[],
            limitations=validation.limitations,
            freshness_warning=False,
        )

    base_sql = _APPROVED_VIEW_BASE_SELECT[dataset_key]
    exists_sql = _APPROVED_VIEW_EXISTS_SQL[dataset_key]
    allowed_ids = sorted(domain_dataset_ids)

    # Dynamic parameterized WHERE clauses: avoids asyncpg "could not determine data type of parameter"
    clauses: list[str] = []
    params: dict[str, Any] = {
        "allowed_dataset_ids": allowed_ids,
        "entity": entity,
        "metric": metric,
        "limit": bounded_limit,
    }
    if dataset_id is not None:
        clauses.append("AND dataset_id = :dataset_id")
        params["dataset_id"] = dataset_id
    if scope is not None:
        clauses.append("AND scope = :scope")
        params["scope"] = scope

    select_sql = (
        base_sql
        + "\n"
        + "\n".join(clauses)
        + "\nORDER BY dataset_id ASC, scope ASC, value DESC\nLIMIT :limit"
    )

    try:
        result = await session.execute(text(select_sql), params)
        raw_rows = [dict(row) for row in result.mappings()]

        has_any_published = bool(raw_rows)
        if not raw_rows:
            exists_res = await session.execute(
                text(exists_sql),
                {"allowed_dataset_ids": allowed_ids},
            )
            has_any_published = exists_res.first() is not None
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn dữ liệu từ tầng Gold.",
            code="SOURCE_UNAVAILABLE",
            status_code=503,
        ) from exc

    validation = validate_published_rows(
        rows=raw_rows,
        spec=spec,
        has_any_published_in_domain=has_any_published,
    )
    evidence = build_evidence_items(
        rows=validation.valid_rows,
        dataset_key=dataset_key,
        counting_unit=counting_unit,
        filters_applied=filters_applied,
        freshness_warning=validation.freshness_warning,
        limitations=validation.limitations,
    )
    return GoldQueryResult(
        status=validation.status,
        rows=validation.valid_rows,
        evidence=evidence,
        limitations=validation.limitations,
        freshness_warning=validation.freshness_warning,
    )


_COURSE_PERFORMANCE_BASE_SQL = """
    SELECT
        owner_department_id,
        course_code,
        course_name,
        semester_code,
        academic_year,
        total_enrollments,
        graded_count,
        passed_count,
        failed_count,
        pending_count,
        pass_rate,
        failure_rate,
        grade_completion_rate,
        mart_snapshot_id,
        source_gold_snapshot_ids,
        source_dataset_ids,
        recipe_version,
        published_at,
        quality_limitations
    FROM gold.course_performance
    WHERE owner_department_id = ANY(:allowed_department_ids)
      AND academic_year = :academic_year
      AND semester_code = :semester_code
"""

_COURSE_PERFORMANCE_EXISTS_SQL = (
    "SELECT 1 FROM gold.course_performance "
    "WHERE owner_department_id = ANY(:allowed_department_ids) LIMIT 1"
)


async def query_course_performance_mart(
    session: AsyncSession,
    auth: AIAuthContext,
    *,
    academic_year: str,
    semester_code: str,
    course_code: str | None = None,
    limit: int = MAX_RESULT_ROWS,
) -> GoldQueryResult:
    """Thực thi truy vấn chỉ-đọc trên `gold.course_performance` theo đúng phạm vi phòng ban của Manager."""
    from datetime import UTC, datetime, timedelta

    # Bước 1: Xác thực allowlist và quyền domain academic
    spec = validate_query_spec("gold.course_performance", "course_performance", "pass_rate")
    auth.require_domain(spec.domain)

    bounded_limit = max(1, min(limit, MAX_RESULT_ROWS))
    filters_applied = {
        "dataset_key": "gold.course_performance",
        "academic_year": academic_year,
        "semester_code": semester_code,
        "course_code": course_code,
        "limit": bounded_limit,
    }

    if not auth.department_ids:
        return GoldQueryResult(
            status=PublicationGateStatus.NO_PUBLISHED_DATA,
            rows=(),
            evidence=[],
            limitations=(spec.cross_scope_restriction_note,),
            freshness_warning=False,
        )

    allowed_dept_ids = sorted(auth.department_ids)
    cp_params: dict[str, Any] = {
        "allowed_department_ids": allowed_dept_ids,
        "academic_year": academic_year,
        "semester_code": semester_code,
        "limit": bounded_limit,
    }
    cp_extra = ""
    if course_code is not None:
        cp_extra = "\n      AND course_code = :course_code"
        cp_params["course_code"] = course_code
    cp_sql = (
        _COURSE_PERFORMANCE_BASE_SQL
        + cp_extra
        + "\n    ORDER BY failure_rate DESC NULLS LAST, total_enrollments DESC, course_code ASC\n    LIMIT :limit"
    )
    try:
        result = await session.execute(text(cp_sql), cp_params)
        raw_rows = [dict(row) for row in result.mappings()]
        has_any_published = bool(raw_rows)
        if not raw_rows:
            exists_res = await session.execute(
                text(_COURSE_PERFORMANCE_EXISTS_SQL),
                {"allowed_department_ids": allowed_dept_ids},
            )
            has_any_published = exists_res.first() is not None
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn dữ liệu từ Gold Course Performance Mart.",
            code="SOURCE_UNAVAILABLE",
            status_code=503,
        ) from exc

    limitations: list[str] = [spec.cross_scope_restriction_note]
    if not raw_rows:
        status = (
            PublicationGateStatus.NO_MATCHING_DATA
            if has_any_published
            else PublicationGateStatus.NO_PUBLISHED_DATA
        )
        return GoldQueryResult(
            status=status,
            rows=(),
            evidence=[],
            limitations=tuple(limitations),
            freshness_warning=False,
        )

    now = datetime.now(UTC)
    max_age = timedelta(hours=spec.max_staleness_hours)
    valid_rows: list[dict[str, Any]] = []
    stale_detected = False

    for row in raw_rows:
        if not row.get("mart_snapshot_id") or not row.get("published_at"):
            limitations.append("Loại bỏ bản ghi mart thiếu mart_snapshot_id hoặc published_at.")
            continue
        pub_at = row["published_at"]
        if isinstance(pub_at, str):
            pub_at = datetime.fromisoformat(pub_at.replace("Z", "+00:00"))
        if pub_at.tzinfo is None:
            pub_at = pub_at.replace(tzinfo=UTC)
        if now - pub_at > max_age:
            stale_detected = True
        for q_lim in row.get("quality_limitations") or []:
            if q_lim not in limitations:
                limitations.append(str(q_lim))
        valid_rows.append(row)

    if not valid_rows:
        return GoldQueryResult(
            status=PublicationGateStatus.NO_PUBLISHED_DATA,
            rows=(),
            evidence=[],
            limitations=tuple(limitations),
            freshness_warning=False,
        )

    status = PublicationGateStatus.STALE_DATA if stale_detected else PublicationGateStatus.AVAILABLE
    if stale_detected:
        limitations.append(
            f"Dữ liệu Gold Mart vượt quá ngưỡng tươi mới {spec.max_staleness_hours} giờ."
        )

    evidence: list[EvidenceItem] = []
    for row in valid_rows:
        pub_at = row["published_at"]
        if isinstance(pub_at, str):
            pub_at = datetime.fromisoformat(pub_at.replace("Z", "+00:00"))
        if pub_at.tzinfo is None:
            pub_at = pub_at.replace(tzinfo=UTC)
        src_ds_ids = row.get("source_dataset_ids") or []
        src_snap_ids = row.get("source_gold_snapshot_ids") or []
        evidence.append(
            EvidenceItem(
                dataset_key="gold.course_performance",
                dataset_id=int(src_ds_ids[0]) if src_ds_ids else 0,
                domain="academic",
                scope=f"department:{row['owner_department_id']}",
                gold_snapshot_id=str(row["mart_snapshot_id"]),
                silver_snapshot_id=",".join(str(s) for s in src_snap_ids) or "unknown",
                recipe_version=str(row.get("recipe_version") or "course-performance-mart-v1"),
                published_at=pub_at,
                metric_key="course_performance",
                metric_value=int(row["total_enrollments"]),
                counting_unit="enrollments",
                dimensions={
                    "academic_year": str(row["academic_year"]),
                    "semester_code": str(row["semester_code"]),
                    "course_code": str(row["course_code"]),
                },
                filters_applied=filters_applied,
                row_count=len(valid_rows),
                freshness_warning=stale_detected,
                data_coverage=None,
                limitations=list(limitations),
            )
        )

    return GoldQueryResult(
        status=status,
        rows=tuple(valid_rows),
        evidence=evidence,
        limitations=tuple(limitations),
        freshness_warning=stale_detected,
    )


_PUBLISHED_ACADEMIC_PERIODS_SQL = """
    SELECT
        academic_year,
        semester_code,
        MAX(published_at) AS latest_published_at,
        COUNT(*)::BIGINT AS course_count
    FROM gold.course_performance
    WHERE owner_department_id = ANY(:allowed_department_ids)
    GROUP BY academic_year, semester_code
    ORDER BY MAX(published_at) DESC, academic_year DESC, semester_code DESC
    LIMIT 10
"""


async def list_published_academic_periods(
    session: AsyncSession,
    auth: AIAuthContext,
) -> list[dict[str, Any]]:
    """Truy vấn danh sách (academic_year, semester_code) đã publish trong `gold.course_performance` theo quyền."""
    auth.require_domain("academic")
    if not auth.department_ids:
        return []
    try:
        res = await session.execute(
            text(_PUBLISHED_ACADEMIC_PERIODS_SQL),
            {"allowed_department_ids": sorted(auth.department_ids)},
        )
        return [
            {
                "academic_year": str(r["academic_year"]),
                "semester_code": str(r["semester_code"]),
                "course_count": int(r["course_count"]),
                "latest_published_at": r["latest_published_at"],
            }
            for r in res.mappings()
        ]
    except SQLAlchemyError as exc:
        # Lỗi quyền, thiếu view hay timeout không được hiển thị thành "chưa có dữ liệu".
        logger.warning("Không đọc được gold.course_performance (%s: %s)", type(exc).__name__, exc)
        raise AppException(
            "Không thể truy vấn kết quả học phần từ tầng Gold.",
            code="SOURCE_UNAVAILABLE",
            status_code=503,
        ) from exc


_ACADEMIC_RESULT_ENTITIES = (
    "enrollment_grade",
    "import_academic_enrollment_grade_v1",
)

_PUBLISHED_ACADEMIC_RESULTS_SQL = """
    SELECT 1
    FROM gold.academic_summary
    WHERE dataset_id = ANY(:allowed_dataset_ids)
      AND entity = ANY(:entities)
      AND metric = 'record_count'
      AND value > 0
    LIMIT 1
"""


async def has_published_academic_results(
    session: AsyncSession,
    auth: AIAuthContext,
) -> bool:
    """Đã có điểm học phần được công bố ở Gold (dù mart kết quả học phần chưa tổng hợp) hay chưa."""
    auth.require_domain("academic")
    dataset_ids = auth.dataset_ids_for_domain("academic")
    if not dataset_ids:
        return False
    try:
        res = await session.execute(
            text(_PUBLISHED_ACADEMIC_RESULTS_SQL),
            {
                "allowed_dataset_ids": sorted(dataset_ids),
                "entities": list(_ACADEMIC_RESULT_ENTITIES),
            },
        )
        return res.first() is not None
    except SQLAlchemyError as exc:
        raise AppException(
            "Không thể truy vấn dữ liệu từ tầng Gold.",
            code="SOURCE_UNAVAILABLE",
            status_code=503,
        ) from exc


_ENTITY_COUNTS_SQL = """
    SELECT
        owner_department_id,
        entity,
        distinct_count,
        source_upload_count,
        mart_snapshot_id,
        source_gold_snapshot_ids,
        source_dataset_ids,
        recipe_version,
        published_at,
        quality_limitations
    FROM gold.academic_entity_counts
    WHERE owner_department_id = ANY(:allowed_department_ids)
      AND entity = :entity
    ORDER BY owner_department_id
"""


async def query_academic_entity_counts(
    session: AsyncSession,
    auth: AIAuthContext,
    *,
    entity: str,
) -> GoldQueryResult:
    """Số mã không trùng của một thực thể Đào tạo trong `gold.academic_entity_counts` theo phòng."""
    from datetime import UTC, datetime, timedelta

    spec = validate_query_spec(
        "gold.academic_entity_counts", "academic_entity_count", "distinct_count", "entity"
    )
    auth.require_domain(spec.domain)
    if not auth.department_ids:
        return GoldQueryResult(
            status=PublicationGateStatus.NO_PUBLISHED_DATA,
            rows=(),
            evidence=[],
            limitations=(spec.cross_scope_restriction_note,),
            freshness_warning=False,
        )
    try:
        result = await session.execute(
            text(_ENTITY_COUNTS_SQL),
            {"allowed_department_ids": sorted(auth.department_ids), "entity": entity},
        )
        raw_rows = [dict(row) for row in result.mappings()]
    except SQLAlchemyError as exc:
        logger.warning(
            "Không đọc được gold.academic_entity_counts (%s: %s)", type(exc).__name__, exc
        )
        raise AppException(
            "Không thể truy vấn số lượng thực thể Đào tạo từ tầng Gold.",
            code="SOURCE_UNAVAILABLE",
            status_code=503,
        ) from exc

    limitations: list[str] = [spec.cross_scope_restriction_note]
    if not raw_rows:
        return GoldQueryResult(
            status=PublicationGateStatus.NO_PUBLISHED_DATA,
            rows=(),
            evidence=[],
            limitations=tuple(limitations),
            freshness_warning=False,
        )

    now = datetime.now(UTC)
    max_age = timedelta(hours=spec.max_staleness_hours)
    stale = False
    evidence: list[EvidenceItem] = []
    for row in raw_rows:
        pub_at = row["published_at"]
        if pub_at.tzinfo is None:
            pub_at = pub_at.replace(tzinfo=UTC)
        stale = stale or now - pub_at > max_age
        for note in row.get("quality_limitations") or []:
            if note not in limitations:
                limitations.append(str(note))
        src_ds_ids = row.get("source_dataset_ids") or []
        src_snap_ids = row.get("source_gold_snapshot_ids") or []
        evidence.append(
            EvidenceItem(
                dataset_key="gold.academic_entity_counts",
                dataset_id=int(src_ds_ids[0]) if src_ds_ids else 0,
                domain="academic",
                scope=f"department:{row['owner_department_id']}",
                gold_snapshot_id=str(row["mart_snapshot_id"]),
                silver_snapshot_id=",".join(str(s) for s in src_snap_ids) or "unknown",
                recipe_version=str(row.get("recipe_version") or "academic-entity-counts-v1"),
                published_at=pub_at,
                metric_key="distinct_count",
                metric_value=int(row["distinct_count"]),
                counting_unit=f"distinct_{entity}_codes",
                dimensions={"entity": entity},
                filters_applied={"dataset_key": "gold.academic_entity_counts", "entity": entity},
                row_count=len(raw_rows),
                freshness_warning=False,
                data_coverage=None,
                limitations=[],
            )
        )
    if stale:
        limitations.append(
            f"Dữ liệu số lượng vượt quá ngưỡng tươi mới {spec.max_staleness_hours} giờ."
        )
    return GoldQueryResult(
        status=PublicationGateStatus.STALE_DATA if stale else PublicationGateStatus.AVAILABLE,
        rows=tuple(raw_rows),
        evidence=evidence,
        limitations=tuple(limitations),
        freshness_warning=stale,
    )


_COURSE_CLASS_PERFORMANCE_SQL = """
    SELECT
        owner_department_id,
        course_code,
        course_name,
        semester_code,
        academic_year,
        class_code,
        primary_lecturer_code,
        lecturer_codes,
        total_enrollments,
        graded_count,
        passed_count,
        failed_count,
        pending_count,
        failure_rate,
        grade_completion_rate,
        midterm_count,
        avg_midterm_score,
        final_count,
        avg_final_score,
        avg_total_score,
        mart_snapshot_id,
        source_gold_snapshot_ids,
        source_dataset_ids,
        recipe_version,
        published_at,
        quality_limitations
    FROM gold.course_class_performance
    WHERE owner_department_id = ANY(:allowed_department_ids)
      AND academic_year = :academic_year
      AND semester_code = :semester_code
      AND course_code = :course_code
    ORDER BY failure_rate DESC NULLS LAST, total_enrollments DESC, class_code ASC
    LIMIT :limit
"""


async def query_course_class_performance(
    session: AsyncSession,
    auth: AIAuthContext,
    *,
    academic_year: str,
    semester_code: str,
    course_code: str,
    limit: int = MAX_RESULT_ROWS,
) -> GoldQueryResult:
    """Kết quả theo lớp học phần của một học phần trong `gold.course_class_performance`, theo phòng."""
    from datetime import UTC, datetime, timedelta

    spec = validate_query_spec(
        "gold.course_class_performance", "course_class_performance", "failure_rate", "class_code"
    )
    auth.require_domain(spec.domain)
    limitations: list[str] = [spec.cross_scope_restriction_note]
    if not auth.department_ids:
        return GoldQueryResult(
            status=PublicationGateStatus.NO_PUBLISHED_DATA,
            rows=(),
            evidence=[],
            limitations=tuple(limitations),
            freshness_warning=False,
        )

    bounded_limit = max(1, min(limit, MAX_RESULT_ROWS))
    filters_applied = {
        "dataset_key": "gold.course_class_performance",
        "academic_year": academic_year,
        "semester_code": semester_code,
        "course_code": course_code,
        "limit": bounded_limit,
    }
    try:
        result = await session.execute(
            text(_COURSE_CLASS_PERFORMANCE_SQL),
            {
                "allowed_department_ids": sorted(auth.department_ids),
                "academic_year": academic_year,
                "semester_code": semester_code,
                "course_code": course_code,
                "limit": bounded_limit,
            },
        )
        raw_rows = [dict(row) for row in result.mappings()]
    except SQLAlchemyError as exc:
        logger.warning(
            "Không đọc được gold.course_class_performance (%s: %s)", type(exc).__name__, exc
        )
        raise AppException(
            "Không thể truy vấn kết quả theo lớp học phần từ tầng Gold.",
            code="SOURCE_UNAVAILABLE",
            status_code=503,
        ) from exc

    now = datetime.now(UTC)
    max_age = timedelta(hours=spec.max_staleness_hours)
    stale = False
    valid_rows: list[dict[str, Any]] = []
    evidence: list[EvidenceItem] = []
    for row in raw_rows:
        pub_at = row.get("published_at")
        if not row.get("mart_snapshot_id") or pub_at is None:
            continue
        if isinstance(pub_at, str):
            pub_at = datetime.fromisoformat(pub_at.replace("Z", "+00:00"))
        if pub_at.tzinfo is None:
            pub_at = pub_at.replace(tzinfo=UTC)
        stale = stale or now - pub_at > max_age
        for note in row.get("quality_limitations") or []:
            if note not in limitations:
                limitations.append(str(note))
        valid_rows.append(row)
        src_ds_ids = row.get("source_dataset_ids") or []
        src_snap_ids = row.get("source_gold_snapshot_ids") or []
        evidence.append(
            EvidenceItem(
                dataset_key="gold.course_class_performance",
                dataset_id=int(src_ds_ids[0]) if src_ds_ids else 0,
                domain="academic",
                scope=f"department:{row['owner_department_id']}",
                gold_snapshot_id=str(row["mart_snapshot_id"]),
                silver_snapshot_id=",".join(str(s) for s in src_snap_ids) or "unknown",
                recipe_version=str(row.get("recipe_version") or "course-class-performance-v1"),
                published_at=pub_at,
                metric_key="course_class_performance",
                metric_value=int(row["total_enrollments"]),
                counting_unit="enrollments",
                dimensions={
                    "academic_year": str(row["academic_year"]),
                    "semester_code": str(row["semester_code"]),
                    "course_code": str(row["course_code"]),
                    "class_code": str(row["class_code"]),
                },
                filters_applied=filters_applied,
                row_count=len(raw_rows),
                freshness_warning=False,
                data_coverage=None,
                limitations=[],
            )
        )

    if not valid_rows:
        return GoldQueryResult(
            status=PublicationGateStatus.NO_PUBLISHED_DATA,
            rows=(),
            evidence=[],
            limitations=tuple(limitations),
            freshness_warning=False,
        )
    if stale:
        limitations.append(
            f"Dữ liệu theo lớp học phần vượt quá ngưỡng tươi mới {spec.max_staleness_hours} giờ."
        )
    return GoldQueryResult(
        status=PublicationGateStatus.STALE_DATA if stale else PublicationGateStatus.AVAILABLE,
        rows=tuple(valid_rows),
        evidence=evidence,
        limitations=tuple(limitations),
        freshness_warning=stale,
    )
