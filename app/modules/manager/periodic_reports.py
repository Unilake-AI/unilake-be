"""Đọc số liệu và dựng các báo cáo định kỳ của Phòng Đào tạo.

Một API cho cả bốn báo cáo: `GET /manager/academic/reports/{kind}` (xem router).

| kind       | Báo cáo                    | Theo học kỳ | Lọc theo khoa | Nguồn số liệu                       |
|------------|----------------------------|-------------|---------------|-------------------------------------|
| results    | Kết quả học tập học kỳ     | có          | có            | gold.course_performance (đã công bố)|
| teaching   | Tổ chức giảng dạy          | có          | có            | lớp học phần, đăng ký, phân công    |
| scale      | Quy mô đào tạo             | có (*)      | có            | dashboard Đào tạo + chương trình    |
| quality    | Chất lượng dữ liệu         | không       | không         | giám sát bộ dữ liệu + kiểm tra + phiếu |

(*) Học kỳ chỉ ảnh hưởng chỉ số "đăng ký học trong kỳ"; số sinh viên là tình trạng hiện tại.

Phần đọc số liệu nằm ở đây; phần dựng nội dung nằm ở từng module `*_report.py` (hàm thuần, dễ test).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from sqlalchemy import text

from app.modules.manager.analytics_schemas import (
    CourseResultsFilters,
    ManagerDashboardFilters,
    TeachingBaseFilters,
    TeachingSectionsFilters,
)
from app.modules.manager.quality_report import build_quality_report
from app.modules.manager.scale_report import build_scale_report
from app.modules.manager.schemas import ManagerIssueFilters
from app.modules.manager.semester_report import build_semester_report
from app.modules.manager.teaching_report import build_teaching_report
from app.repositories import (
    manager_analytics_repo,
    manager_course_results_repo,
    manager_curriculum_repo,
    manager_data_checks_repo,
    manager_teaching_repo,
)
from app.repositories import manager_report_repo as report_repo
from app.repositories.manager_course_results_repo import period_label

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess
    from app.modules.manager.analytics_schemas import SemesterReportFilters
    from app.modules.manager.report_document import PeriodicReport

ReportKind = Literal["results", "teaching", "scale", "quality"]

# Tên file PDF khi tải về (không dấu để mọi hệ điều hành đều mở được).
FILE_NAMES: dict[str, str] = {
    "results": "bao-cao-ket-qua-hoc-tap",
    "teaching": "bao-cao-to-chuc-giang-day",
    "scale": "bao-cao-quy-mo-dao-tao",
    "quality": "bao-cao-chat-luong-du-lieu",
}

# Học kỳ mới nhất đang có lớp học phần: dùng khi người dùng chưa chọn học kỳ.
_LATEST_CLASS_PERIOD_SQL = """
SELECT se.academic_year, se.semester_code
FROM app.semester se
WHERE EXISTS (SELECT 1 FROM app.class k WHERE k.semester_id = se.semester_id)
ORDER BY se.start_date DESC
LIMIT 1
"""

_FACULTY_NAME_SQL = "SELECT faculty_name FROM app.faculty WHERE faculty_code = :code LIMIT 1"

# Giảng viên đọc tối đa chừng này người để tính số lớp trung bình (giới hạn của API danh sách).
_LECTURER_SAMPLE = 100


def department_name(access: ManagerAccess) -> str:
    """Tên phòng in trên báo cáo: phòng thuộc mảng Đào tạo mà người dùng được giao."""
    academic_ids = {dept_id for area, dept_id in access.scopes if area == "academic"}
    return next(
        (d.department_name for d in access.context.departments if d.department_id in academic_ids),
        "Phòng Đào tạo",
    )


async def _faculty_label(db: AsyncSession, code: str | None) -> str | None:
    if not code:
        return None
    name = (await db.execute(text(_FACULTY_NAME_SQL), {"code": code})).scalar_one_or_none()
    return str(name) if name else code


async def _class_period(
    db: AsyncSession, filters: SemesterReportFilters
) -> tuple[str | None, str | None]:
    """Học kỳ người dùng chọn, hoặc học kỳ mới nhất có lớp học phần."""
    if filters.academic_year or filters.semester_code:
        return filters.academic_year, filters.semester_code
    row = (await db.execute(text(_LATEST_CLASS_PERIOD_SQL))).first()
    return (str(row[0]), str(row[1])) if row else (None, None)


async def build_report(
    db: AsyncSession, access: ManagerAccess, kind: ReportKind, filters: SemesterReportFilters
) -> tuple[PeriodicReport, str]:
    """Trả về (báo cáo, phần mã kỳ dùng trong tên file)."""
    access.require_scope("academic")
    department = department_name(access)
    checks = (await manager_data_checks_repo.run_data_checks(db, access, "academic")).items

    if kind == "results":
        results = await manager_course_results_repo.read_course_results(
            db,
            access,
            CourseResultsFilters(
                academic_year=filters.academic_year, semester_code=filters.semester_code
            ),
        )
        report = build_semester_report(
            results, checks, department=department, faculty_code=filters.faculty_code
        )
        return report, (results.period.semester_code if results.period else "hoc-ky")

    if kind == "quality":
        datasets = await manager_analytics_repo.dataset_quality_supervision(
            db, access, domain="academic"
        )
        issues = await report_repo.issue_stats(db, access, ManagerIssueFilters(domain="academic"))
        report = build_quality_report(
            datasets=datasets.items, checks=checks, issues=issues, department=department
        )
        return report, report.generated_at.strftime("%Y%m%d")

    year, semester = await _class_period(db, filters)
    label = period_label(year, semester) if year and semester else "Tất cả học kỳ"
    faculty = await _faculty_label(db, filters.faculty_code)

    if kind == "teaching":
        base = {
            "academic_year": year,
            "semester_code": semester,
            "faculty_code": filters.faculty_code,
        }
        # limit=10 chỉ để lấy 10 lớp chưa phân công đầu tiên; fill_summary luôn tính trên toàn bộ.
        sections = await manager_teaching_repo.list_teaching_sections(
            db, access, TeachingSectionsFilters(**base, unassigned_only=True, limit=10)
        )
        all_sections = await manager_teaching_repo.list_teaching_sections(
            db, access, TeachingSectionsFilters(**base, limit=1)
        )
        lecturers = await manager_teaching_repo.list_teaching_lecturers(
            db, access, TeachingBaseFilters(**base, limit=_LECTURER_SAMPLE)
        )
        courses = await manager_teaching_repo.list_teaching_courses(
            db, access, TeachingBaseFilters(**base, limit=10)
        )
        report = build_teaching_report(
            fill=all_sections.fill_summary,
            unassigned=sections.items,
            unassigned_total=sections.total,
            lecturers=lecturers.items,
            lecturer_total=lecturers.total,
            courses=courses.items,
            course_total=courses.total,
            checks=checks,
            department=department,
            period_label=label,
            faculty_label=faculty,
        )
        return report, semester or "hoc-ky"

    # kind == "scale"
    dashboard = await manager_analytics_repo.read_domain_dashboard(
        db,
        access,
        ManagerDashboardFilters(
            domain="academic",
            academic_year=year,
            semester_code=semester,
            faculty_code=filters.faculty_code,
        ),
    )
    curriculum = await manager_curriculum_repo.read_curriculum(db, access)
    programs = [p for p in curriculum.programs if not faculty or p.faculty_name == faculty]
    report = build_scale_report(
        dashboard=dashboard,
        programs=programs,
        checks=checks,
        department=department,
        period_label=label,
        faculty_label=faculty,
    )
    return report, semester or "hien-tai"
