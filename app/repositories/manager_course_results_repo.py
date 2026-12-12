"""Kết quả học tập theo học phần và lớp cho trang tổng quan của Trưởng phòng Đào tạo.

Đọc từ `gold.course_performance` và `gold.course_class_performance` (dữ liệu đã công bố),
cùng nguồn với trợ lý AI, nên số trên trang tổng quan và câu trả lời của AI luôn khớp nhau.
Chỉ đọc dữ liệu của các phòng mà trưởng phòng phụ trách.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.academic_thresholds import FAILURE_RATE_ALERT_PCT, GRADE_COMPLETION_TARGET_PCT
from app.core.exceptions import AppException
from app.modules.manager.analytics_schemas import (
    AcademicPeriod,
    ClassResultItem,
    CourseResultItem,
    CourseResultsFilters,
    CourseResultsResponse,
    CourseResultsSummary,
    FacultyResultItem,
    ScoreBandItem,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess


_PERIODS_SQL = """
SELECT DISTINCT academic_year, semester_code
FROM gold.course_performance
WHERE owner_department_id = ANY(:departments)
"""

_COURSES_SQL = """
SELECT course_code, course_name, academic_year, semester_code, total_enrollments, graded_count,
       passed_count, failed_count, pending_count, failure_rate, grade_completion_rate, published_at
FROM gold.course_performance
WHERE owner_department_id = ANY(:departments)
  AND (academic_year, semester_code) IN ((:year, :semester), (:prev_year, :prev_semester))
"""

_CLASSES_SQL = """
SELECT course_code, class_code, primary_lecturer_code, graded_count, failed_count, pending_count,
       failure_rate, grade_completion_rate, midterm_count, avg_midterm_score, final_count,
       avg_final_score
FROM gold.course_class_performance
WHERE owner_department_id = ANY(:departments)
  AND academic_year = :year AND semester_code = :semester
"""


# Học phần -> khoa qua chương trình đào tạo (một học phần dùng chung nhiều chương trình thì lấy khoa
# có mã nhỏ nhất, giống trang Tổ chức giảng dạy). Mã và tên lấy từ cùng một dòng khoa: MIN riêng từng
# cột sẽ ghép mã khoa này với tên khoa khác, làm hai khoa hiện cùng một tên.
_COURSE_FACULTY_SQL = """
SELECT DISTINCT ON (c.course_code) c.course_code, f.faculty_code, f.faculty_name
FROM app.course c
JOIN app.curriculum_course cc ON cc.course_id = c.course_id
JOIN app.curriculum cu ON cu.curriculum_id = cc.curriculum_id
JOIN app.program p ON p.program_id = cu.program_id
JOIN app.major m ON m.major_id = p.major_id
JOIN app.faculty f ON f.faculty_id = m.faculty_id
WHERE c.course_code = ANY(:codes)
ORDER BY c.course_code, f.faculty_code
"""

# Dự phòng khi chưa học phần nào gắn được khoa qua khung chương trình: tính tỷ lệ đạt theo KHOA CỦA
# SINH VIÊN (sinh viên → chương trình → ngành → khoa), cùng bộ lọc lượt học như _SCORES_SQL.
_STUDENT_FACULTY_SQL = """
SELECT f.faculty_code, f.faculty_name, c.course_code,
       COUNT(*) AS total_enrollments,
       COUNT(g.total_score) FILTER (WHERE g.total_score BETWEEN 0 AND 10) AS graded_count,
       COUNT(*) FILTER (WHERE g.total_score >= 0 AND g.total_score < 4) AS failed_count
FROM app.enrollment e
JOIN app.class k ON k.class_id = e.class_id
JOIN app.course c ON c.course_id = k.course_id
JOIN app.semester se ON se.semester_id = k.semester_id
JOIN app.student s ON s.student_id = e.student_id
JOIN app.program p ON p.program_id = s.program_id
JOIN app.major m ON m.major_id = p.major_id
JOIN app.faculty f ON f.faculty_id = m.faculty_id
LEFT JOIN app.enrollment_grade g ON g.enrollment_id = e.enrollment_id
WHERE se.academic_year = :year AND se.semester_code = :semester
  AND c.course_code = ANY(:codes)
  AND UPPER(e.enrollment_status) NOT IN ('CANCELLED', 'CANCELED', 'DROPPED', 'WITHDRAWN')
