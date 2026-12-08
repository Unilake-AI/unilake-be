"""Catalog and allow-list for SQL generated against PostgreSQL reporting views."""

from __future__ import annotations

from typing import NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from app.core.exceptions import AppException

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


def catalog_text(domains: list[str]) -> str:
    return "\n".join(
        f"nlq_{domain}.{relation}({description})"
        for domain in domains
        for relation, description in CATALOG[domain].items()
    )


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


def validate_sql(sql: str, domains: list[str]) -> BusinessQuery:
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
    if not used or any(id(table) not in visited for table in tree.find_all(exp.Table)):
        raise invalid_sql()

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
        tree.limit(limit_count).sql(dialect="postgres", comments=False), tuple(sorted(used))
    )
