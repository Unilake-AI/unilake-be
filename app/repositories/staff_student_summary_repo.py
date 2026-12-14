"""Đọc dữ liệu cho phần tóm tắt trang Sinh viên (xem app/modules/staff/student_summary.py)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select, true

from app.modules.datasources.models import Dataset
from app.modules.staff.student_summary import StudentSummary, build_summary
from app.repositories.staff_business_repo import query_for, scope

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

STUDENTS_DATASET_CODE = "PDT_SINH_VIEN"
GROUP_COLUMNS = (
    "faculty_code",
    "faculty_name",
    "major_code",
    "major_name",
    "year_label",
    "cohort_code",
    "cohort_name",
    "student_status",
)


async def read_student_summary(db: AsyncSession, user: dict) -> StudentSummary:
    departments = await scope(db, user, "academic")
    # Cùng truy vấn với danh sách sinh viên của nhân viên, để số đếm khớp với bảng.
    query, _, _, _ = query_for("academic", "students", departments, None, staff_output=True)
    students = query.subquery()
    columns = [students.c[name] for name in GROUP_COLUMNS]
    rows = (
        (await db.execute(select(*columns, func.count().label("n")).group_by(*columns)))
        .mappings()
        .all()
    )
    owned = Dataset.owner_department_id.in_(departments) if departments is not None else true()
    dataset_id = await db.scalar(
        select(Dataset.dataset_id)
        .where(Dataset.dataset_code == STUDENTS_DATASET_CODE, Dataset.status == "ACTIVE", owned)
        .limit(1)
    )
    return build_summary(rows, dataset_id)
