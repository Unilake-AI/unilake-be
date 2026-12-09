"""Catalog and allow-list for SQL generated against PostgreSQL reporting views."""

from __future__ import annotations

from typing import NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from app.core.exceptions import AppException
from app.modules.manager.business_semantics import GRADED_MINIMUM, RATIO, requested_letter_grades

MAX_RESULT_ROWS = 200

CATALOG = {
    "academic": {
        "students": "student_id, student_status, gender, admission_year, program_code, program_name, "
        "major_code, major_name, faculty_name, cohort_code. One row per student, admission_year is intake.",
        "programs": "program_code, program_name, degree_level, duration_years, status, major_code, major_name, faculty_name.",
        "cohort_classes": "cohort_code, cohort_name, status, admission_year, program_code, program_name, major_code, major_name.",
        "courses": "course_code, course_name, credit_hours, status.",
        "course_sections": "class_code, class_status, max_capacity, room, course_code, course_name, "
        "semester_code, academic_year, semester_start, semester_end. One row per class section.",
        "enrollments": "enrollment_id, student_id, enrollment_status, enrollment_date, class_code, "
        "semester_code, academic_year, course_code, course_name. One row per student-course section registration.",
        "grades": "enrollment_id, student_id, class_code, semester_code, academic_year, course_code, course_name, "
        "midterm_score, final_score, total_score, letter_grade. One row per enrollment grade. F is a failing grade.",
        "course_grade_statistics": "semester_code, academic_year, course_code, course_name, graded_count, failed_count, "
        "fail_rate_percent. Exact grade metrics, one row per course and semester.",
        "course_grade_distribution": "semester_code, academic_year, course_code, course_name, graded_count, grade_counts. "
        "One row per course and semester. grade_counts is a JSON object mapping each recorded letter grade to its count.",
    },
    "admissions": {
        "applications": "admission_id, applicant_id, preference_rank, application_date, admission_score, "
        "admission_status, enrollment_status, enrollment_date, admission_year, method_code, method_name, "
        "program_code, program_name, major_code, major_name. One row per application. CONFIRMED in enrollment_status means confirmed enrollment.",
        "applicants": "applicant_id, gender, province. One row per applicant.",
    },
    "hr": {
        "employees": "employee_id, employee_status, gender, hire_date. One row per employee.",
        "assignments": "assignment_id, employee_id, department_code, department_name, position_name, "
        "start_date, end_date, is_primary, assignment_status. One row per work assignment.",
        "lecturers": "employee_id, academic_degree, academic_title, research_field. One row per lecturer.",
    },
}

ALLOWED = frozenset(
    {
        exp.Select,
        exp.Column,
        exp.Identifier,
        exp.Table,
        exp.From,
        exp.Join,
        exp.Where,
        exp.And,
        exp.Or,
        exp.Not,
        exp.EQ,
        exp.NEQ,
        exp.GT,
        exp.GTE,
        exp.LT,
        exp.LTE,
        exp.Like,
        exp.ILike,
        exp.In,
        exp.Between,
        exp.Is,
        exp.Null,
        exp.Literal,
        exp.Boolean,
        exp.Star,
        exp.Alias,
        exp.Order,
        exp.Ordered,
        exp.Group,
        exp.Having,
        exp.Limit,
        exp.Paren,
        exp.Count,
        exp.Sum,
        exp.Avg,
        exp.Min,
        exp.Max,
        exp.Round,
        exp.Div,
        exp.Mul,
        exp.Add,
        exp.Sub,
        exp.Mod,
        exp.Neg,
        exp.Distinct,
        exp.TableAlias,
        exp.Case,
        exp.If,
        exp.Filter,
        exp.Coalesce,
        exp.Nullif,
        exp.Lower,
        exp.Upper,
        exp.Trim,
        exp.Cast,
        exp.DataType,
        exp.DataTypeParam,
        exp.With,
        exp.CTE,
        exp.Subquery,
        exp.Exists,
        exp.Union,
        exp.CurrentDate,
    }
)
CAST_TYPES = frozenset(
    {
        exp.DataType.Type.BIGINT,
        exp.DataType.Type.INT,
        exp.DataType.Type.SMALLINT,
        exp.DataType.Type.DECIMAL,
        exp.DataType.Type.DOUBLE,
        exp.DataType.Type.FLOAT,
        exp.DataType.Type.TEXT,
        exp.DataType.Type.VARCHAR,
        exp.DataType.Type.DATE,
    }
)


