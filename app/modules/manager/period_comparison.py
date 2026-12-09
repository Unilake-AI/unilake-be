"""Compare authorized business record counts over the same dates in multiple years."""

from __future__ import annotations

import re
from datetime import date
from typing import Literal, NamedTuple

from app.core.exceptions import AppException
from app.modules.manager.business_sql import MAX_RESULT_ROWS
from app.shared.reporting import Domain  # noqa: TC001

PeriodMetric = Literal["employee_hires", "admission_preferences", "course_registrations"]


class MetricSource(NamedTuple):
    domain: Domain
    view: str
    id_column: str
    date_column: str


SOURCES: dict[PeriodMetric, MetricSource] = {
    "employee_hires": MetricSource("hr", "nlq_hr.employees", "employee_id", "hire_date"),
    "admission_preferences": MetricSource(
        "admissions", "nlq_admissions.applications", "admission_id", "application_date"
    ),
    "course_registrations": MetricSource(
        "academic", "nlq_academic.enrollments", "enrollment_id", "enrollment_date"
    ),
}

_YEAR = r"\d{4}\b"
_YEAR_RANGE_SEPARATOR = r"(?:đến|tới|[-\u2013])"
_REPEATED_DATES = re.compile(
    r"\btừ\s+(?:ngày\s+)?(?P<start_day>\d{1,2})/(?P<start_month>\d{1,2})\s+"
    r"(?:đến|tới)\s+(?:hết\s+)?(?:ngày\s+)?(?P<end_day>\d{1,2})/(?P<end_month>\d{1,2})\s+"
    r"(?:(?:của|trong)\s+)?(?:(?:các|từng)\s+)?năm\s+"
    rf"(?P<years>{_YEAR}(?:\s*{_YEAR_RANGE_SEPARATOR}\s*(?:năm\s+)?{_YEAR}"
    rf"|(?:\s*(?:,\s*(?:và\s+)?|và\s+|&\s*)(?:năm\s+)?{_YEAR})+))"
    rf"(?!\s*(?:,|và|&|{_YEAR_RANGE_SEPARATOR})\s*(?:và\s+)?(?:năm\s+)?{_YEAR})",
    re.IGNORECASE,
)


class AnnualPeriod(NamedTuple):
    year: int
    start_date: date
    end_date: date


class PeriodComparison(NamedTuple):
    metric: PeriodMetric
    periods: tuple[AnnualPeriod, ...]
    include_change: bool


class PeriodQuery(NamedTuple):
    sql: str
    domain: Domain
    view: str
    parameters: tuple[list[int], list[date], list[date]]


def requested_periods(question: str) -> tuple[AnnualPeriod, ...]:
    match = _REPEATED_DATES.search(question)
    if not match:
        return ()
    year_selection = match["years"]
    explicit_years = [int(year) for year in re.findall(_YEAR, year_selection)]
    if re.search(_YEAR_RANGE_SEPARATOR, year_selection, re.IGNORECASE):
        first_year, last_year = sorted(explicit_years)
        years = tuple(range(first_year, last_year + 1))
    else:
        years = tuple(sorted(set(explicit_years)))
    if len(years) < 2:
        return ()
    if len(years) > MAX_RESULT_ROWS:
        raise _invalid_period()

    try:
        periods = tuple(
            AnnualPeriod(
                year,
                date(year, int(match["start_month"]), int(match["start_day"])),
                date(year, int(match["end_month"]), int(match["end_day"])),
            )
            for year in years
        )
    except ValueError:
        raise _invalid_period() from None
    if any(period.start_date > period.end_date for period in periods):
        raise _invalid_period()
    return periods


def build_query(comparison: PeriodComparison) -> PeriodQuery:
    source = SOURCES[comparison.metric]
    difference = (
        ", CASE WHEN period_year = LAG(period_year) OVER (ORDER BY period_year) + 1 "
        "THEN total - LAG(total) OVER (ORDER BY period_year) END AS change_from_previous_year"
        if comparison.include_change
        else ""
    )
    sql = f"""
WITH requested_periods AS (
    SELECT period_year, start_date, end_date
    FROM UNNEST($1::integer[], $2::date[], $3::date[]) AS p(period_year, start_date, end_date)
), totals AS (
    SELECT p.period_year, p.start_date, p.end_date, COUNT(r.{source.id_column}) AS total
    FROM requested_periods p
    LEFT JOIN {source.view} r
        ON r.{source.date_column} >= p.start_date AND r.{source.date_column} < p.end_date + 1
    GROUP BY p.period_year, p.start_date, p.end_date
)
SELECT period_year AS year, start_date, end_date, total{difference}
FROM totals ORDER BY period_year
""".strip()
    return PeriodQuery(
        sql,
        source.domain,
        source.view,
        (
            [period.year for period in comparison.periods],
            [period.start_date for period in comparison.periods],
            [period.end_date for period in comparison.periods],
        ),
    )


def _invalid_period() -> AppException:
    return AppException(
        "Các mốc ngày phải hợp lệ và ngày bắt đầu phải trước hoặc bằng ngày kết thúc trong từng năm",
        code="INVALID_NLQ_PERIOD",
        status_code=422,
    )
