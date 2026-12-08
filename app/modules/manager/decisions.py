"""Server-owned SQL for analytical recommendations."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from app.core.config import settings
from app.modules.manager.business_sql import MAX_RESULT_ROWS
from app.repositories.manager_report_repo import dataset_scope
from app.shared.reporting import ReportFilters

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess


async def grade_review(
    db: AsyncSession, reader: ManagerAccess, semester_code: str, dataset_id: int | None
) -> tuple[list[dict[str, Any]], list[int], bool, str]:
    scope, params = dataset_scope(reader, ReportFilters(domain="academic", dataset_id=dataset_id))
    rate = settings.nlq_grade_review_rate
    minimum = settings.nlq_grade_review_min_count
    # The last Gold job attributes each grade to its dataset. Deduplicate identities before counting.
    query = text(
        """
        WITH scoped_grades AS (
            SELECT DISTINCT g.enrollment_grade_id, d.dataset_id
            FROM app.gold_record_identity i
            JOIN app.gold_job j ON j.job_id = i.last_gold_job_id
            JOIN app.dataset d ON d.dataset_id = j.dataset_id AND d.domain = j.domain
            JOIN app.enrollment_grade g
              ON g.enrollment_grade_id = CAST(i.target_key->>'enrollment_grade_id' AS bigint)
            WHERE i.entity = 'enrollment_grade' AND """
        + scope
        + """
        ), course_counts AS (
            SELECT source.dataset_id, s.semester_code, c.course_code, c.course_name,
                   count(*) AS graded_count,
                   count(*) FILTER (WHERE g.letter_grade = 'F') AS failed_count
            FROM scoped_grades source
            JOIN app.enrollment_grade g USING (enrollment_grade_id)
            JOIN app.enrollment e USING (enrollment_id)
            JOIN app.class cl USING (class_id)
            JOIN app.semester s USING (semester_id)
            JOIN app.course c USING (course_id)
            WHERE s.semester_code = :semester_code
              AND g.letter_grade IN ('A', 'B+', 'B', 'C+', 'C', 'D+', 'D', 'F')
            GROUP BY source.dataset_id, s.semester_code, c.course_code, c.course_name
            HAVING count(*) >= :minimum
        )
        SELECT dataset_id, semester_code, course_code, course_name, graded_count, failed_count,
               round(100.0 * failed_count / graded_count, 2) AS fail_rate_percent,
               100.0 * failed_count >= CAST(:rate AS numeric) * graded_count AS needs_review
        FROM course_counts
        ORDER BY needs_review DESC, 100.0 * failed_count / graded_count DESC, dataset_id, course_code
        LIMIT :maximum
        """
    )
    rows = (
        (
            await db.execute(
                query,
                {
                    **params,
                    "semester_code": semester_code,
                    "minimum": minimum,
                    "rate": rate,
                    "maximum": MAX_RESULT_ROWS + 1,
                },
            )
        )
        .mappings()
        .all()
    )
    result = [
        {**row, "fail_rate_percent": float(row["fail_rate_percent"])}
        for row in rows[:MAX_RESULT_ROWS]
    ]
    note = (
        f"Đánh dấu rà soát khi tỷ lệ điểm F từ {rate:g}% và có ít nhất {minimum} lượt có điểm chữ. "
        "Kết quả tính theo từng dataset và học phần trong học kỳ đã chọn."
    )
    return result, sorted({row["dataset_id"] for row in result}), len(rows) > MAX_RESULT_ROWS, note