class BusinessQuery(NamedTuple):
    sql: str
    domains: tuple[str, ...]
    views: tuple[str, ...]


def catalog_text(domains: list[str], *, view_columns: dict[str, list[str]] | None = None) -> str:
    verified = view_columns or {}
    entries = []
    for domain in domains:
        for relation, description in CATALOG[domain].items():
            view_name = f"nlq_{domain}.{relation}"
            columns = verified.get(view_name)
            entries.append(f"{view_name}({', '.join(columns) if columns else description})")
    return "\n".join(entries)


def out_of_scope() -> AppException:
    return AppException(
        "Câu hỏi yêu cầu dữ liệu ngoài phạm vi phòng ban hoặc ngoài danh mục bảng được đọc",
        code="NLQ_SCOPE_REQUIRED",
        status_code=403,
    )


def invalid_sql() -> AppException:
    return AppException(
        "Truy vấn AI chưa hợp lệ trên các bảng nghiệp vụ đã công bố",
        code="INVALID_SQL",
        status_code=422,
    )


def validate_sql(sql: str, domains: list[str], *, question: str = "") -> BusinessQuery:
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except sqlglot.errors.ParseError:
        raise invalid_sql() from None
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.Union)):
        raise invalid_sql()
    tree = statements[0]
    if any(type(node) not in ALLOWED for node in tree.walk()):
        raise invalid_sql()
    if any(node.this not in CAST_TYPES for node in tree.find_all(exp.DataType)):
        raise invalid_sql()
    if any(node.args.get("recursive") for node in tree.find_all(exp.With)):
        raise invalid_sql()

    used = set()
    views = set()
    visited = set()
    for scope in traverse_scope(tree):
        for table in scope.tables:
            visited.add(id(table))
            if not isinstance(table.this, exp.Identifier) or table.catalog:
                raise invalid_sql()
            if not table.db and table.name in scope.cte_sources:
                continue
            domain = table.db.removeprefix("nlq_")
            if not table.db.startswith("nlq_") or domain not in domains:
                raise out_of_scope()
            if table.name not in CATALOG[domain]:
                raise invalid_sql()
            used.add(domain)
            views.add(f"{table.db}.{table.name}")
    if not used or any(id(table) not in visited for table in tree.find_all(exp.Table)):
        raise invalid_sql()

    if RATIO.search(question):
        _check_rate(tree, question)

    limit = tree.args.get("limit")
    if limit is not None:
        value = limit.expression
        if type(limit) is not exp.Limit or not isinstance(value, exp.Literal) or not value.is_int:
            raise invalid_sql()
        if value.to_py() < 1:
            raise invalid_sql()
        limit_count = min(value.to_py(), MAX_RESULT_ROWS + 1)
    else:
        limit_count = MAX_RESULT_ROWS + 1
    return BusinessQuery(
        tree.limit(limit_count).sql(dialect="postgres", comments=False),
        tuple(sorted(used)),
        tuple(sorted(views)),
    )


