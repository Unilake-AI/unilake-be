"""Chương trình đào tạo cho trang của Phòng Đào tạo.

Đọc trực tiếp danh mục nghiệp vụ (`app.program`, `app.curriculum`, `app.curriculum_course`,
`app.course`, `app.student`). Ngành chưa gán phòng ban được coi là thuộc Phòng Đào tạo; ngành đã gán
thì chỉ phòng ban được cấp quyền mới thấy.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import AppException
from app.modules.manager.analytics_schemas import (
    CurriculumProgramItem,
    CurriculumResponse,
    CurriculumSummary,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess

_ACTIVE = "UPPER(%s) IN ('ACTIVE', 'STUDYING', 'ĐANG HỌC')"

# Khung đang áp dụng: phiên bản còn hiệu lực có ngày bắt đầu mới nhất.
_PROGRAMS_SQL = f"""
WITH scoped AS (
    SELECT p.*, m.major_name, f.faculty_name
    FROM app.program p
    JOIN app.major m ON m.major_id = p.major_id
    LEFT JOIN app.faculty f ON f.faculty_id = m.faculty_id
    WHERE m.department_id IS NULL OR m.department_id = ANY(:departments)
),
current_cur AS (
    SELECT DISTINCT ON (c.program_id) c.program_id, c.curriculum_id, c.version
    FROM app.curriculum c
    WHERE c.program_id IN (SELECT program_id FROM scoped)
      AND (c.effective_to IS NULL OR c.effective_to >= CURRENT_DATE)
    ORDER BY c.program_id, {_ACTIVE % "c.status"} DESC, c.effective_from DESC NULLS LAST,
             c.curriculum_id DESC
)
SELECT s.program_code, s.program_name, s.major_name, s.faculty_name, s.degree_level,
       s.duration_years, s.status,
       (SELECT COUNT(*) FROM app.curriculum c WHERE c.program_id = s.program_id) AS curriculum_count,
       cc.version AS current_curriculum,
       COALESCE(k.course_count, 0) AS course_count,
       COALESCE(k.required_course_count, 0) AS required_course_count,
       COALESCE(k.total_credits, 0) AS total_credits,
       (SELECT COUNT(*) FROM app.student st WHERE st.program_id = s.program_id) AS student_count,
       (SELECT COUNT(*) FROM app.student st
         WHERE st.program_id = s.program_id AND {_ACTIVE % "st.student_status"})
         AS active_student_count
FROM scoped s
LEFT JOIN current_cur cc ON cc.program_id = s.program_id
LEFT JOIN LATERAL (
    SELECT COUNT(*) AS course_count,
           COUNT(*) FILTER (WHERE x.is_required) AS required_course_count,
           COALESCE(SUM(co.credit_hours), 0) AS total_credits
    FROM app.curriculum_course x
    JOIN app.course co ON co.course_id = x.course_id
    WHERE x.curriculum_id = cc.curriculum_id
) k ON TRUE
"""

_CURRICULA_SQL = """
SELECT COUNT(*) AS curriculum_count,
       COUNT(*) FILTER (
           WHERE NOT EXISTS (SELECT 1 FROM app.curriculum_course x
                             WHERE x.curriculum_id = c.curriculum_id)
       ) AS curricula_without_courses
FROM app.curriculum c
JOIN app.program p ON p.program_id = c.program_id
JOIN app.major m ON m.major_id = p.major_id
WHERE m.department_id IS NULL OR m.department_id = ANY(:departments)
"""

_COURSES_SQL = """
SELECT COUNT(*) AS course_count,
       COUNT(*) FILTER (
           WHERE NOT EXISTS (SELECT 1 FROM app.curriculum_course x WHERE x.course_id = co.course_id)
       ) AS courses_without_curriculum
FROM app.course co
"""


def _int(value: Any) -> int:
    return int(value or 0)


def build_response(
    program_rows: Sequence[Mapping[str, Any]],
    curricula_row: Mapping[str, Any],
    courses_row: Mapping[str, Any],
) -> CurriculumResponse:
    programs = [
        CurriculumProgramItem(
            program_code=str(r["program_code"]),
            program_name=str(r["program_name"]),
            major_name=r.get("major_name"),
            faculty_name=r.get("faculty_name"),
            degree_level=r.get("degree_level"),
            duration_years=float(r["duration_years"])
            if r.get("duration_years") is not None
            else None,
            status=str(r.get("status") or ""),
            curriculum_count=_int(r.get("curriculum_count")),
            current_curriculum=r.get("current_curriculum"),
            course_count=_int(r.get("course_count")),
            required_course_count=_int(r.get("required_course_count")),
            total_credits=_int(r.get("total_credits")),
            student_count=_int(r.get("student_count")),
            active_student_count=_int(r.get("active_student_count")),
        )
        for r in program_rows
    ]
    programs.sort(key=lambda p: (-p.student_count, p.program_name))
    summary = CurriculumSummary(
        program_count=len(programs),
        active_program_count=sum(1 for p in programs if p.status.upper() == "ACTIVE"),
        programs_with_students=sum(1 for p in programs if p.student_count),
        curriculum_count=_int(curricula_row.get("curriculum_count")),
        curricula_without_courses=_int(curricula_row.get("curricula_without_courses")),
        course_count=_int(courses_row.get("course_count")),
        courses_without_curriculum=_int(courses_row.get("courses_without_curriculum")),
        student_count=sum(p.student_count for p in programs),
    )
    return CurriculumResponse(summary=summary, programs=programs)


async def read_curriculum(db: AsyncSession, access: ManagerAccess) -> CurriculumResponse:
    access.require_scope("academic")
    departments = sorted(dept_id for area, dept_id in access.scopes if area == "academic")
    params = {"departments": departments}
    try:
        program_rows = [dict(r) for r in (await db.execute(text(_PROGRAMS_SQL), params)).mappings()]
        curricula_row = dict((await db.execute(text(_CURRICULA_SQL), params)).mappings().one())
        courses_row = dict((await db.execute(text(_COURSES_SQL))).mappings().one())
    except SQLAlchemyError as exc:
        raise AppException(
            "Chưa đọc được chương trình đào tạo. Vui lòng thử lại sau.",
            code="CURRICULUM_UNAVAILABLE",
            status_code=503,
        ) from exc
    return build_response(program_rows, curricula_row, courses_row)
