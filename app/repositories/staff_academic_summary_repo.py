"""Đọc dữ liệu cho trang Kết quả học tập và Chương trình đào tạo (xem
app/modules/staff/academic_summaries.py). Dùng cùng truy vấn với danh sách nghiệp vụ của nhân viên
(/staff/business/academic/...) để số đếm khớp với bảng."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select, true

from app.modules.datasources.models import Dataset
from app.modules.staff.academic_summaries import (
    CurriculumSummary,
    GradeSummary,
    build_curriculum_summary,
    build_grade_summary,
)
from app.repositories.staff_business_repo import query_for, scope

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

GRADES_DATASET_CODE = "PDT_KET_QUA_HOC_TAP"
CURRICULUM_DATASET_CODE = "PDT_KHUNG_CHUONG_TRINH"


def _sub(entity: str, departments):
    query, _, _, _ = query_for("academic", entity, departments, None, staff_output=True)
    return query.subquery()


async def _grouped(db: AsyncSession, sub, names: tuple[str, ...], where=None):
    columns = [sub.c[name] for name in names]
    query = select(*columns, func.count().label("n")).group_by(*columns)
    if where is not None:
        query = query.where(where)
    return (await db.execute(query)).mappings().all()


async def _dataset_id(db: AsyncSession, code: str, departments) -> int | None:
    owned = Dataset.owner_department_id.in_(departments) if departments is not None else true()
    return await db.scalar(
        select(Dataset.dataset_id)
        .where(Dataset.dataset_code == code, Dataset.status == "ACTIVE", owned)
        .limit(1)
    )


async def read_grade_summary(
    db: AsyncSession, user: dict, semester_code: str | None
) -> GradeSummary:
    departments = await scope(db, user, "academic")
    enrollments = _sub("enrollments", departments)
    grades = _sub("grades", departments)
    semesters = [
        code
        for code in (
            await db.scalars(
                select(enrollments.c.semester_code)
                .distinct()
                .order_by(enrollments.c.semester_code.desc())
            )
        ).all()
        if code
    ]
    semester = semester_code if semester_code in semesters else None
    enrollment_rows = await _grouped(
        db,
        enrollments,
        ("class_id", "class_code", "course_code", "course_name", "semester_code"),
        enrollments.c.semester_code == semester if semester else None,
    )
    grade_rows = await _grouped(
        db,
        grades,
        ("class_code", "midterm_score", "final_score", "total_score", "letter_grade"),
        grades.c.semester_code == semester if semester else None,
    )
    return build_grade_summary(
        enrollment_rows,
        grade_rows,
        semester_code=semester,
        semesters=semesters,
        grades_dataset_id=await _dataset_id(db, GRADES_DATASET_CODE, departments),
    )


async def read_curriculum_summary(db: AsyncSession, user: dict) -> CurriculumSummary:
    departments = await scope(db, user, "academic")

    async def rows(entity: str, names: tuple[str, ...]):
        sub = _sub(entity, departments)
        return (await db.execute(select(*(sub.c[n] for n in names)))).mappings().all()

    students = _sub("students", departments)
    enrollments = _sub("enrollments", departments)
    return build_curriculum_summary(
        await rows("programs", ("program_code", "program_name", "faculty_code", "faculty_name")),
        await rows("curricula", ("curriculum_id", "program_code")),
        await rows("curriculum-courses", ("curriculum_id", "course_code", "semester_no")),
        await rows("courses", ("course_code", "course_name", "credit_hours")),
        await _grouped(db, students, ("program_code",)),
        await _grouped(db, enrollments, ("program_code", "course_code")),
        curriculum_dataset_id=await _dataset_id(db, CURRICULUM_DATASET_CODE, departments),
    )