def _check_rate(tree: exp.Select | exp.Union, question: str) -> None:
    grades = [
        table
        for table in tree.find_all(exp.Table)
        if table.db == "nlq_academic" and table.name == "grades"
    ]
    has_grade_stats = any(
        table.db == "nlq_academic" and table.name == "course_grade_statistics"
        for table in tree.find_all(exp.Table)
    )
    minimum = GRADED_MINIMUM.search(question)
    requested_grades = set(requested_letter_grades(question).labels)
    if requested_grades and len(grades) == 1 and isinstance(tree, exp.Select):
        where = tree.args.get("where")
        if where is not None and _selected_grades_only(where, requested_grades):
            raise _invalid_rate("grade_population")
        if any(
            isinstance(item, exp.Alias)
            and isinstance(item.this, exp.Count)
            and item.alias.lower()
            in {"failed_count", "f_count", "so_luot_f", "so_luot_rot", "selected_grade_count"}
            for item in tree.selects
        ):
            raise _invalid_rate("grade_numerator")
        if minimum and tree.find(exp.With) is None and grades[0].find_ancestor(exp.Select) is tree:
            having = tree.args.get("having")
            if having is None or not _has_graded_minimum(having, int(minimum[1]), where):
                raise _invalid_rate("grade_sample_size")
    if has_grade_stats and minimum and isinstance(tree, exp.Select) and tree.find(exp.With) is None:
        where = tree.args.get("where")
        if where is None or not any(
            _is_conjunct(comparison, where)
            and isinstance(comparison.left, exp.Column)
            and comparison.left.name == "graded_count"
            and _matches_minimum(comparison, int(minimum[1]))
            for comparison in where.find_all(exp.GTE, exp.GT)
        ):
            raise _invalid_rate("grade_sample_size")

    for select in tree.find_all(exp.Select):
        for expression in select.selects:
            metric = expression.this if isinstance(expression, exp.Alias) else expression
            if isinstance(metric, exp.Round):
                metric = metric.this
            if (
                has_grade_stats
                and isinstance(metric, exp.Column)
                and metric.name == "fail_rate_percent"
            ):
                return
            if expression.find(exp.Div) is not None or any(
                avg.find(exp.Case, exp.Cast) is not None for avg in expression.find_all(exp.Avg)
            ):
                return
    raise _invalid_rate("missing_ratio")


def _selected_grades_only(where: exp.Where, requested: set[str]) -> bool:
    for equals in where.find_all(exp.EQ):
        if not _is_conjunct(equals, where):
            continue
        column, value = equals.left, equals.right
        if isinstance(value, exp.Column):
            column, value = value, column
        if _is_grade_column(column) and _matches_grade(value, requested):
            return True
    return any(
        _is_conjunct(predicate, where)
        and _is_grade_column(predicate.this)
        and bool(predicate.expressions)
        and all(_matches_grade(item, requested) for item in predicate.expressions)
        for predicate in where.find_all(exp.In)
    )


def _matches_grade(node: exp.Expression, requested: set[str]) -> bool:
    return isinstance(node, exp.Literal) and node.is_string and node.name.upper() in requested


def _has_graded_minimum(having: exp.Having, minimum: int, where: exp.Where | None) -> bool:
    graded_only = where is not None and any(
        _grade_is_not_null(condition)
        for condition in where.find_all(exp.Not)
        if _is_conjunct(condition, where)
    )
    for comparison in having.find_all(exp.GTE, exp.GT):
        count = comparison.left
        if not _is_conjunct(comparison, having):
            continue
        if (
            isinstance(count, exp.Filter)
            and isinstance(count.expression, exp.Where)
            and _grade_is_not_null(count.expression.this)
        ):
            count, count_graded_only = count.this, True
        else:
            count_graded_only = graded_only
        if not isinstance(count, exp.Count) or not (
            _is_grade_column(count.this) or (count_graded_only and isinstance(count.this, exp.Star))
        ):
            continue
        if _matches_minimum(comparison, minimum):
            return True
    return False


def _matches_minimum(comparison: exp.Expression, minimum: int) -> bool:
    cutoff = comparison.expression
    return (
        isinstance(cutoff, exp.Literal)
        and cutoff.is_int
        and cutoff.to_py() + int(isinstance(comparison, exp.GT)) == minimum
    )


def _is_grade_column(node: exp.Expression) -> bool:
    return isinstance(node, exp.Column) and node.name == "letter_grade"


def _grade_is_not_null(condition: exp.Expression) -> bool:
    return (
        isinstance(condition, exp.Not)
        and isinstance(condition.this, exp.Is)
        and _is_grade_column(condition.this.this)
        and isinstance(condition.this.expression, exp.Null)
    )


def _is_conjunct(predicate: exp.Expression, clause: exp.Expression) -> bool:
    parent = predicate.parent
    while isinstance(parent, (exp.And, exp.Paren)):
        parent = parent.parent
    return parent is clause


def _invalid_rate(issue: str) -> AppException:
    return AppException(
        "Truy vấn AI chưa tính đúng tỷ lệ theo yêu cầu",
        code="INVALID_SQL",
        status_code=422,
        details={"semantic_issue": issue},
    )
