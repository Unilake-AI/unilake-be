"""Business definitions shared by the initial and corrected NLQ queries."""

from __future__ import annotations

import re
from typing import NamedTuple

GRADE_FAILURE_RATE = (
    "For tỷ lệ điểm F by học phần in one semester, use the view nlq_academic.course_grade_statistics. "
    "Select course_code, course_name, graded_count, failed_count and fail_rate_percent from that view. "
    "Filter semester_code and the requested sample size in WHERE: graded_count for a minimum of graded attempts, "
    "failed_count for an explicit minimum of F attempts. Sort by fail_rate_percent DESC, course_code ASC and apply the requested LIMIT. "
    "For custom groupings or student-level filters, compute 100.0 * COUNT(*) FILTER (WHERE letter_grade = 'F') "
    "/ NULLIF(COUNT(letter_grade), 0). Count every non-null letter_grade in the denominator. "
    "Apply F only inside the numerator. Output COUNT(letter_grade) as the graded count, and apply the requested minimum "
    "to HAVING COUNT(letter_grade) >= that minimum. Group by course_code and course_name. "
    "Show failed count, graded count and percentage. Rank by the unrounded percentage DESC, then course_code ASC for ties. "
)

ADMISSION_CONFIRMATION_RATE = (
    "Tỷ lệ thí sinh xác nhận trong số trúng tuyển is available in nlq_admissions.applications. "
    "Filter the population to admission_status = 'ACCEPTED'. Compute 100.0 * COUNT(DISTINCT applicant_id) "
    "FILTER (WHERE enrollment_status = 'CONFIRMED') / NULLIF(COUNT(DISTINCT applicant_id), 0). "
    "For rates per method, group by method_code and method_name and return method_name. "
    "Use this population unless the question explicitly requests a different denominator. "
)

RULES = {
    "academic": (
        "Use students for headcount. Khóa with a year filters admission_year. A lớp sinh hoạt uses cohort_code; "
        "join cohort_classes on cohort_code for cohort_name. A lớp học phần uses class_code. "
        "Group grades by course_code for học phần or class_code for lớp học phần. Grades already have course, student and semester keys. "
        "Join grades to students on student_id only when filtering by intake or grouping by major or cohort. "
        "Học kỳ 1 năm học 2026-2027 is semester_code 'HK1-2026-2027'. "
        "A registration is a row of enrollments; check missing grades with a LEFT JOIN on enrollment_id. "
        "Điểm tổng kết uses total_score. Điểm chữ uses letter_grade; a missing letter_grade is not a graded attempt. "
        "For the rate of a letter grade, divide its count by all attempts with a letter grade in the same population. "
        "For a combined group of letter grades, sum each requested grade count and use that same denominator. "
        "Apply graded sample-size limits to the denominator, independently in each semester. "
    ),
    "admissions": (
        "One applications row is a nguyện vọng; count rows for nguyện vọng and DISTINCT applicant_id for thí sinh. "
        "Count or deduplicate people inside each requested group; the same person can be in several groups. "
        "Trúng tuyển means admission_status = 'ACCEPTED'; xác nhận nhập học means enrollment_status = 'CONFIRMED'. "
        "For tỷ lệ xác nhận nhập học default to confirmed among accepted, use the same counting unit for numerator and denominator. "
        "For tỷ lệ trúng tuyển default to accepted divided by all applications or all distinct applicants in the group, as asked. "
        "Group by method_code and method_name for phương thức; separate Điểm thi THPT, Điểm học bạ THPT and Điểm SAT. "
        "Use major_code and major_name for ngành and program_code and program_name for chương trình. "
    ),
    "hr": (
        "Use employees for employee headcount; employee_status = 'ACTIVE' means đang làm việc and 'RESIGNED' means đã nghỉ. "
        "Use hire_date for newly hired employees; the assignment start date is not the hire date. "
        "Each assignments row is one phân công; people by department require COUNT(DISTINCT employee_id) per department. "
        "For working people by department join employees to assignments on employee_id, filter employee_status = 'ACTIVE' "
        "and assignment_status = 'ACTIVE', start_date <= CURRENT_DATE, and (end_date IS NULL OR end_date >= CURRENT_DATE). "
        "Use is_primary = TRUE for phòng công tác chính. Joining lecturers to employees provides status by academic degree. "
        "Có bao nhiêu người đã nghỉ uses current RESIGNED status. A period-specific turnover rate needs a resignation date, "
        "which the views do not provide. Do not use assignment end_date as a resignation date. "
    ),
}

RATIO = re.compile(r"\bt[ỷỉ] (?:lệ|trọng)\b|\bphần trăm\b|\bpercent(?:age)?\b|%", re.IGNORECASE)
FAILING_GRADE = re.compile(r"\bđiểm\s+f\b|\brớt\b|\btrượt\b", re.IGNORECASE)
CONFIRMED_APPLICANTS = re.compile(r"\bxác nhận(?:\s+nhập học)?\b", re.IGNORECASE)
GRADED_MINIMUM = re.compile(
    r"(?:ít nhất|tối thiểu)\s+(\d+)\s+lượt\s+(?:đã\s+)?có\s+điểm\s+chữ\b", re.IGNORECASE
)
COHORT_TIME_REFERENCE = re.compile(
    r"\b(khóa|khoá)\s+(?:tuyển\s+sinh\s+)?(?:năm\s+)?\d{4}\b(?:\s*[-\u2013]\s*\d{4}\b)?",
    re.IGNORECASE,
)
GRADE_DISTRIBUTION = re.compile(
    r"\b(?:phân bố|cơ cấu)\s+(?:các\s+)?điểm chữ\b"
    r"|\bt[ỷỉ]\s+lệ\s+(?:(?:theo|của)\s+)?từng\s+(?:loại\s+)?điểm chữ\b",
    re.IGNORECASE,
)
_GRADE_TOKEN = r"['\"]?(?P<label>(?a:[A-Z][+-]?))(?![\w+-])['\"]?"
_GRADE_REFERENCE = re.compile(
    r"\b(?:điểm\s+(?:chữ\s+)?(?:loại\s+)?|t[ỷỉ]\s+lệ\s+)" + _GRADE_TOKEN, re.IGNORECASE
)
_GRADE_CONTINUATION = re.compile(
    r"\s*(?P<separator>,|/|\bvà\b|\bhoặc\b)\s*(?:điểm\s+(?:chữ\s+)?)?" + _GRADE_TOKEN,
    re.IGNORECASE,
)
_COMBINED_GRADES = re.compile(r"\b(?:gộp|tổng tỷ lệ)\b", re.IGNORECASE)


class GradeSelection(NamedTuple):
    labels: tuple[str, ...]
    combine: bool


def requested_letter_grades(question: str) -> GradeSelection:
    grades = []
    combine = _COMBINED_GRADES.search(question) is not None
    for reference in _GRADE_REFERENCE.finditer(question):
        grades.append(reference["label"].upper())
        position = reference.end()
        while next_grade := _GRADE_CONTINUATION.match(question, position):
            grades.append(next_grade["label"].upper())
            combine = combine or next_grade["separator"].casefold() == "hoặc"
            position = next_grade.end()
    if not grades and FAILING_GRADE.search(question):
        return GradeSelection(("F",), False)
    labels = tuple(dict.fromkeys(grades))
    return GradeSelection(labels, len(labels) > 1 and combine)


def rules_text(domains: list[str] | tuple[str, ...]) -> str:
    return "\n".join(RULES[domain] for domain in domains)
