"""Read course letter-grade rates for one semester or compare two semesters."""

from __future__ import annotations

import re
from typing import Literal, NamedTuple

from app.modules.manager.business_semantics import (
    GRADE_DISTRIBUTION,
    GRADED_MINIMUM,
    RATIO,
    requested_letter_grades,
)
from app.modules.manager.business_sql import MAX_RESULT_ROWS

GRADE_DISTRIBUTION_VIEW = "nlq_academic.course_grade_distribution"
GradeOrder = Literal["increase", "decrease", "highest", "lowest", "all"]

_SEMESTER = re.compile(
    r"\b(?:học\s+kỳ\s+(?P<ordinal>\d{1,2})\s+(?:năm(?:\s+học)?\s+)?"
    r"|HK\s*(?P<code>\d{1,2})\s*[-\u2013]\s*)"
    r"(?P<first_year>\d{4})\s*[-\u2013]\s*(?P<last_year>\d{4})\b",
    re.IGNORECASE,
)
_TOP_COURSES = re.compile(
    r"\b(?:top\s+(\d+)|(\d+)\s+(?:học\s+phần|môn(?:\s+học)?))\b", re.IGNORECASE
)
_MINIMUM_REFERENCE = re.compile(r"\b(?:ít nhất|tối thiểu)\s+\d+\b", re.IGNORECASE)


class ComparisonSettings(NamedTuple):
    baseline_semester: str | None
    current_semester: str
    minimum_graded: int
    limit: int
    grades: tuple[str, ...]
    combine_grades: bool


class GradeComparison(NamedTuple):
    settings: ComparisonSettings
    direction: GradeOrder


class ComparisonQuery(NamedTuple):
    sql: str
    parameters: tuple[str | None, str, int, int, list[str]]


def requested_comparison(question: str) -> ComparisonSettings | None:
    all_grades = GRADE_DISTRIBUTION.search(question) is not None
    if not (RATIO.search(question) or all_grades):
        return None
    selection = requested_letter_grades(question)
    if not selection.labels and not all_grades:
        return None
    codes = _requested_semester_codes(question)
    if not 1 <= len(codes) <= 2:
        return None

    graded_limits = GRADED_MINIMUM.findall(question)
    if len(graded_limits) != len(_MINIMUM_REFERENCE.findall(question)):
        return None
    minimums = {int(value) for value in graded_limits}
    limits = {int(top or count) for top, count in _TOP_COURSES.findall(question)}
    if len(minimums) > 1 or len(limits) > 1 or 0 in limits:
        return None
    return ComparisonSettings(
        codes[0] if len(codes) == 2 else None,
        codes[-1],
        max(next(iter(minimums), 1), 1),
        min(next(iter(limits), MAX_RESULT_ROWS + 1), MAX_RESULT_ROWS + 1),
        selection.labels,
        selection.combine,
    )


def configured_review_semester(question: str) -> str | None:
    wording = question.casefold()
    if not all(term in wording for term in ("rà soát", "ngưỡng", "hệ thống")):
        return None
    if requested_letter_grades(question).labels != ("F",):
        return None
    if _MINIMUM_REFERENCE.search(question) or _TOP_COURSES.search(question):
        return None
    codes = _requested_semester_codes(question)
    return codes[0] if len(codes) == 1 else None


def _requested_semester_codes(question: str) -> list[str]:
    semesters: set[tuple[int, int, int]] = set()
    for match in _SEMESTER.finditer(question):
        year, end_year = int(match["first_year"]), int(match["last_year"])
        number = int(match["ordinal"] or match["code"])
        if end_year != year + 1 or number < 1:
            return []
        semesters.add((year, number, end_year))
    return [f"HK{number}-{year}-{end_year}" for year, number, end_year in sorted(semesters)]


def build_query(comparison: GradeComparison) -> ComparisonQuery:
    settings = comparison.settings
    filter_and_order = {
        "increase": "WHERE change_pp > 0 ORDER BY change_pp DESC, course_code, letter_grade",
        "decrease": "WHERE change_pp < 0 ORDER BY change_pp ASC, course_code, letter_grade",
        "highest": "ORDER BY current_rate DESC, course_code, letter_grade",
        "lowest": "ORDER BY current_rate ASC, course_code, letter_grade",
        "all": "ORDER BY course_code, letter_grade",
    }[comparison.direction]
    if settings.combine_grades:
        targets = "SELECT $5::text[] AS grade_labels"
    elif settings.grades:
        targets = "SELECT ARRAY[grade] AS grade_labels FROM UNNEST($5::text[]) AS selected(grade)"
    else:
        targets = """
        SELECT ARRAY[grade] AS grade_labels
        FROM (
            SELECT UNNEST($5::text[]) AS grade
            UNION SELECT jsonb_object_keys(c.current_counts)
            UNION SELECT jsonb_object_keys(c.baseline_counts)
        ) observed
        """
    projection = (
        "course_code, course_name, letter_grade, baseline_semester, current_semester, "
        "baseline_graded_count, current_graded_count, baseline_grade_count, current_grade_count, "
        "ROUND(baseline_rate, 2) AS baseline_grade_rate_percent, "
        "ROUND(current_rate, 2) AS current_grade_rate_percent, "
        "ROUND(change_pp, 2) AS change_percentage_points"
        if settings.baseline_semester
        else "course_code, course_name, letter_grade, current_semester AS semester_code, "
        "current_graded_count AS graded_count, current_grade_count AS grade_count, "
        "ROUND(current_rate, 2) AS grade_rate_percent"
    )
    sql = f"""
WITH courses AS (
    SELECT recent.course_code, recent.course_name,
           baseline.semester_code AS baseline_semester, recent.semester_code AS current_semester,
           baseline.graded_count AS baseline_graded_count, recent.graded_count AS current_graded_count,
           baseline.grade_counts AS baseline_counts, recent.grade_counts AS current_counts
    FROM {GRADE_DISTRIBUTION_VIEW} recent
    LEFT JOIN {GRADE_DISTRIBUTION_VIEW} baseline
        ON baseline.course_code = recent.course_code AND baseline.semester_code = $1::text
    WHERE recent.semester_code = $2 AND recent.graded_count >= $3::bigint
      AND ($1::text IS NULL OR baseline.graded_count >= $3::bigint)
), rates AS (
    SELECT c.course_code, c.course_name, array_to_string(g.grade_labels, ', ') AS letter_grade,
           c.baseline_semester, c.current_semester, c.baseline_graded_count, c.current_graded_count,
           n.baseline_grade_count, n.current_grade_count,
           100.0 * n.baseline_grade_count / NULLIF(c.baseline_graded_count, 0) AS baseline_rate,
           100.0 * n.current_grade_count / NULLIF(c.current_graded_count, 0) AS current_rate
    FROM courses c
    CROSS JOIN LATERAL ({targets}) g
    CROSS JOIN LATERAL (
        SELECT SUM(COALESCE((c.baseline_counts ->> grade)::bigint, 0))::bigint AS baseline_grade_count,
               SUM(COALESCE((c.current_counts ->> grade)::bigint, 0))::bigint AS current_grade_count
        FROM UNNEST(g.grade_labels) AS selected(grade)
    ) n
), compared AS (
    SELECT *, current_rate - baseline_rate AS change_pp FROM rates
)
SELECT {projection}
FROM compared
{filter_and_order}
LIMIT $4
""".strip()
    return ComparisonQuery(
        sql,
        (
            settings.baseline_semester,
            settings.current_semester,
            settings.minimum_graded,
            settings.limit,
            list(settings.grades),
        ),
    )