GROUP BY f.faculty_code, f.faculty_name, c.course_code
"""


# Thang điểm chữ hệ tín chỉ: mốc dưới của từng mức điểm tổng kết.
SCORE_BANDS: tuple[tuple[str, float, str], ...] = (
    ("A", 8.5, "8,5-10 (A)"),
    ("B", 7.0, "7-8,4 (B)"),
    ("C", 5.5, "5,5-6,9 (C)"),
    ("D", 4.0, "4-5,4 (D)"),
    ("F", 0.0, "Dưới 4 (F)"),
)

# Phân bố điểm tổng kết theo học phần, chỉ lấy lượt đăng ký còn hiệu lực và điểm hợp lệ.
_SCORES_SQL = """
SELECT c.course_code,
       COUNT(*) AS scored_count,
       AVG(g.total_score) AS avg_total_score,
       COUNT(*) FILTER (WHERE g.total_score >= 8.5) AS band_a,
       COUNT(*) FILTER (WHERE g.total_score >= 7 AND g.total_score < 8.5) AS band_b,
       COUNT(*) FILTER (WHERE g.total_score >= 5.5 AND g.total_score < 7) AS band_c,
       COUNT(*) FILTER (WHERE g.total_score >= 4 AND g.total_score < 5.5) AS band_d,
       COUNT(*) FILTER (WHERE g.total_score < 4) AS band_f
FROM app.enrollment_grade g
JOIN app.enrollment e ON e.enrollment_id = g.enrollment_id
JOIN app.class k ON k.class_id = e.class_id
JOIN app.course c ON c.course_id = k.course_id
JOIN app.semester se ON se.semester_id = k.semester_id
WHERE se.academic_year = :year AND se.semester_code = :semester
  AND c.course_code = ANY(:codes)
  AND g.total_score BETWEEN 0 AND 10
  AND UPPER(e.enrollment_status) NOT IN ('CANCELLED', 'CANCELED', 'DROPPED', 'WITHDRAWN')
GROUP BY c.course_code
"""

_LECTURER_NAMES_SQL = """
SELECT employee_code, full_name FROM app.employee WHERE employee_code = ANY(:codes)
"""


def _num(value: Any) -> float | None:
    if value is None:
        return None
    return float(value) if isinstance(value, (int, float, Decimal)) else None


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _rate(part: int, whole: int) -> float | None:
    return round(part * 100.0 / whole, 1) if whole else None


def period_label(academic_year: str, semester_code: str) -> str:
    """ "HK1-2026-2027" + "2026-2027" -> "HK1 · 2026-2027" (mã học kỳ có thể đã chứa năm học)."""
    short = semester_code.removesuffix(f"-{academic_year}").strip() or semester_code
    return f"{short} · {academic_year}"


def sort_periods(pairs: Sequence[tuple[str, str]]) -> list[AcademicPeriod]:
    """Mới nhất trước: năm học giảm dần, rồi mã học kỳ giảm dần."""
    ordered = sorted(set(pairs), key=lambda p: (p[0], p[1]), reverse=True)
    return [
        AcademicPeriod(academic_year=y, semester_code=s, label=period_label(y, s))
        for y, s in ordered
    ]


def summarize(rows: Sequence[Mapping[str, Any]]) -> CourseResultsSummary | None:
    if not rows:
        return None
    graded = sum(_int(r.get("graded_count")) for r in rows)
    failed = sum(_int(r.get("failed_count")) for r in rows)
    enrolled = sum(_int(r.get("total_enrollments")) for r in rows)
    pending = sum(_int(r.get("pending_count")) for r in rows)
    return CourseResultsSummary(
        course_count=len(rows),
        total_enrollments=enrolled,
        graded_count=graded,
        failed_count=failed,
        pending_count=pending,
        failure_rate=_rate(failed, graded),
        grade_completion_rate=_rate(graded, enrolled),
        courses_above_alert=sum(
            1 for r in rows if (_num(r.get("failure_rate")) or 0.0) >= FAILURE_RATE_ALERT_PCT
        ),
        courses_below_completion_target=sum(
            1
            for r in rows
            if (rate := _num(r.get("grade_completion_rate"))) is not None
            and rate < GRADE_COMPLETION_TARGET_PCT
        ),
    )


def _round2(value: Any) -> float | None:
    return None if value is None else round(float(value), 2)


def _weighted(rows: Sequence[Mapping[str, Any]], value_key: str, count_key: str) -> float | None:
    total = sum(_int(r.get(count_key)) for r in rows if _num(r.get(value_key)) is not None)
    if not total:
        return None
    acc = sum((_num(r.get(value_key)) or 0.0) * _int(r.get(count_key)) for r in rows)
    return round(acc / total, 2)


def summarize_faculties(courses: Sequence[CourseResultItem]) -> list[FacultyResultItem]:
    """Gộp theo khoa; tỷ lệ tính theo lượt có điểm, không lấy trung bình tỷ lệ của học phần."""
    groups: dict[str, list[CourseResultItem]] = defaultdict(list)
    names: dict[str, str] = {}
    for course in courses:
        if course.faculty_code:
            groups[course.faculty_code].append(course)
            names[course.faculty_code] = course.faculty_name or course.faculty_code
    items = []
    for code, rows in groups.items():
        graded = sum(r.graded_count for r in rows)
        failed = sum(r.failed_count for r in rows)
        items.append(
            FacultyResultItem(
                faculty_code=code,
                faculty_name=names[code],
                course_count=len(rows),
                total_enrollments=sum(r.total_enrollments for r in rows),
                graded_count=graded,
                failed_count=failed,
                failure_rate=_rate(failed, graded),
                courses_above_alert=sum(
                    1 for r in rows if (r.failure_rate or 0.0) >= FAILURE_RATE_ALERT_PCT
                ),
            )
        )
    items.sort(key=lambda f: (-(f.failure_rate or 0.0), f.faculty_name))
    return items


def summarize_student_faculties(rows: Sequence[Mapping[str, Any]]) -> list[FacultyResultItem]:
    """Tỷ lệ đạt theo khoa của sinh viên. rows: (faculty_code, faculty_name, course_code,
    total_enrollments, graded_count, failed_count). Tỷ lệ tính theo lượt có điểm; "học phần vượt
    ngưỡng cảnh báo" xét tỷ lệ không đạt của sinh viên khoa đó trong từng học phần."""
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    names: dict[str, str] = {}
    for row in rows:
        code = str(row["faculty_code"])
        groups[code].append(row)
        names[code] = str(row.get("faculty_name") or code)
    items = []
    for code, group in groups.items():
        graded = sum(_int(r.get("graded_count")) for r in group)
        failed = sum(_int(r.get("failed_count")) for r in group)
        items.append(
            FacultyResultItem(
                faculty_code=code,
                faculty_name=names[code],
                course_count=len({str(r["course_code"]) for r in group}),
                total_enrollments=sum(_int(r.get("total_enrollments")) for r in group),
                graded_count=graded,
                failed_count=failed,
                failure_rate=_rate(failed, graded),
                courses_above_alert=sum(
                    1
                    for r in group
                    if (_rate(_int(r.get("failed_count")), _int(r.get("graded_count"))) or 0.0)
                    >= FAILURE_RATE_ALERT_PCT
                ),
            )
        )
    items.sort(key=lambda f: (-(f.failure_rate or 0.0), f.faculty_name))
    return items


def build_response(
    *,
    periods: list[AcademicPeriod],
    period: AcademicPeriod | None,
    previous: AcademicPeriod | None,
    course_rows: Sequence[Mapping[str, Any]],
    class_rows: Sequence[Mapping[str, Any]],
    faculty_by_course: Mapping[str, tuple[str, str]] | None = None,
    student_faculty_rows: Sequence[Mapping[str, Any]] | None = None,
    score_rows: Sequence[Mapping[str, Any]] | None = None,
    lecturer_names: Mapping[str, str] | None = None,
) -> CourseResultsResponse:
    faculty_by_course = faculty_by_course or {}
    lecturer_names = lecturer_names or {}
    scores_by_course = {str(r["course_code"]): r for r in score_rows or []}

    def in_period(r: Mapping[str, Any], p: AcademicPeriod | None) -> bool:
        return p is not None and (r.get("academic_year"), r.get("semester_code")) == (
            p.academic_year,
            p.semester_code,
        )

    current = [r for r in course_rows if in_period(r, period)]
    before = [r for r in course_rows if in_period(r, previous)]
    classes_by_course: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for c in class_rows:
        classes_by_course[str(c.get("course_code"))].append(c)

    courses = [
        CourseResultItem(
            course_code=str(r["course_code"]),
            course_name=r.get("course_name"),
            faculty_code=faculty_by_course.get(str(r["course_code"]), (None, None))[0],
            faculty_name=faculty_by_course.get(str(r["course_code"]), (None, None))[1],
            class_count=len(classes_by_course[str(r["course_code"])]),
            total_enrollments=_int(r.get("total_enrollments")),
            graded_count=_int(r.get("graded_count")),
            passed_count=_int(r.get("passed_count")),
            failed_count=_int(r.get("failed_count")),
            pending_count=_int(r.get("pending_count")),
            failure_rate=_num(r.get("failure_rate")),
            grade_completion_rate=_num(r.get("grade_completion_rate")),
            avg_midterm_score=_weighted(
                classes_by_course[str(r["course_code"])], "avg_midterm_score", "midterm_count"
            ),
            avg_final_score=_weighted(
                classes_by_course[str(r["course_code"])], "avg_final_score", "final_count"
            ),
            scored_count=_int(scores_by_course.get(str(r["course_code"]), {}).get("scored_count")),
            avg_total_score=_round2(
                scores_by_course.get(str(r["course_code"]), {}).get("avg_total_score")
            ),
        )
        for r in current
    ]
    courses.sort(key=lambda c: (-(c.failure_rate or 0.0), c.course_code))
    classes = [
        ClassResultItem(
            course_code=str(c["course_code"]),
            class_code=str(c["class_code"]),
            lecturer_code=c.get("primary_lecturer_code"),
            lecturer_name=lecturer_names.get(str(c.get("primary_lecturer_code"))),
            graded_count=_int(c.get("graded_count")),
            failed_count=_int(c.get("failed_count")),
            pending_count=_int(c.get("pending_count")),
            failure_rate=_num(c.get("failure_rate")),
            grade_completion_rate=_num(c.get("grade_completion_rate")),
            avg_midterm_score=_num(c.get("avg_midterm_score")),
            avg_final_score=_num(c.get("avg_final_score")),
        )
        for c in class_rows
    ]
    classes.sort(key=lambda c: (c.course_code, -(c.failure_rate or 0.0), c.class_code))
    published = [r.get("published_at") for r in current if r.get("published_at") is not None]
    current_codes = {c.course_code for c in courses}
    scored = [r for code, r in scores_by_course.items() if code in current_codes]
    scored_total = sum(_int(r.get("scored_count")) for r in scored)
    score_bands = (
        [
            ScoreBandItem(
                key=key,  # type: ignore[arg-type]
                label=label,
                min_score=low,
                count=sum(_int(r.get(f"band_{key.lower()}")) for r in scored),
            )
            for key, low, label in SCORE_BANDS
        ]
        if scored_total
        else []
    )
    avg_total = (
        round(
            sum(float(r["avg_total_score"]) * _int(r.get("scored_count")) for r in scored)
            / scored_total,
            2,
        )
        if scored_total
        else None
    )
    by_course_faculty = summarize_faculties(courses)
    return CourseResultsResponse(
        periods=periods,
        period=period,
        previous_period=previous if before else None,
        alert_failure_rate=FAILURE_RATE_ALERT_PCT,
        completion_target=GRADE_COMPLETION_TARGET_PCT,
        published_at=max(published) if published else None,
        summary=summarize(current),
        previous_summary=summarize(before),
        courses=courses,
        classes=classes,
        faculties=by_course_faculty or summarize_student_faculties(student_faculty_rows or []),
        faculty_basis="course" if by_course_faculty or not student_faculty_rows else "student",
        unmapped_course_count=sum(1 for c in courses if not c.faculty_code),
        score_bands=score_bands,
        scored_count=scored_total,
        avg_total_score=avg_total,
    )


async def _read_class_rows(db: AsyncSession, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Số liệu theo lớp là phần bổ sung: chưa có thì trang vẫn hiện số liệu theo học phần."""
    try:
        async with db.begin_nested():
            result = await db.execute(text(_CLASSES_SQL), params)
            return [dict(r) for r in result.mappings()]
    except SQLAlchemyError:
        return []


async def _read_course_faculties(db: AsyncSession, codes: list[str]) -> dict[str, tuple[str, str]]:
    """Khoa của học phần là phần bổ sung: lỗi thì trang vẫn hiện số liệu theo học phần."""
    if not codes:
        return {}
    try:
        async with db.begin_nested():
            result = await db.execute(text(_COURSE_FACULTY_SQL), {"codes": codes})
            return {
                str(r["course_code"]): (str(r["faculty_code"]), str(r["faculty_name"]))
                for r in result.mappings()
            }
    except SQLAlchemyError:
        return {}


async def _read_optional(
    db: AsyncSession, sql: str, params: dict[str, Any]
) -> list[dict[str, Any]]:
    """Phần bổ sung (phân bố điểm, tên giảng viên): lỗi thì trang vẫn hiện số liệu chính."""
    try:
        async with db.begin_nested():
            return [dict(r) for r in (await db.execute(text(sql), params)).mappings()]
    except SQLAlchemyError:
        return []


async def read_course_results(
    db: AsyncSession, access: ManagerAccess, filters: CourseResultsFilters
) -> CourseResultsResponse:
    access.require_scope("academic")
    departments = sorted(dept_id for area, dept_id in access.scopes if area == "academic")
    try:
        pairs = [
            (str(r["academic_year"]), str(r["semester_code"]))
            for r in (await db.execute(text(_PERIODS_SQL), {"departments": departments})).mappings()
        ]
        periods = sort_periods(pairs)
        period = next(
            (
                p
                for p in periods
                if (not filters.academic_year or p.academic_year == filters.academic_year)
                and (not filters.semester_code or p.semester_code == filters.semester_code)
            ),
            None,
        )
        if period is None:
            return build_response(
                periods=periods, period=None, previous=None, course_rows=[], class_rows=[]
            )
        index = periods.index(period)
        previous = periods[index + 1] if index + 1 < len(periods) else None
        params = {
            "departments": departments,
            "year": period.academic_year,
            "semester": period.semester_code,
            "prev_year": previous.academic_year if previous else period.academic_year,
            "prev_semester": previous.semester_code if previous else period.semester_code,
        }
        course_rows = [dict(r) for r in (await db.execute(text(_COURSES_SQL), params)).mappings()]
        class_rows = await _read_class_rows(db, params)
        codes = sorted({str(r["course_code"]) for r in course_rows})
        faculty_by_course = await _read_course_faculties(db, codes)
        student_faculty_rows = (
            await _read_optional(db, _STUDENT_FACULTY_SQL, {**params, "codes": codes})
            if codes and not faculty_by_course
            else []
        )
        score_rows = (
            await _read_optional(db, _SCORES_SQL, {**params, "codes": codes}) if codes else []
        )
        lecturer_codes = sorted(
            {str(c["primary_lecturer_code"]) for c in class_rows if c.get("primary_lecturer_code")}
        )
        lecturer_names = {
            str(r["employee_code"]): str(r["full_name"])
            for r in (
                await _read_optional(db, _LECTURER_NAMES_SQL, {"codes": lecturer_codes})
                if lecturer_codes
                else []
            )
        }
    except SQLAlchemyError as exc:
        raise AppException(
            "Chưa đọc được kết quả học tập đã công bố. Vui lòng thử lại sau.",
            code="COURSE_RESULTS_UNAVAILABLE",
            status_code=503,
        ) from exc
    return build_response(
        periods=periods,
        period=period,
        previous=previous,
        course_rows=course_rows,
        class_rows=class_rows,
        faculty_by_course=faculty_by_course,
        student_faculty_rows=student_faculty_rows,
        score_rows=score_rows,
        lecturer_names=lecturer_names,
    )
