"""Department Manager Analytics, Data Quality Supervision, and Ingestion Monitoring.

Reuses Staff business projections (`staff_business_repo`), admissions aggregation
(`staff_admissions_analytics`), and file pipeline receipts (`staff_file_repo`)
while enforcing Manager-only department/domain scopes (`ManagerAccess`).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from time import monotonic
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy import String, and_, case, func, literal, or_, select, text, union_all

from app.core.data_freshness import days_since, stale_after_days
from app.core.exceptions import AppException
from app.modules.datasources.models import Dataset, SourceSystem
from app.modules.ingestion.business_imports import CONTRACTS as IMPORT_CONTRACTS
from app.modules.ingestion.models import IngestionJob
from app.modules.manager import admissions_insights, admissions_reports, ingestion_summary
from app.modules.manager.analytics_schemas import (
    AdmissionInsights,
    AdmissionSeasonPoint,
    AdmissionSeasonSeries,
    AdmissionYearSummary,
    BreakdownItem,
    DatasetQualitySummaryItem,
    DatasetQualitySupervisionResponse,
    FacultyPerformanceItem,
    FilterGroup,
    FilterOption,
    IngestionQualitySummary,
    IngestionSummaryResponse,
    IngestionSyncSummary,
    LecturerAssignmentSummary,
    MajorPassRateItem,
    ManagerChart,
    ManagerDashboardFilters,
    ManagerDashboardResponse,
    ManagerIngestionFilters,
    ManagerIngestionItem,
    ManagerIngestionPage,
    ManagerMetricValue,
    MissingFieldGroupItem,
    StudentEnrollmentTrendItem,
    StudentEnrollmentTrendSection,
    StudentProfileCompletenessAlert,
)
from app.modules.manager.metric_registry import METRICS_BY_KEY, AvailabilityStatus, DomainName
from app.modules.manager.schemas import ReportFilters
from app.modules.users import models as m
from app.repositories import manager_report_repo as report_repo
from app.repositories import manager_teaching_repo
from app.repositories import staff_admissions_analytics as admissions_analytics
from app.repositories import staff_business_repo as business
from app.repositories import staff_dashboard_repo as staff_dashboard
from app.repositories import staff_file_repo as staff_files
from app.repositories.manager_course_results_repo import period_label as course_period_label

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess
    from app.modules.manager.analytics_schemas import AdmissionInsightsFilters, AdmissionListFilters
    from app.modules.manager.report_document import PeriodicReport


def _resolve_domain(access: ManagerAccess, requested: DomainName | None) -> DomainName:
    domain = requested or access.context.default_domain
    if domain not in ("academic", "admissions", "hr"):
        raise AppException(
            "Cần chọn lĩnh vực thuộc phạm vi quản lý",
            code="MANAGER_SCOPE_REQUIRED",
            status_code=403,
        )
    access.require_scope(domain)
    return domain  # type: ignore[return-value]


def _departments_for(access: ManagerAccess, domain: DomainName) -> tuple[int, ...]:
    return tuple(dept_id for area, dept_id in access.scopes if area == domain)


def _pct(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return float(round(Decimal(numerator * 100) / Decimal(denominator), 2))


def _build_metric(
    key: str,
    value: int | float | None,
    *,
    availability: AvailabilityStatus,
    freshness: datetime | None = None,
    note: str | None = None,
) -> ManagerMetricValue:
    defn = METRICS_BY_KEY[key]
    return ManagerMetricValue(
        metric_key=defn.metric_key,
        business_label=defn.business_label,
        business_definition=defn.business_definition,
        counting_unit=defn.counting_unit,
        unit_label=defn.unit_label,
        data_source=defn.data_source,
        aggregation_formula=defn.aggregation_formula,
        supported_filters=list(defn.supported_filters),
        required_permissions=list(defn.required_permissions),
        value=value if availability == "AVAILABLE" else None,
        availability_status=availability,
        data_freshness=freshness,
        note=note or defn.note,
    )


def _max_dt(*values: datetime | None) -> datetime | None:
    present = [v for v in values if v is not None]
    return max(present) if present else None


async def _load_filter_options(
    db: AsyncSession,
    domain: DomainName,
    departments: tuple[int, ...],
    namespace: str | None,
    dataset_id: int | None,
) -> list[FilterGroup]:
    if domain == "admissions" and namespace is None:
        return []
    # Các bộ lọc cùng một nguồn (ví dụ 4 bộ lọc tuyển sinh đều từ hồ sơ xét tuyển) dùng chung
    # một lần lọc theo quyền. Trước đây mỗi bộ lọc quét lại toàn bộ bảng kèm kiểm tra quyền
    # từng dòng, nên riêng phần bộ lọc đã mất vài trăm ms.
    by_entity: dict[str, list[tuple[str, str]]] = {}
    for key, (_, entity, name) in staff_dashboard.FILTER_OPTIONS[domain].items():
        by_entity.setdefault(entity, []).append((key, name))
    option_queries = []
    for entity, keys in by_entity.items():
        query, _, _, _ = business.query_for(
            domain,
            entity,
            departments,
            namespace,
            dataset_id=dataset_id,
            staff_output=True,
        )
        names = list(dict.fromkeys(column for pair in keys for column in pair))
        base = (
            query.with_only_columns(
                *(query.selected_columns[column].label(column) for column in names),
                maintain_column_froms=True,
            )
            .distinct()
            .cte(f"filter_source_{entity}")
        )
        for key, name in keys:
            value, caption = base.c[key], base.c[name]
            option_queries.append(
                select(literal(key).label("key"), value.label("value"), caption.label("label"))
                .where(value.is_not(None), value != "")
                .distinct()
            )
    if not option_queries:
        return []
    rows = (await db.execute(union_all(*option_queries))).mappings().all()
    groups: list[FilterGroup] = []
    for key, (label, _, _) in staff_dashboard.FILTER_OPTIONS[domain].items():
        values = [
            FilterOption(value=row["value"], label=row["label"])
            for row in rows
            if row["key"] == key
        ]
        if values:
            groups.append(
                FilterGroup(
                    key=key,
                    label=label,
                    options=sorted(values, key=lambda o: o.label or o.value),
                )
            )
    return groups


def _passing_grade_predicate():
    """Enrollment has a recorded score and is passing (not F/FAIL, or total_score >= 4.0)."""
    return and_(
        m.EnrollmentGrade.total_score.is_not(None),
        or_(
            and_(
                m.EnrollmentGrade.letter_grade.is_not(None),
                func.upper(m.EnrollmentGrade.letter_grade).notin_(("F", "FAIL")),
            ),
            and_(
                m.EnrollmentGrade.letter_grade.is_(None),
                m.EnrollmentGrade.total_score >= 4.0,
            ),
        ),
    )


def _failing_grade_predicate():
    """Enrollment has a recorded score and failed. Never counts NULL scores as failed."""
    return and_(
        m.EnrollmentGrade.total_score.is_not(None),
        or_(
            and_(
                m.EnrollmentGrade.letter_grade.is_not(None),
                func.upper(m.EnrollmentGrade.letter_grade).in_(("F", "FAIL")),
            ),
            and_(
                m.EnrollmentGrade.letter_grade.is_(None),
                m.EnrollmentGrade.total_score < 4.0,
            ),
        ),
    )


def _is_blank_text(col):
    return or_(col.is_(None), func.trim(col) == "")


async def _annotate_academic_options(
    db: AsyncSession,
    departments: tuple[int, ...],
    dataset_id: int | None,
    groups: list[FilterGroup],
) -> list[FilterGroup]:
    """Gắn số lượng vào từng lựa chọn lọc của mảng Đào tạo.

    Mục đích: giao diện chỉ đưa ra lựa chọn mà chọn vào có dữ liệu.
    - Khoa, Ngành, Khóa tuyển sinh: số sinh viên (không phụ thuộc bộ lọc đang chọn).
    - Khoa: thêm số lớp học phần thuộc khoa. Lớp chỉ biết thuộc khoa nào khi học phần đã nằm trong
      khung chương trình; chưa gắn thì 0 và trang Tổ chức giảng dạy sẽ ẩn bộ lọc Khoa.
    - Ngành: thêm mã khoa cha; tên ngành trùng nhau thì ghi kèm mã để phân biệt.
    - Học kỳ: số lớp học phần, nhãn dạng "HK1 · 2026-2027".
    """
    if not groups:  # không có lựa chọn nào thì không cần đếm
        return groups
    student_q, _, _, _ = business.query_for(
        "academic", "students", departments, None, dataset_id=dataset_id, staff_output=True
    )
    col = student_q.selected_columns
    per_student = (
        student_q.with_only_columns(
            col["faculty_code"],
            col["major_code"],
            col["year_label"],
            col["student_id"],
            maintain_column_froms=True,
        )
        .distinct()
        .subquery()
    )
    student_rows = (
        await db.execute(
            select(
                per_student.c.faculty_code,
                per_student.c.major_code,
                per_student.c.year_label,
                func.count(func.distinct(per_student.c.student_id)),
            ).group_by(
                per_student.c.faculty_code, per_student.c.major_code, per_student.c.year_label
            )
        )
    ).all()
    by_faculty: dict[str, int] = {}
    by_major: dict[str, int] = {}
    by_year: dict[str, int] = {}
    major_faculty: dict[str, str] = {}
    for faculty, major, year, n in student_rows:
        if faculty:
            by_faculty[faculty] = by_faculty.get(faculty, 0) + n
        if major:
            by_major[major] = by_major.get(major, 0) + n
            if faculty:
                major_faculty[major] = faculty
        if year:
            by_year[year] = by_year.get(year, 0) + n

    class_q, _, _, _ = business.query_for(
        "academic", "classes", departments, None, dataset_id=dataset_id, staff_output=True
    )
    ccol = class_q.selected_columns
    cf = manager_teaching_repo.course_faculty_subquery()
    per_class = (
        class_q.outerjoin(cf, cf.c.course_id == ccol["course_id"])
        .with_only_columns(
            ccol["class_id"],
            ccol["semester_code"],
            ccol["academic_year"],
            cf.c.faculty_code,
            maintain_column_froms=True,
        )
        .distinct()
        .subquery()
    )
    class_rows = (
        await db.execute(
            select(
                per_class.c.semester_code,
                per_class.c.academic_year,
                per_class.c.faculty_code,
                func.count(func.distinct(per_class.c.class_id)),
            ).group_by(
                per_class.c.semester_code, per_class.c.academic_year, per_class.c.faculty_code
            )
        )
    ).all()
    classes_by_semester: dict[str, int] = {}
    semester_year: dict[str, str] = {}
    classes_by_faculty: dict[str, int] = {}
    for semester, year, faculty, n in class_rows:
        if semester:
            classes_by_semester[semester] = classes_by_semester.get(semester, 0) + n
            semester_year[semester] = year
        if faculty:
            classes_by_faculty[faculty] = classes_by_faculty.get(faculty, 0) + n

    for group in groups:
        options = group.options
        if group.key == "faculty_code":
            for o in options:
                o.count = by_faculty.get(o.value, 0)
                o.class_count = classes_by_faculty.get(o.value, 0)
        elif group.key == "major_code":
            seen: dict[str, int] = {}
            for o in options:
                seen[o.label or o.value] = seen.get(o.label or o.value, 0) + 1
            for o in options:
                o.count = by_major.get(o.value, 0)
                o.parent = major_faculty.get(o.value)
                if seen[o.label or o.value] > 1:
                    o.label = f"{o.label} ({o.value})"
        elif group.key == "year_label":
            for o in options:
                o.count = by_year.get(o.value, 0)
        elif group.key == "semester_code":
            for o in options:
                o.count = classes_by_semester.get(o.value, 0)
                year = semester_year.get(o.value)
                if year:
                    o.label = course_period_label(year, o.value)
    return groups


async def _academic_total_programs(
    db: AsyncSession,
    departments: tuple[int, ...],
    filters: ManagerDashboardFilters,
) -> tuple[int, datetime | None]:
    """Count distinct programs (never curriculum versions or majors).

    Only applies catalog-compatible filters (faculty_code, major_code, dataset_id),
    never academic_year / semester_code / year_label.
    """
    prog_q, prog_tbl, _, _ = business.query_for(
        "academic", "programs", departments, None, dataset_id=filters.dataset_id, staff_output=True
    )
    prog_q = business.apply_business_filters(
        prog_q, "academic", "programs", departments, filters, subset=False
    )
    prog_sync = business.last_sync(prog_tbl, departments, "academic")
    p_cols = [m.Program.program_id.label("program_id")]
    if prog_sync is not None:
        p_cols.append(prog_sync.label("last_sync"))
    p_sub = prog_q.with_only_columns(*p_cols, maintain_column_froms=True).distinct().subquery()
    p_aggs = [func.count(func.distinct(p_sub.c.program_id)).label("total_programs")]
    if prog_sync is not None:
        p_aggs.append(func.max(p_sub.c.last_sync).label("last_sync"))
    row = (await db.execute(select(*p_aggs).select_from(p_sub))).mappings().one()
    return int(row.get("total_programs") or 0), row.get("last_sync")


async def _academic_student_enrollment_trend(
    db: AsyncSession,
    departments: tuple[int, ...],
    filters: ManagerDashboardFilters,
    *,
    limit: int = 6,
) -> StudentEnrollmentTrendSection:
    """Count unique enrolled students per semester (up to 6 most recent semesters)."""
    enr_q, _, _, _ = business.query_for(
        "academic",
        "enrollments",
        departments,
        None,
        dataset_id=filters.dataset_id,
        staff_output=True,
    )
    enr_q = business.apply_business_filters(
        enr_q, "academic", "enrollments", departments, filters, subset=False
    ).where(manager_teaching_repo.valid_enrollment_predicate())

    rows = list(
        (
            await db.execute(
                enr_q.with_only_columns(
                    m.Semester.semester_code.label("semester_code"),
                    m.Semester.academic_year.label("academic_year"),
                    m.Semester.start_date.label("start_date"),
                    func.count(func.distinct(m.Enrollment.student_id)).label("student_count"),
                    maintain_column_froms=True,
                )
                .where(m.Semester.semester_code.is_not(None), m.Semester.semester_code != "")
                .group_by(m.Semester.semester_code, m.Semester.academic_year, m.Semester.start_date)
                .order_by(m.Semester.start_date.desc(), m.Semester.semester_code.desc())
                .limit(limit)
            )
        ).mappings()
    )
    rows.reverse()
    items = [
        StudentEnrollmentTrendItem(
            semester_code=str(r["semester_code"]),
            semester_name=f"{r['semester_code']} ({r['academic_year']})"
            if r.get("academic_year")
            else str(r["semester_code"]),
            academic_year=str(r.get("academic_year") or ""),
            student_count=int(r.get("student_count") or 0),
            period_order=idx,
            start_date=r.get("start_date"),
        )
        for idx, r in enumerate(rows, start=1)
    ]
    note = None
    if len(items) == 0:
        note = "Chưa có dữ liệu đăng ký học phần theo học kỳ trong phạm vi lọc."
    elif len(items) == 1:
        note = "Hiện chỉ có dữ liệu của 1 học kỳ; không suy diễn hoặc tạo dữ liệu lịch sử giả."
    return StudentEnrollmentTrendSection(
        availability_status="AVAILABLE" if items else "NO_DATA",
        items=items,
        note=note,
    )


def _deduplicated_enrollment_grade_subquery(enr_graded_q, group_cols: list[Any]):
    """Deduplicate enrollment grades to 1 row per enrollment_id before grouping."""
    return (
        enr_graded_q.with_only_columns(
            m.Enrollment.enrollment_id.label("enrollment_id"),
            *group_cols,
            func.max(case((m.EnrollmentGrade.total_score.is_not(None), 1), else_=0)).label(
                "is_graded"
            ),
            func.max(case((_passing_grade_predicate(), 1), else_=0)).label("is_passed"),
            func.max(case((_failing_grade_predicate(), 1), else_=0)).label("is_failed"),
            maintain_column_froms=True,
        )
        .group_by(m.Enrollment.enrollment_id, *group_cols)
        .subquery()
    )


async def _academic_pass_rate_by_major(
    db: AsyncSession,
    enr_graded_q,
) -> list[MajorPassRateItem]:
    """Pass rate and grade completion rate grouped by student major."""
    sub = _deduplicated_enrollment_grade_subquery(
        enr_graded_q,
        [
            m.Major.major_code.label("major_code"),
            m.Major.major_name.label("major_name"),
        ],
    )
    rows = (
        await db.execute(
            select(
                sub.c.major_code,
                sub.c.major_name,
                func.count(sub.c.enrollment_id).label("total_enrollments"),
                func.coalesce(func.sum(sub.c.is_graded), 0).label("graded_count"),
                func.coalesce(func.sum(sub.c.is_passed), 0).label("passed_count"),
                func.coalesce(func.sum(sub.c.is_failed), 0).label("failed_count"),
            )
            .where(sub.c.major_code.is_not(None), sub.c.major_code != "")
            .group_by(sub.c.major_code, sub.c.major_name)
            .order_by(func.count(sub.c.enrollment_id).desc(), sub.c.major_name, sub.c.major_code)
        )
    ).mappings()
    items: list[MajorPassRateItem] = []
    for r in rows:
        total = int(r["total_enrollments"] or 0)
        graded = int(r["graded_count"] or 0)
        passed = int(r["passed_count"] or 0)
        failed = int(r["failed_count"] or 0)
        pending = max(0, total - graded)
        pass_rate = _pct(passed, graded)
        completion_rate = _pct(graded, total)
        items.append(
            MajorPassRateItem(
                major_code=str(r["major_code"]),
                major_name=str(r["major_name"] or r["major_code"]),
                total_enrollments=total,
                graded_count=graded,
                passed_count=passed,
                failed_count=failed,
                pending_count=pending,
                pass_rate=pass_rate,
                grade_completion_rate=completion_rate,
                availability_status="AVAILABLE" if pass_rate is not None else "NOT_EVALUATED",
            )
        )
    return items


async def _academic_incomplete_student_profiles(
    db: AsyncSession,
    student_q,
) -> StudentProfileCompletenessAlert:
    """Evaluate active business student profiles against academic_student Import Contract required fields."""
    contract = IMPORT_CONTRACTS.get("academic_student")
    required_fields = (
        frozenset(contract.anchors)
        | frozenset(contract.required_on_intake)
        | frozenset(contract.required_on_create)
        if contract is not None
        else frozenset(
            {"student_code", "full_name", "program_code", "year_label", "student_status"}
        )
    )

    identity_conds = []
    identity_fields: list[str] = []
    if "student_code" in required_fields:
        identity_conds.append(_is_blank_text(m.Student.student_code))
        identity_fields.append("student_code")
    if "full_name" in required_fields:
        identity_conds.append(_is_blank_text(m.Student.full_name))
        identity_fields.append("full_name")

    placement_conds = []
    placement_fields: list[str] = []
    if "program_code" in required_fields:
        placement_conds.append(m.Student.program_id.is_(None))
        placement_fields.append("program_code")
    if "year_label" in required_fields:
        placement_conds.append(m.Student.admission_year_id.is_(None))
        placement_fields.append("year_label")

    status_conds = []
    status_fields: list[str] = []
    if "student_status" in required_fields:
        status_conds.append(_is_blank_text(m.Student.student_status))
        status_fields.append("student_status")

    missing_identity = or_(*identity_conds) if identity_conds else literal(False)
    missing_placement = or_(*placement_conds) if placement_conds else literal(False)
    missing_status = or_(*status_conds) if status_conds else literal(False)
    any_missing = or_(missing_identity, missing_placement, missing_status)

    sub = (
        student_q.with_only_columns(
            m.Student.student_id.label("student_id"),
            any_missing.label("is_incomplete"),
            missing_identity.label("missing_identity"),
            missing_placement.label("missing_placement"),
            missing_status.label("missing_status"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery()
    )
    row = (
        (
            await db.execute(
                select(
                    func.count(func.distinct(sub.c.student_id)).label("total_students"),
                    func.count(func.distinct(sub.c.student_id))
                    .filter(sub.c.is_incomplete)
                    .label("incomplete_students"),
                    func.count(func.distinct(sub.c.student_id))
                    .filter(sub.c.missing_identity)
                    .label("missing_identity"),
                    func.count(func.distinct(sub.c.student_id))
                    .filter(sub.c.missing_placement)
                    .label("missing_placement"),
                    func.count(func.distinct(sub.c.student_id))
                    .filter(sub.c.missing_status)
                    .label("missing_status"),
                ).select_from(sub)
            )
        )
        .mappings()
        .one()
    )

    total_students = int(row.get("total_students") or 0)
    if total_students == 0:
        return StudentProfileCompletenessAlert(
            incomplete_student_count=None,
            total_students_evaluated=0,
            missing_field_groups=[],
            availability_status="NO_DATA",
        )

    incomplete_students = int(row.get("incomplete_students") or 0)
    groups: list[MissingFieldGroupItem] = []
    for g_key, g_label, g_fields, count_key in (
        ("identity", "Thông tin định danh (Mã SV, Họ tên)", identity_fields, "missing_identity"),
        (
            "academic_placement",
            "Chương trình đào tạo & Khóa tuyển sinh",
            placement_fields,
            "missing_placement",
        ),
        ("status", "Trạng thái sinh viên", status_fields, "missing_status"),
    ):
        affected = int(row.get(count_key) or 0)
        if g_fields and affected > 0:
            groups.append(
                MissingFieldGroupItem(
                    group_key=g_key,
                    group_label=g_label,
                    fields=g_fields,
                    affected_students=affected,
                )
            )
    return StudentProfileCompletenessAlert(
        incomplete_student_count=incomplete_students,
        total_students_evaluated=total_students,
        missing_field_groups=groups,
        availability_status="AVAILABLE",
    )


async def _academic_faculty_performance(
    db: AsyncSession,
    departments: tuple[int, ...],
    filters: ManagerDashboardFilters,
    enr_graded_q,
    students_by_faculty_map: dict[str, tuple[str, int]],
) -> list[FacultyPerformanceItem]:
    """Faculty performance comparison using direct faculty-level enrollment aggregation (never averaging majors)."""
    sub = _deduplicated_enrollment_grade_subquery(
        enr_graded_q,
        [
            m.Faculty.faculty_code.label("department_code"),
            m.Faculty.faculty_name.label("department_name"),
        ],
    )
    rows = list(
        (
            await db.execute(
                select(
                    sub.c.department_code,
                    sub.c.department_name,
                    func.count(sub.c.enrollment_id).label("total_enrollments"),
                    func.coalesce(func.sum(sub.c.is_graded), 0).label("graded_count"),
                    func.coalesce(func.sum(sub.c.is_passed), 0).label("passed_count"),
                    func.coalesce(func.sum(sub.c.is_failed), 0).label("failed_count"),
                )
                .where(sub.c.department_code.is_not(None), sub.c.department_code != "")
                .group_by(sub.c.department_code, sub.c.department_name)
                .order_by(
                    func.count(sub.c.enrollment_id).desc(),
                    sub.c.department_name,
                    sub.c.department_code,
                )
            )
        ).mappings()
    )

    # Optional previous semester comparison ONLY when a specific semester_code is selected and a prior semester exists
    prev_pass_by_faculty: dict[str, float | None] = {}
    if filters.semester_code:
        cur_sem = (
            await db.execute(
                select(m.Semester.start_date).where(
                    m.Semester.semester_code == filters.semester_code
                )
            )
        ).scalar_one_or_none()
        if cur_sem is not None:
            prev_sem_code = (
                await db.execute(
                    select(m.Semester.semester_code)
                    .where(m.Semester.start_date < cur_sem)
                    .order_by(m.Semester.start_date.desc(), m.Semester.semester_code.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if prev_sem_code:
                prev_filters = filters.model_copy(
                    update={"semester_code": prev_sem_code, "academic_year": None}
                )
                prev_enr_q, _, _, _ = business.query_for(
                    "academic",
                    "enrollments",
                    departments,
                    None,
                    dataset_id=filters.dataset_id,
                    staff_output=True,
                )
                prev_enr_q = business.apply_business_filters(
                    prev_enr_q, "academic", "enrollments", departments, prev_filters, subset=False
                ).outerjoin(
                    m.EnrollmentGrade,
                    m.EnrollmentGrade.enrollment_id == m.Enrollment.enrollment_id,
                )
                prev_sub = _deduplicated_enrollment_grade_subquery(
                    prev_enr_q,
                    [m.Faculty.faculty_code.label("department_code")],
                )
                prev_rows = (
                    await db.execute(
                        select(
                            prev_sub.c.department_code,
                            func.coalesce(func.sum(prev_sub.c.is_graded), 0).label("graded_count"),
                            func.coalesce(func.sum(prev_sub.c.is_passed), 0).label("passed_count"),
                        )
                        .where(
                            prev_sub.c.department_code.is_not(None),
                            prev_sub.c.department_code != "",
                        )
                        .group_by(prev_sub.c.department_code)
                    )
                ).mappings()
                for pr in prev_rows:
                    prev_pass_by_faculty[str(pr["department_code"])] = _pct(
                        int(pr["passed_count"] or 0), int(pr["graded_count"] or 0)
                    )

    items: list[FacultyPerformanceItem] = []
    seen_codes: set[str] = set()
    for r in rows:
        code = str(r["department_code"])
        seen_codes.add(code)
        name = str(r["department_name"] or code)
        total = int(r["total_enrollments"] or 0)
        graded = int(r["graded_count"] or 0)
        passed = int(r["passed_count"] or 0)
        failed = int(r["failed_count"] or 0)
        pending = max(0, total - graded)
        pass_rate = _pct(passed, graded)
        completion_rate = _pct(graded, total)
        prev_rate = prev_pass_by_faculty.get(code)
        change_pp = (
            round(pass_rate - prev_rate, 2)
            if pass_rate is not None and prev_rate is not None
            else None
        )
        student_count = students_by_faculty_map.get(code, (name, 0))[1]
        items.append(
            FacultyPerformanceItem(
                department_code=code,
                department_name=name,
                student_count=student_count,
                total_enrollments=total,
                graded_count=graded,
                passed_count=passed,
                failed_count=failed,
                pending_count=pending,
                pass_rate=pass_rate,
                grade_completion_rate=completion_rate,
                previous_pass_rate=prev_rate,
                change_pp=change_pp,
                availability_status="AVAILABLE" if pass_rate is not None else "NOT_EVALUATED",
            )
        )

    # Include faculties that have students but 0 enrollments in the selected period
    for code, (name, stu_count) in students_by_faculty_map.items():
        if code not in seen_codes:
            items.append(
                FacultyPerformanceItem(
                    department_code=code,
                    department_name=name,
                    student_count=stu_count,
                    total_enrollments=0,
                    graded_count=0,
                    passed_count=0,
                    failed_count=0,
                    pending_count=0,
                    pass_rate=None,
                    grade_completion_rate=None,
                    previous_pass_rate=prev_pass_by_faculty.get(code),
                    change_pp=None,
                    availability_status="NOT_EVALUATED",
                )
            )
    return items


async def _academic_dashboard(
    db: AsyncSession,
    departments: tuple[int, ...],
    filters: ManagerDashboardFilters,
) -> ManagerDashboardResponse:
    def proj(entity: str, filtered: bool = True):
        q, tbl, _, _ = business.query_for(
            "academic", entity, departments, None, dataset_id=filters.dataset_id, staff_output=True
        )
        if filtered:
            q = business.apply_business_filters(
                q, "academic", entity, departments, filters, subset=False
            )
        return q, tbl

    # "Cập nhật lần cuối" của mỗi nhóm được tính một lần trên tập đã lọc (CTE), không tính
    # truy vấn con cho từng dòng: bảng đăng ký học phần có hàng trăm nghìn dòng.
    async def scoped_counts(query, table, key, columns, aggregates, name):
        rows = query.with_only_columns(
            key.label("row_key"), *columns, maintain_column_froms=True
        ).cte(name)
        sync = business.scoped_last_sync(table, rows.c.row_key, departments, "academic")
        selected = [aggregate(rows) for aggregate in aggregates]
        if sync is not None:
            selected.append(sync.label("last_sync"))
        return (await db.execute(select(*selected).select_from(rows))).mappings().one()

    # 1. Students metrics (unique_students, active_students)
    student_q, student_tbl = proj("students")
    active_status = func.upper(m.Student.student_status).in_(("ACTIVE", "STUDYING", "ENROLLED"))
    s_row = await scoped_counts(
        student_q,
        student_tbl,
        m.Student.student_id,
        [active_status.label("is_active")],
        [
            lambda r: func.count(func.distinct(r.c.row_key)).label("unique_students"),
            lambda r: (
                func.count(func.distinct(r.c.row_key))
                .filter(r.c.is_active)
                .label("active_students")
            ),
        ],
        "scoped_students",
    )

    # 2. Classes metric (total_classes) - uses same scoped query as teaching_dashboard_extras
    class_q, class_tbl = manager_teaching_repo.build_scoped_classes_query(departments, filters)
    c_row = await scoped_counts(
        class_q,
        class_tbl,
        m.CourseClass.class_id,
        [],
        [lambda r: func.count(func.distinct(r.c.row_key)).label("total_classes")],
        "scoped_classes",
    )

    # 3. Enrollments + grades metrics
    enr_q, enr_tbl = proj("enrollments")
    enr_graded_q = enr_q.outerjoin(
        m.EnrollmentGrade, m.EnrollmentGrade.enrollment_id == m.Enrollment.enrollment_id
    )

    # Gom mỗi lượt đăng ký thành một dòng trước (bool_or giữ đúng nghĩa "có ít nhất một dòng
    # đạt điều kiện" của count(distinct ...) FILTER), rồi đếm một lượt thay vì sắp xếp lại
    # cả tập cho từng phép count(distinct).
    enr_rows = enr_graded_q.with_only_columns(
        m.Enrollment.enrollment_id.label("row_key"),
        m.Enrollment.student_id.label("student_id"),
        m.EnrollmentGrade.total_score.is_not(None).label("is_graded"),
        _passing_grade_predicate().label("is_passed"),
        _failing_grade_predicate().label("is_failed"),
        maintain_column_froms=True,
    ).cte("scoped_enrollments")
    per_enrollment = (
        select(
            enr_rows.c.row_key,
            enr_rows.c.student_id,
            func.bool_or(enr_rows.c.is_graded).label("any_graded"),
            func.bool_or(~enr_rows.c.is_graded).label("any_ungraded"),
            func.bool_or(enr_rows.c.is_passed).label("any_passed"),
            func.bool_or(enr_rows.c.is_failed).label("any_failed"),
        )
        .group_by(enr_rows.c.row_key, enr_rows.c.student_id)
        .subquery("per_enrollment")
    )
    e_selected = [
        func.count(func.distinct(per_enrollment.c.row_key)).label("total_enrollments"),
        func.count(func.distinct(per_enrollment.c.student_id)).label("enrolled_students"),
        func.count().filter(per_enrollment.c.any_graded).label("graded"),
        func.count().filter(per_enrollment.c.any_ungraded).label("ungraded"),
        func.count().filter(per_enrollment.c.any_passed).label("passed"),
        func.count().filter(per_enrollment.c.any_failed).label("failed"),
    ]
    enr_sync = business.scoped_last_sync(enr_tbl, enr_rows.c.row_key, departments, "academic")
    if enr_sync is not None:
        e_selected.append(enr_sync.label("last_sync"))
    e_row = (await db.execute(select(*e_selected).select_from(per_enrollment))).mappings().one()

    freshness = _max_dt(s_row.get("last_sync"), c_row.get("last_sync"), e_row.get("last_sync"))
    unique_students = int(s_row["unique_students"] or 0)
    active_students = int(s_row["active_students"] or 0)
    total_classes = int(c_row["total_classes"] or 0)
    total_enrollments = int(e_row["total_enrollments"] or 0)
    enrolled_students = int(e_row["enrolled_students"] or 0)
    graded = int(e_row["graded"] or 0)
    ungraded = int(e_row["ungraded"] or 0)
    passed = int(e_row["passed"] or 0)
    failed = int(e_row["failed"] or 0)

    has_students = unique_students > 0
    has_enrollments = total_enrollments > 0
    pass_rate = _pct(passed, graded)
    grade_completion = _pct(graded, total_enrollments)

    (
        unassigned_sections,
        assigned_lecturers_count,
        teaching_charts,
    ) = await manager_teaching_repo.teaching_dashboard_extras(db, departments, filters)
    total_programs, prog_last_sync = await _academic_total_programs(db, departments, filters)
    freshness = _max_dt(freshness, prog_last_sync)

    sections_requiring_lecturer = total_classes
    assigned_sections = (
        max(0, sections_requiring_lecturer - unassigned_sections)
        if sections_requiring_lecturer > 0
        else 0
    )
    lecturer_assignment_rate = _pct(assigned_sections, sections_requiring_lecturer)
    lecturer_assignment = LecturerAssignmentSummary(
        sections_requiring_lecturer=sections_requiring_lecturer,
        assigned_sections=assigned_sections,
        unassigned_sections=unassigned_sections if sections_requiring_lecturer > 0 else 0,
        assignment_rate=lecturer_assignment_rate,
        availability_status="AVAILABLE" if sections_requiring_lecturer > 0 else "NO_DATA",
        note=None
        if sections_requiring_lecturer > 0
        else "Chưa có lớp học phần nào trong phạm vi lọc để đánh giá phân công giảng viên.",
    )

    incomplete_profiles = await _academic_incomplete_student_profiles(db, student_q)

    metrics = [
        _build_metric(
            "unique_students",
            unique_students,
            availability="AVAILABLE" if has_students else "NO_DATA",
            freshness=s_row.get("last_sync"),
        ),
        _build_metric(
            "active_students",
            active_students,
            availability="AVAILABLE" if has_students else "NO_DATA",
            freshness=s_row.get("last_sync"),
        ),
        _build_metric(
            "enrolled_students_in_period",
            enrolled_students,
            availability="AVAILABLE" if has_enrollments else "NO_DATA",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "total_programs",
            total_programs,
            availability="AVAILABLE" if total_programs > 0 else "NO_DATA",
            freshness=prog_last_sync,
        ),
        _build_metric(
            "total_classes",
            total_classes,
            availability="AVAILABLE" if total_classes > 0 else "NO_DATA",
            freshness=c_row.get("last_sync"),
        ),
        _build_metric(
            "unassigned_sections",
            unassigned_sections,
            availability="AVAILABLE" if total_classes > 0 else "NO_DATA",
            freshness=c_row.get("last_sync"),
        ),
        _build_metric(
            "lecturer_assignment_rate",
            lecturer_assignment_rate,
            availability="AVAILABLE" if lecturer_assignment_rate is not None else "NOT_EVALUATED",
            freshness=c_row.get("last_sync"),
        ),
        _build_metric(
            "assigned_lecturers_count",
            assigned_lecturers_count,
            availability="AVAILABLE" if total_classes > 0 else "NO_DATA",
            freshness=c_row.get("last_sync"),
        ),
        _build_metric(
            "total_enrollments",
            total_enrollments,
            availability="AVAILABLE" if has_enrollments else "NO_DATA",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "graded_enrollments",
            graded,
            availability="AVAILABLE" if has_enrollments else "NO_DATA",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "ungraded_enrollments",
            ungraded,
            availability="AVAILABLE" if has_enrollments else "NO_DATA",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "passed_enrollments",
            passed,
            availability="AVAILABLE" if graded > 0 else "NOT_EVALUATED",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "failed_enrollments",
            failed,
            availability="AVAILABLE" if graded > 0 else "NOT_EVALUATED",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "pass_rate",
            pass_rate,
            availability="AVAILABLE" if pass_rate is not None else "NOT_EVALUATED",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "grade_completion_rate",
            grade_completion,
            availability="AVAILABLE" if grade_completion is not None else "NOT_EVALUATED",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "incomplete_student_profiles",
            incomplete_profiles.incomplete_student_count,
            availability=incomplete_profiles.availability_status,
            freshness=s_row.get("last_sync"),
        ),
    ]

    # 4. Breakdowns with stable chart_id
    charts: list[ManagerChart] = []
    for chart_id, label, key_col, name_col in (
        ("students_by_faculty", "Sinh viên theo khoa", "faculty_code", "faculty_name"),
        ("students_by_major", "Sinh viên theo ngành", "major_code", "major_name"),
        ("students_by_cohort", "Sinh viên theo khóa", "year_label", "year_label"),
    ):
        if key_col in student_q.selected_columns:
            k = student_q.selected_columns[key_col]
            n = student_q.selected_columns[name_col]
            rows = (
                await db.execute(
                    student_q.with_only_columns(
                        k.label("key"),
                        n.label("label"),
                        func.count(func.distinct(m.Student.student_id)).label("value"),
                        maintain_column_froms=True,
                    )
                    .where(k.is_not(None), k != "")
                    .group_by(k, n)
                    .order_by(func.count(func.distinct(m.Student.student_id)).desc(), n, k)
                )
            ).mappings()
            charts.append(
                ManagerChart(
                    chart_id=chart_id,
                    label=label,
                    counting_unit="student",
                    unit_label="sinh viên",
                    data_source="app.student",
                    items=[
                        BreakdownItem(
                            key=r["key"], label=r["label"] or str(r["key"]), value=int(r["value"])
                        )
                        for r in rows
                    ],
                )
            )

    # Classes by semester
    if "semester_code" in class_q.selected_columns:
        sk = class_q.selected_columns["semester_code"]
        ay = class_q.selected_columns.get("academic_year")
        cols = [
            sk.label("key"),
            func.count(func.distinct(m.CourseClass.class_id)).label("value"),
        ]
        group_cols = [sk]
        if ay is not None:
            cols.append(ay.label("academic_year"))
            group_cols.append(ay)
        rows = (
            await db.execute(
                class_q.with_only_columns(*cols, maintain_column_froms=True)
                .where(sk.is_not(None), sk != "")
                .group_by(*group_cols)
                .order_by(sk.desc())
            )
        ).mappings()
        charts.append(
            ManagerChart(
                chart_id="classes_by_semester",
                label="Lớp học phần theo học kỳ",
                counting_unit="class",
                unit_label="lớp",
                data_source="app.class",
                items=[
                    BreakdownItem(
                        key=r["key"],
                        label=f"{r['key']} ({r['academic_year']})"
                        if r.get("academic_year")
                        else str(r["key"]),
                        value=int(r["value"]),
                        extra={"academic_year": r.get("academic_year")},
                    )
                    for r in rows
                ],
            )
        )

    charts.extend(teaching_charts)

    # 5. Student enrollment trend (up to 6 most recent semesters)
    enrollment_trend = await _academic_student_enrollment_trend(db, departments, filters)
    charts.append(
        ManagerChart(
            chart_id="student_enrollment_trend",
            label="Xu hướng sinh viên đăng ký theo học kỳ",
            counting_unit="student",
            unit_label="sinh viên",
            data_source="app.enrollment, app.semester",
            items=[
                BreakdownItem(
                    key=it.semester_code,
                    label=it.semester_name,
                    value=it.student_count,
                    extra={
                        "semester_code": it.semester_code,
                        "semester_name": it.semester_name,
                        "academic_year": it.academic_year,
                        "student_count": it.student_count,
                        "period_order": it.period_order,
                    },
                )
                for it in enrollment_trend.items
            ],
        )
    )

    # 6. Pass rate by major
    pass_rate_majors = await _academic_pass_rate_by_major(db, enr_graded_q)
    charts.append(
        ManagerChart(
            chart_id="pass_rate_by_major",
            label="Tỷ lệ đạt theo ngành",
            counting_unit="enrollment",
            unit_label="lượt",
            data_source="app.enrollment, app.enrollment_grade, app.major",
            items=[
                BreakdownItem(
                    key=it.major_code,
                    label=it.major_name,
                    value=it.total_enrollments,
                    extra={
                        "major_code": it.major_code,
                        "major_name": it.major_name,
                        "total_enrollments": it.total_enrollments,
                        "graded_count": it.graded_count,
                        "passed_count": it.passed_count,
                        "failed_count": it.failed_count,
                        "pending_count": it.pending_count,
                        "pass_rate": it.pass_rate,
                        "grade_completion_rate": it.grade_completion_rate,
                        "availability_status": it.availability_status,
                    },
                )
                for it in pass_rate_majors
            ],
        )
    )

    # 7. Faculty performance comparison
    students_by_faculty_chart = next(
        (c for c in charts if c.chart_id == "students_by_faculty"), None
    )
    students_by_faculty_map: dict[str, tuple[str, int]] = (
        {
            str(it.key): (it.label, it.value)
            for it in students_by_faculty_chart.items
            if it.key is not None
        }
        if students_by_faculty_chart
        else {}
    )
    faculty_perf = await _academic_faculty_performance(
        db, departments, filters, enr_graded_q, students_by_faculty_map
    )
    charts.append(
        ManagerChart(
            chart_id="faculty_performance",
            label="So sánh hiệu quả đào tạo theo khoa",
            counting_unit="enrollment",
            unit_label="lượt",
            data_source="app.enrollment, app.enrollment_grade, app.faculty",
            items=[
                BreakdownItem(
                    key=it.department_code,
                    label=it.department_name,
                    value=it.total_enrollments,
                    extra={
                        "department_code": it.department_code,
                        "department_name": it.department_name,
                        "student_count": it.student_count,
                        "total_enrollments": it.total_enrollments,
                        "graded_count": it.graded_count,
                        "passed_count": it.passed_count,
                        "failed_count": it.failed_count,
                        "pending_count": it.pending_count,
                        "pass_rate": it.pass_rate,
                        "grade_completion_rate": it.grade_completion_rate,
                        "previous_pass_rate": it.previous_pass_rate,
                        "change_pp": it.change_pp,
                        "availability_status": it.availability_status,
                    },
                )
                for it in faculty_perf
            ],
        )
    )

    filter_groups = await _load_filter_options(
        db, "academic", departments, None, filters.dataset_id
    )
    filter_groups = await _annotate_academic_options(
        db, departments, filters.dataset_id, filter_groups
    )
    return ManagerDashboardResponse(
        domain="academic",
        dataset_id=filters.dataset_id,
        data_freshness=freshness,
        filters=filter_groups,
        metrics=metrics,
        charts=charts,
        note="Phân biệt sinh viên đang học với sinh viên đăng ký trong kỳ. Không tính chưa có điểm là không đạt; chưa tính GPA/tín chỉ tích lũy.",
        student_enrollment_trend=enrollment_trend,
        lecturer_assignment=lecturer_assignment,
        pass_rate_by_major=pass_rate_majors,
        incomplete_student_profiles=incomplete_profiles,
        faculty_performance=faculty_perf,
    )


async def _admission_years(
    db: AsyncSession,
    departments: tuple[int, ...],
    namespace: str,
    dataset_id: int,
    filters: ManagerDashboardFilters,
) -> tuple[list[AdmissionYearSummary], list[AdmissionSeasonSeries]]:
    """Số hồ sơ theo năm tuyển sinh và đường cộng dồn trong mùa, cùng phạm vi và bộ lọc
    (trừ năm) với dashboard, để so năm đang xem với các năm trước."""
    applications, _, _, _ = business.query_for(
        "admissions",
        "applications",
        departments,
        namespace,
        dataset_id=dataset_id,
        staff_output=True,
    )
    applications = business.apply_business_filters(
        applications,
        "admissions",
        "applications",
        departments,
        filters.model_copy(update={"year_label": None}),
        subset=False,
    )
    columns = applications.selected_columns
    subsets = business.SUBSETS["applications"]
    rows = (
        applications.with_only_columns(
            columns.admission_id,
            columns.year_label,
            columns.application_date,
            subsets["decided"]().label("decided"),
            subsets["accepted"]().label("accepted"),
            subsets["confirmed"]().label("confirmed"),
            subsets["declined"]().label("declined"),
        )
        .distinct()
        .subquery("admission_years")
    )
    c = rows.c
    grouped = (
        await db.execute(
            select(
                c.year_label,
                c.application_date,
                func.count().label("applications"),
                func.count().filter(c.decided).label("decided"),
                func.count().filter(c.accepted).label("admitted"),
                func.count().filter(c.confirmed).label("confirmed"),
                func.count().filter(c.declined).label("declined"),
            )
            .where(c.year_label.is_not(None))
            .group_by(c.year_label, c.application_date)
        )
    ).mappings()
    by_year: dict[str, list[Any]] = {}
    for row in grouped:
        by_year.setdefault(row["year_label"], []).append(row)

    summaries: list[AdmissionYearSummary] = []
    season: list[AdmissionSeasonSeries] = []
    for label, items in by_year.items():
        dated = sorted(
            (r for r in items if r["application_date"]), key=lambda r: r["application_date"]
        )
        first = dated[0]["application_date"] if dated else None
        summaries.append(
            AdmissionYearSummary(
                year_label=label,
                first_application=first,
                applications=sum(int(r["applications"]) for r in items),
                decided=sum(int(r["decided"]) for r in items),
                admitted=sum(int(r["admitted"]) for r in items),
                confirmed=sum(int(r["confirmed"]) for r in items),
                declined=sum(int(r.get("declined") or 0) for r in items),
            )
        )
        total = 0
        points = []
        for r in dated:
            total += int(r["applications"])
            points.append(
                AdmissionSeasonPoint(
                    day=(r["application_date"] - first).days,
                    applied_on=r["application_date"],
                    cumulative=total,
                )
            )
        season.append(AdmissionSeasonSeries(year_label=label, points=points))
    # Năm cũ trước, năm mới sau; năm chưa có ngày nộp xếp theo nhãn.
    order = {
        s.year_label: (s.first_application or datetime.min.date(), s.year_label) for s in summaries
    }
    summaries.sort(key=lambda s: order[s.year_label])
    season.sort(key=lambda s: order[s.year_label])
    return summaries, season


async def _admissions_source(
    db: AsyncSession, departments: tuple[int, ...], requested: int | None
) -> tuple[int | None, str | None]:
    """Bộ dữ liệu tuyển sinh đang hoạt động của phòng ban và namespace lineage của nó."""
    # Resolve active admissions source dataset (same as Staff dashboard)
    source_query = (
        select(func.min(Dataset.dataset_id).label("value"), SourceSystem.source_name.label("label"))
        .join(SourceSystem, SourceSystem.source_system_id == Dataset.source_system_id)
        .where(
            Dataset.domain == "admissions",
            Dataset.status == "ACTIVE",
            SourceSystem.is_active,
            Dataset.owner_department_id.in_(departments),
        )
        .group_by(SourceSystem.source_system_id, SourceSystem.source_name)
        .order_by(SourceSystem.source_name, SourceSystem.source_system_id)
    )
    sources = [dict(row) for row in (await db.execute(source_query)).mappings()]
    dataset_id = requested or (sources[0]["value"] if sources else None)
    namespace: str | None = None
    if dataset_id is not None:
        ns_row = (
            await db.execute(
                # Bản ghi đã xuất bản được gắn namespace = mã số nguồn, không phải source_code.
                select(Dataset.source_system_id).where(
                    Dataset.dataset_id == dataset_id,
                    Dataset.domain == "admissions",
                    Dataset.status == "ACTIVE",
                    Dataset.owner_department_id.in_(departments),
                )
            )
        ).scalar_one_or_none()
        namespace = None if ns_row is None else str(ns_row)

    return dataset_id, namespace


async def _admissions_dashboard(
    db: AsyncSession,
    departments: tuple[int, ...],
    filters: ManagerDashboardFilters,
) -> ManagerDashboardResponse:
    dataset_id, namespace = await _admissions_source(db, departments, filters.dataset_id)

    if namespace is None:
        metrics = [
            _build_metric(key, None, availability="UNPUBLISHED")
            for key in (
                "unique_applicants",
                "total_applications",
                "pending_count",
                "decided_count",
                "admitted_count",
                "rejected_count",
                "confirmed_count",
                "acceptance_rate",
                "confirmation_rate",
            )
        ]
        return ManagerDashboardResponse(
            domain="admissions",
            dataset_id=dataset_id,
            data_freshness=None,
            filters=[],
            metrics=metrics,
            charts=[],
            note="Chưa có nguồn dữ liệu tuyển sinh đang hoạt động trong phạm vi phòng ban.",
        )

    years, season = await _admission_years(db, departments, namespace, dataset_id, filters)
    # Không chọn năm thì xem năm mới nhất: cộng dồn nhiều năm làm sai mọi tỷ lệ.
    if filters.year_label is None and years:
        filters = filters.model_copy(update={"year_label": years[-1].year_label})

    # 1. Unique applicants (distinct applicant_id, NOT confirmed applications)
    app_q, app_tbl, _, _ = business.query_for(
        "admissions", "applicants", departments, namespace, dataset_id=dataset_id, staff_output=True
    )
    app_q = business.apply_business_filters(
        app_q, "admissions", "applicants", departments, filters, subset=False
    )
    app_q = business.filter_applicants(app_q, departments, namespace, filters)
    app_sync = business.last_sync(app_tbl, departments, "admissions")
    a_cols = [m.Applicant.applicant_id.label("applicant_id")]
    if app_sync is not None:
        a_cols.append(app_sync.label("last_sync"))
    a_sub = app_q.with_only_columns(*a_cols, maintain_column_froms=True).distinct().subquery()
    a_aggs = [func.count(func.distinct(a_sub.c.applicant_id)).label("unique_applicants")]
    if app_sync is not None:
        a_aggs.append(func.max(a_sub.c.last_sync).label("last_sync"))
    a_row = (await db.execute(select(*a_aggs).select_from(a_sub))).mappings().one()

    # 2. Reuse Staff Admissions Analytics aggregation!
    adm_q, adm_tbl, _, _ = business.query_for(
        "admissions",
        "applications",
        departments,
        namespace,
        dataset_id=dataset_id,
        staff_output=True,
    )
    adm_q = business.apply_business_filters(
        adm_q, "admissions", "applications", departments, filters, subset=False
    )
    adm_sync = business.last_sync(adm_tbl, departments, "admissions")
    agg_payload, agg_total = await admissions_analytics.aggregate(
        db,
        adm_q.add_columns(
            m.Admission.applicant_id,
            (adm_sync if adm_sync is not None else literal(None)).label("last_sync"),
        ),
        filters.granularity,
    )

    unique_applicants = int(a_row["unique_applicants"] or 0)
    total_apps = int(agg_total["application_count"] or 0)
    pending = int(agg_total["pending_result_count"] or 0)
    decided = int(agg_total["finalized_count"] or 0)
    admitted = int(agg_total["admitted_count"] or 0)
    rejected = int(agg_total["rejected_count"] or 0)
    confirmed = int(agg_total["confirmed_count"] or 0)

    acceptance_rate = _pct(admitted, decided)
    confirmation_rate = _pct(confirmed, admitted)
    freshness = _max_dt(a_row.get("last_sync"), agg_total.get("last_sync"))

    has_apps = total_apps > 0
    metrics = [
        _build_metric(
            "unique_applicants",
            unique_applicants,
            availability="AVAILABLE" if unique_applicants > 0 else "NO_DATA",
            freshness=a_row.get("last_sync"),
        ),
        _build_metric(
            "total_applications",
            total_apps,
            availability="AVAILABLE" if has_apps else "NO_DATA",
            freshness=agg_total.get("last_sync"),
        ),
        _build_metric(
            "pending_count",
            pending,
            availability="AVAILABLE" if has_apps else "NO_DATA",
            freshness=agg_total.get("last_sync"),
        ),
        _build_metric(
            "decided_count",
            decided,
            availability="AVAILABLE" if has_apps else "NO_DATA",
            freshness=agg_total.get("last_sync"),
        ),
        _build_metric(
            "admitted_count",
            admitted,
            availability="AVAILABLE" if has_apps else "NO_DATA",
            freshness=agg_total.get("last_sync"),
        ),
        _build_metric(
            "rejected_count",
            rejected,
            availability="AVAILABLE" if has_apps else "NO_DATA",
            freshness=agg_total.get("last_sync"),
        ),
        _build_metric(
            "confirmed_count",
            confirmed,
            availability="AVAILABLE" if has_apps else "NO_DATA",
            freshness=agg_total.get("last_sync"),
        ),
        _build_metric(
            "acceptance_rate",
            acceptance_rate,
            availability="AVAILABLE" if acceptance_rate is not None else "NOT_EVALUATED",
            freshness=agg_total.get("last_sync"),
        ),
        _build_metric(
            "confirmation_rate",
            confirmation_rate,
            availability="AVAILABLE" if confirmation_rate is not None else "NOT_EVALUATED",
            freshness=agg_total.get("last_sync"),
        ),
    ]

    charts = [
        ManagerChart(
            chart_id="breakdown_by_major",
            label="Hồ sơ xét tuyển theo ngành",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission",
            items=[
                BreakdownItem(
                    key=row["major_code"],
                    label=row["major_name"],
                    value=int(row["application_count"]),
                    extra={
                        "decided_count": int(row["finalized_count"]),
                        "admitted_count": int(row["admitted_count"]),
                        "rejected_count": int(row["rejected_count"]),
                        "pending_count": int(row["pending_result_count"]),
                        "confirmed_count": int(row["confirmed_count"]),
                    },
                )
                for row in agg_payload["by_major"]
            ],
        ),
        ManagerChart(
            chart_id="breakdown_by_method",
            label="Hồ sơ xét tuyển theo phương thức",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission",
            items=[
                BreakdownItem(
                    key=row["method_code"],
                    label=row["method_name"],
                    value=int(row["application_count"]),
                    extra={"share_pct": row["share_pct"]},
                )
                for row in agg_payload["by_method"]
            ],
        ),
        ManagerChart(
            chart_id="registration_trend",
            label="Xu hướng nộp hồ sơ theo thời gian",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission",
            items=[
                BreakdownItem(
                    key=row["period_start"].isoformat(),
                    label=row["period_start"].isoformat(),
                    value=int(row["application_count"]),
                    extra={"period_end": row["period_end"].isoformat()},
                )
                for row in agg_payload["registration_trend"]["points"]
            ],
        ),
    ]

    filter_groups = await _load_filter_options(db, "admissions", departments, namespace, dataset_id)
    return ManagerDashboardResponse(
        domain="admissions",
        dataset_id=dataset_id,
        data_freshness=freshness,
        filters=filter_groups,
        metrics=metrics,
        charts=charts,
        note="Tái sử dụng logic tổng hợp của Staff Admissions Dashboard. Phân biệt thí sinh duy nhất và hồ sơ; không suy diễn hoàn tất nhập học từ CONFIRMED.",
        selected_year=filters.year_label,
        admission_years=years,
        admission_season=season,
    )


async def _hr_dashboard(
    db: AsyncSession,
    departments: tuple[int, ...],
    filters: ManagerDashboardFilters,
) -> ManagerDashboardResponse:
    def proj(entity: str, filtered: bool = True):
        q, tbl, _, _ = business.query_for(
            "hr", entity, departments, None, dataset_id=filters.dataset_id, staff_output=True
        )
        if filtered:
            q = business.apply_business_filters(q, "hr", entity, departments, filters, subset=False)
        return q, tbl

    # 1. Unique employees & active employees (NEVER add lecturers to employees!)
    emp_q, emp_tbl = proj("employees")
    emp_sync = business.last_sync(emp_tbl, departments, "hr")
    is_working = func.upper(m.Employee.employee_status) == "ACTIVE"
    e_cols = [m.Employee.employee_id.label("employee_id"), is_working.label("is_active")]
    if emp_sync is not None:
        e_cols.append(emp_sync.label("last_sync"))
    e_sub = emp_q.with_only_columns(*e_cols, maintain_column_froms=True).distinct().subquery()
    e_aggs = [
        func.count(func.distinct(e_sub.c.employee_id)).label("unique_employees"),
        func.count(func.distinct(e_sub.c.employee_id))
        .filter(e_sub.c.is_active)
        .label("active_employees"),
    ]
    if emp_sync is not None:
        e_aggs.append(func.max(e_sub.c.last_sync).label("last_sync"))
    e_row = (await db.execute(select(*e_aggs).select_from(e_sub))).mappings().one()

    # 2. Lecturers (1:1 extension of Employee)
    lec_q, lec_tbl = proj("lecturers")
    lec_sync = business.last_sync(lec_tbl, departments, "hr")
    l_cols = [m.Lecturer.employee_id.label("employee_id")]
    if lec_sync is not None:
        l_cols.append(lec_sync.label("last_sync"))
    l_sub = lec_q.with_only_columns(*l_cols, maintain_column_froms=True).distinct().subquery()
    l_aggs = [func.count(func.distinct(l_sub.c.employee_id)).label("total_lecturers")]
    if lec_sync is not None:
        l_aggs.append(func.max(l_sub.c.last_sync).label("last_sync"))
    l_row = (await db.execute(select(*l_aggs).select_from(l_sub))).mappings().one()

    # 3. Active assignments & departments
    asg_q, asg_tbl = proj("assignments")
    asg_sync = business.last_sync(asg_tbl, departments, "hr")
    asg_current = asg_q.where(business.current_assignment())
    a_cols = [
        m.Assignment.assignment_id.label("assignment_id"),
        m.Assignment.department_id.label("department_id"),
    ]
    if asg_sync is not None:
        a_cols.append(asg_sync.label("last_sync"))
    a_sub = asg_current.with_only_columns(*a_cols, maintain_column_froms=True).distinct().subquery()
    a_aggs = [
        func.count(func.distinct(a_sub.c.assignment_id)).label("active_assignments"),
        func.count(func.distinct(a_sub.c.department_id)).label("total_departments"),
    ]
    if asg_sync is not None:
        a_aggs.append(func.max(a_sub.c.last_sync).label("last_sync"))
    a_row = (await db.execute(select(*a_aggs).select_from(a_sub))).mappings().one()

    # 4. Qualifications (distinct from unique employees)
    qual_q, _ = proj("employee-qualifications")
    qual_count = int(
        (
            await db.execute(
                select(func.count()).select_from(
                    qual_q.with_only_columns(literal(1), maintain_column_froms=True).subquery()
                )
            )
        ).scalar_one()
        or 0
    )

    freshness = _max_dt(e_row.get("last_sync"), l_row.get("last_sync"), a_row.get("last_sync"))
    unique_employees = int(e_row["unique_employees"] or 0)
    active_employees = int(e_row["active_employees"] or 0)
    total_lecturers = int(l_row["total_lecturers"] or 0)
    total_departments = int(a_row["total_departments"] or 0)
    active_assignments = int(a_row["active_assignments"] or 0)

    has_emp = unique_employees > 0
    metrics = [
        _build_metric(
            "unique_employees",
            unique_employees,
            availability="AVAILABLE" if has_emp else "NO_DATA",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "active_employees",
            active_employees,
            availability="AVAILABLE" if has_emp else "NO_DATA",
            freshness=e_row.get("last_sync"),
        ),
        _build_metric(
            "total_lecturers",
            total_lecturers,
            availability="AVAILABLE" if has_emp else "NO_DATA",
            freshness=l_row.get("last_sync"),
        ),
        _build_metric(
            "total_departments",
            total_departments,
            availability="AVAILABLE" if total_departments > 0 else "NO_DATA",
            freshness=a_row.get("last_sync"),
        ),
        _build_metric(
            "active_assignments",
            active_assignments,
            availability="AVAILABLE" if active_assignments > 0 else "NO_DATA",
            freshness=a_row.get("last_sync"),
        ),
        _build_metric(
            "total_qualifications",
            qual_count,
            availability="AVAILABLE" if qual_count > 0 else "NO_DATA",
            freshness=e_row.get("last_sync"),
        ),
    ]

    charts: list[ManagerChart] = []

    # Employees by department (distinct employee_id in current assignments)
    if "department_code" in asg_current.selected_columns:
        dk = asg_current.selected_columns["department_code"]
        dn = asg_current.selected_columns["department_name"]
        rows = (
            await db.execute(
                asg_current.with_only_columns(
                    dk.label("key"),
                    dn.label("label"),
                    func.count(func.distinct(m.Assignment.employee_id)).label("employees"),
                    func.count(func.distinct(m.Assignment.assignment_id)).label("assignments"),
                    maintain_column_froms=True,
                )
                .where(dk.is_not(None), dk != "")
                .group_by(dk, dn)
                .order_by(func.count(func.distinct(m.Assignment.employee_id)).desc(), dn, dk)
            )
        ).mappings()
        dept_rows = list(rows)
        charts.append(
            ManagerChart(
                chart_id="employees_by_department",
                label="Nhân sự theo đơn vị hiện hành",
                counting_unit="employee",
                unit_label="người",
                data_source="app.assignment",
                items=[
                    BreakdownItem(
                        key=r["key"],
                        label=r["label"] or str(r["key"]),
                        value=int(r["employees"]),
                        extra={"assignments": int(r["assignments"])},
                    )
                    for r in dept_rows
                ],
            )
        )
        charts.append(
            ManagerChart(
                chart_id="assignments_by_department",
                label="Phân công nhân sự theo đơn vị",
                counting_unit="assignment",
                unit_label="phân công",
                data_source="app.assignment",
                items=[
                    BreakdownItem(
                        key=r["key"],
                        label=r["label"] or str(r["key"]),
                        value=int(r["assignments"]),
                    )
                    for r in dept_rows
                ],
            )
        )

    # Lecturers by academic title (học hàm) and academic degree (học vị)
    for chart_id, label, col_name in (
        ("lecturers_by_academic_title", "Phân bố học hàm giảng viên", "academic_title"),
        ("lecturers_by_academic_degree", "Phân bố học vị giảng viên", "academic_degree"),
    ):
        col = getattr(m.Lecturer, col_name)
        rows = (
            await db.execute(
                lec_q.with_only_columns(
                    col.label("key"),
                    func.count(func.distinct(m.Lecturer.employee_id)).label("value"),
                    maintain_column_froms=True,
                )
                .group_by(col)
                .order_by(
                    func.count(func.distinct(m.Lecturer.employee_id)).desc(), col.nulls_last()
                )
            )
        ).mappings()
        charts.append(
            ManagerChart(
                chart_id=chart_id,
                label=label,
                counting_unit="lecturer",
                unit_label="giảng viên",
                data_source="app.lecturer",
                items=[
                    BreakdownItem(
                        key=r["key"],
                        label=r["key"] or "Chưa cập nhật",
                        value=int(r["value"]),
                    )
                    for r in rows
                ],
            )
        )

    # Lecturers by faculty/department (join current assignment)
    lec_dept_rows = (
        await db.execute(
            lec_q.join(
                m.Assignment,
                and_(
                    m.Assignment.employee_id == m.Lecturer.employee_id,
                    business.current_assignment(),
                    m.Assignment.department_id.in_(departments),
                ),
            )
            .join(m.Department, m.Department.department_id == m.Assignment.department_id)
            .with_only_columns(
                m.Department.department_code.label("key"),
                m.Department.department_name.label("label"),
                func.count(func.distinct(m.Lecturer.employee_id)).label("value"),
                maintain_column_froms=True,
            )
            .group_by(m.Department.department_code, m.Department.department_name)
            .order_by(
                func.count(func.distinct(m.Lecturer.employee_id)).desc(),
                m.Department.department_name,
            )
        )
    ).mappings()
    charts.append(
        ManagerChart(
            chart_id="lecturers_by_faculty",
            label="Giảng viên theo khoa/đơn vị",
            counting_unit="lecturer",
            unit_label="giảng viên",
            data_source="app.lecturer",
            items=[
                BreakdownItem(
                    key=r["key"],
                    label=r["label"] or str(r["key"]),
                    value=int(r["value"]),
                )
                for r in lec_dept_rows
            ],
        )
    )

    filter_groups = await _load_filter_options(db, "hr", departments, None, filters.dataset_id)
    return ManagerDashboardResponse(
        domain="hr",
        dataset_id=filters.dataset_id,
        data_freshness=freshness,
        filters=filter_groups,
        metrics=metrics,
        charts=charts,
        note="Lecturer là phần mở rộng 1:1 của Employee nên không cộng gộp thành tổng nhân sự. Phân biệt nhân sự duy nhất với số lượt phân công và văn bằng.",
    )


async def read_admissions_rows(
    db: AsyncSession, access: ManagerAccess, filters: ManagerDashboardFilters
) -> list[dict[str, Any]]:
    """Hồ sơ tuyển sinh đã công bố của mọi năm, lọc theo ngành/phương thức như dashboard.

    Dùng chung cho các trang phân tích, báo cáo tổng hợp và xuất danh sách để số liệu khớp nhau.
    """
    _resolve_domain(access, "admissions")
    departments = _departments_for(access, "admissions")
    dataset_id, namespace = await _admissions_source(db, departments, filters.dataset_id)
    if namespace is None or dataset_id is None:
        return []
    query, table, _, _ = business.query_for(
        "admissions",
        "applications",
        departments,
        namespace,
        dataset_id=dataset_id,
        staff_output=True,
    )
    # Năm do người gọi chọn (cần cả năm trước để so sánh).
    query = business.apply_business_filters(
        query,
        "admissions",
        "applications",
        departments,
        filters.model_copy(update={"year_label": None}),
        subset=False,
    )
    sync = business.last_sync(table, departments, "admissions")
    query = query.add_columns(
        m.Admission.applicant_id,
        m.AdmissionMethod.max_score,
        m.Applicant.province,
        m.Applicant.gender,
        m.Applicant.date_of_birth,
        (sync if sync is not None else literal(None)).label("last_sync"),
    )
    return [dict(row) for row in (await db.execute(query)).mappings()]


def admissions_today() -> date:
    return datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()


async def read_admissions_insights(
    db: AsyncSession,
    access: ManagerAccess,
    filters: ManagerDashboardFilters,
    compare_year: str | None = None,
) -> AdmissionInsights:
    """Số liệu chi tiết cho các trang Phân tích tuyển sinh, Kết quả xét tuyển, Nhập học."""
    rows = await read_admissions_rows(db, access, filters)
    return admissions_insights.build_insights(
        rows, filters.year_label, admissions_today(), compare_year
    )


ADMISSIONS_EXPORT_LIMIT = 5_000


def _admissions_department(access: ManagerAccess) -> str:
    ids = {dept for area, dept in access.scopes if area == "admissions"}
    names = [d.department_name for d in access.context.departments if d.department_id in ids]
    return ", ".join(names) or "Phòng Tuyển sinh"


def _admissions_filter_label(
    rows: list[dict[str, Any]], filters: ManagerDashboardFilters
) -> str | None:
    """ "Ngành Công nghệ thông tin · Điểm thi THPT" khi người dùng lọc; None khi xem toàn bộ."""
    parts = []
    if filters.major_code:
        name = next(
            (r["major_name"] for r in rows if r.get("major_code") == filters.major_code), None
        )
        parts.append(f"Ngành {name or filters.major_code}")
    if filters.method_code:
        name = next(
            (r["method_name"] for r in rows if r.get("method_code") == filters.method_code), None
        )
        parts.append(name or filters.method_code)
    return " · ".join(parts) or None


async def build_admissions_report(
    db: AsyncSession,
    access: ManagerAccess,
    kind: str,
    filters: AdmissionInsightsFilters,
) -> tuple[PeriodicReport, str]:
    """Báo cáo tổng hợp tuyển sinh dựng từ đúng số liệu của các trang phân tích."""
    rows = await read_admissions_rows(db, access, filters)
    insights = admissions_insights.build_insights(
        rows, filters.year_label, admissions_today(), filters.compare_year
    )
    report = admissions_reports.BUILDERS[kind](
        insights,
        department=_admissions_department(access),
        filter_label=_admissions_filter_label(rows, filters),
    )
    return report, insights.selected_year or "chua-co-nam"


async def build_admissions_list(
    db: AsyncSession,
    access: ManagerAccess,
    kind: str,
    filters: AdmissionListFilters,
) -> dict[str, Any]:
    """Danh sách hồ sơ tuyển sinh theo năm/ngành/phương thức, cùng dạng với trung tâm báo cáo."""
    rows = await read_admissions_rows(db, access, filters)
    year = admissions_reports.list_year(rows, filters.year_label)
    items, total = admissions_reports.build_list(rows, kind, year)  # type: ignore[arg-type]
    export = filters.format == "xlsx"
    if export and total > ADMISSIONS_EXPORT_LIMIT:
        raise AppException(
            f"Danh sách có hơn {ADMISSIONS_EXPORT_LIMIT:,} dòng. Hãy chọn một ngành hoặc phương thức.",
            status_code=422,
            code="REPORT_EXPORT_LIMIT",
        )
    page = items if export else items[filters.offset : filters.offset + filters.limit]
    return {
        "report": {"code": kind, "title": admissions_reports.LIST_TITLES[kind]},
        "department": _admissions_department(access),
        "created_at": datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")),
        "filters": {
            "Năm tuyển sinh": year or "Chưa có",
            "Phạm vi": _admissions_filter_label(rows, filters) or "Tất cả ngành, phương thức",
        },
        "status": "READY" if total else "NO_DATA",
        "note": None if total else "Không có hồ sơ phù hợp với bộ lọc.",
        "columns": admissions_reports.LIST_COLUMNS,
        "rows": page,
        "total": total,
        "offset": 0 if export else filters.offset,
        "summary": [("Số hồ sơ", total)],
    }


async def read_domain_dashboard(
    db: AsyncSession,
    access: ManagerAccess,
    filters: ManagerDashboardFilters,
) -> ManagerDashboardResponse:
    domain = _resolve_domain(access, filters.domain)
    return await dashboard_for(db, domain, _departments_for(access, domain), filters)


# Dashboard đọc hàng trăm nghìn dòng nghiệp vụ (Đào tạo mất vài giây) nhưng số liệu chỉ đổi khi
# có lần đồng bộ Gold mới, bộ dữ liệu đổi trạng thái hoặc hồ sơ tuyển sinh được sửa qua API.
# Kết quả được giữ lại theo "phiên bản dữ liệu" đó; hết hạn sau DASHBOARD_CACHE_SECONDS để
# phòng thay đổi nằm ngoài các nguồn trên.
DASHBOARD_CACHE_SECONDS = 600
DASHBOARD_CACHE_SIZE = 256
_dashboard_cache: dict[str, tuple[str, float, ManagerDashboardResponse]] = {}
DATA_VERSION = text("""
    SELECT concat_ws('/',
        (SELECT concat_ws('|', max(finished_at), count(*)) FROM app.gold_sync_job),
        (SELECT concat_ws('|', max(updated_at), count(*), string_agg(status, ',' ORDER BY dataset_id))
         FROM app.dataset),
        (SELECT concat_ws('|', max(created_at), count(*)) FROM app.admission_event),
        CAST(timezone('Asia/Ho_Chi_Minh', now()) AS date))
""")


async def data_version(db: AsyncSession) -> str | None:
    """Phiên bản dữ liệu nghiệp vụ hiện tại; None thì không dùng cache."""
    return str((await db.execute(DATA_VERSION)).scalar_one())


async def dashboard_for(
    db: AsyncSession,
    domain: DomainName,
    departments: tuple[int, ...],
    filters: ManagerDashboardFilters,
) -> ManagerDashboardResponse:
    """Chỉ số nghiệp vụ của một lĩnh vực trong phạm vi các phòng ban đã cho."""
    key = f"{domain}:{sorted(departments)}:{filters.model_dump_json()}"
    version = await data_version(db)
    cached = _dashboard_cache.get(key) if version is not None else None
    if (
        cached is not None
        and cached[0] == version
        and monotonic() - cached[1] < DASHBOARD_CACHE_SECONDS
    ):
        return cached[2].model_copy(deep=True)
    if domain == "academic":
        result = await _academic_dashboard(db, departments, filters)
    elif domain == "admissions":
        result = await _admissions_dashboard(db, departments, filters)
    else:
        result = await _hr_dashboard(db, departments, filters)
    if version is None:
        return result
    if len(_dashboard_cache) >= DASHBOARD_CACHE_SIZE:
        _dashboard_cache.pop(next(iter(_dashboard_cache)))
    _dashboard_cache[key] = (version, monotonic(), result.model_copy(deep=True))
    return result


async def read_dashboard_for_departments(
    db: AsyncSession, domain: DomainName, departments: tuple[int, ...]
) -> ManagerDashboardResponse:
    """Dashboard Đào tạo/Tuyển sinh của các phòng sở hữu dữ liệu, không lọc thêm.

    Dùng cho báo cáo toàn trường của VIEWER: cùng cách tính với dashboard của manager.
    """
    if domain in {"academic", "admissions"}:
        return await dashboard_for(db, domain, departments, ManagerDashboardFilters(domain=domain))
    raise ValueError("Nhân sự dùng app.repositories.hr_dashboard_repo")


async def dataset_quality_supervision(
    db: AsyncSession,
    access: ManagerAccess,
    domain: DomainName | None = None,
    dataset_id: int | None = None,
) -> DatasetQualitySupervisionResponse:
    """Per-dataset quality summary distinguishing VERIFIED issues from GOLD_UPDATED."""
    scope_clause, params = report_repo.dataset_scope(
        access, ReportFilters(domain=domain, dataset_id=dataset_id)
    )
    query = text(f"""
        SELECT
            d.dataset_id,
            d.dataset_code,
            d.dataset_name,
            d.domain,
            cr.records_read AS evaluated_records,
            cr.records_passed AS valid_records,
            CASE
                WHEN cr.records_read IS NOT NULL AND cr.records_passed IS NOT NULL
                THEN GREATEST(cr.records_read - cr.records_passed, 0)
                ELSE cr.records_quarantined
            END AS invalid_records,
            cr.records_quarantined AS quarantined_records,
            COALESCE(iss.open_issues, 0) AS open_issues,
            COALESCE(iss.verified_issues, 0) AS verified_issues,
            COALESCE(cr.finished_at, cr.started_at) AS last_evaluation_time,
            COALESCE(cr.publication_status, 'NOT_STARTED') AS publication_status,
            CASE
                WHEN gj.status = 'SUCCEEDED' AND gs.active_job_id = gj.job_id THEN 'GOLD_UPDATED'
                WHEN gj.status IS NOT NULL THEN gj.status
                ELSE 'NOT_STARTED'
            END AS gold_sync_status,
            (gj.status = 'SUCCEEDED' AND gs.active_job_id = gj.job_id) IS TRUE AS gold_updated
        FROM app.dataset d
        LEFT JOIN LATERAL (
            SELECT c.records_read, c.records_passed, c.records_quarantined,
                   c.publication_status, c.silver_snapshot_id, c.started_at, c.finished_at
            FROM app.cleaning_run c
            WHERE c.dataset_id = d.dataset_id AND c.domain = d.domain
            ORDER BY c.started_at DESC, c.run_id DESC
            LIMIT 1
        ) cr ON TRUE
        LEFT JOIN LATERAL (
            SELECT
                COUNT(*) FILTER (WHERE i.status IN ('ASSIGNED', 'PENDING_VERIFICATION')) AS open_issues,
                COUNT(*) FILTER (WHERE i.status = 'VERIFIED') AS verified_issues
            FROM app.data_quality_issue i
            WHERE i.dataset_id = d.dataset_id
              AND i.domain = d.domain
              AND i.department_id = d.owner_department_id
        ) iss ON TRUE
        LEFT JOIN LATERAL (
            SELECT g.job_id, g.status, g.scope, g.silver_snapshot_id
            FROM app.gold_job g
            WHERE g.dataset_id = d.dataset_id
              AND g.domain = d.domain
              AND cr.silver_snapshot_id IS NOT NULL
              AND g.silver_snapshot_id = cr.silver_snapshot_id
            ORDER BY g.created_at DESC, g.generation DESC, g.job_id DESC
            LIMIT 1
        ) gj ON TRUE
        LEFT JOIN app.gold_scope gs
          ON gs.scope = gj.scope AND gs.silver_snapshot_id = gj.silver_snapshot_id
        WHERE {scope_clause}
        ORDER BY d.domain, d.dataset_name, d.dataset_id
    """)
    rows = (await db.execute(query, params)).mappings().all()
    items = [_with_freshness(dict(row)) for row in rows]
    return DatasetQualitySupervisionResponse(items=items, total=len(items))


def _with_freshness(row: dict[str, Any]) -> DatasetQualitySummaryItem:
    limit = stale_after_days(str(row["dataset_code"]))
    age = days_since(row.get("last_evaluation_time"))
    return DatasetQualitySummaryItem(
        **row,
        stale_after_days=limit,
        days_since_evaluation=age,
        is_stale=age is None or age > limit,
    )


def _ingestion_base(access: ManagerAccess, domain: DomainName | None):
    """Mọi lần nhập tệp trong phạm vi phòng của người dùng, kèm trạng thái pipeline.

    Dùng chung cho nhật ký nhập liệu (có phân trang, lọc) và phần tổng hợp (đọc hết để biết lần
    lỗi nào đã được khắc phục).
    """
    scope_conditions = [
        and_(Dataset.domain == area, Dataset.owner_department_id == dept_id)
        for area, dept_id in access.scopes
    ]
    return ingestion_query(or_(*scope_conditions), domain)


def ingestion_query(scope_condition: Any, domain: str | None):
    """Truy vấn lần nhập tệp của các bộ dữ liệu thỏa `scope_condition` (điều kiện trên Dataset).

    Trưởng phòng truyền phạm vi phòng; nhân viên (trang Tổng quan) truyền các phòng được phân công.
    """
    job = IngestionJob
    p = staff_files.PIPELINE.c
    base = (
        select(
            job.ingestion_job_id.label("job_id"),
            job.upload_input["filename"].as_string().label("file_name"),
            Dataset.dataset_id,
            Dataset.dataset_name,
            Dataset.domain,
            m.User.username.label("uploaded_by"),
            job.created_at.label("uploaded_at"),
            staff_files.PROCESSING_STATUS.label("processing_status"),
            p.processing_error,
            p.valid_rows,
            p.merged_rows,
            p.rows_to_fix,
            p.summary_status.label("gold_status"),
            p.update_status.label("business_sync_status"),
            p.synced_records,
        )
        .select_from(job)
        .join(Dataset, Dataset.dataset_id == job.dataset_id)
        .outerjoin(m.User, func.cast(m.User.app_user_id, String) == job.requested_by)
        .outerjoin(staff_files.PIPELINE, literal(True))
        .where(
            Dataset.status == "ACTIVE",
            scope_condition,
            job.upload_input["filename"].as_string().is_not(None),
        )
    )
    if domain is not None:
        base = base.where(Dataset.domain == domain)
    return base


def attempt_from_row(r: Any) -> ingestion_summary.Attempt:
    return ingestion_summary.Attempt(
        job_id=int(r["job_id"]),
        file_name=r["file_name"],
        dataset_id=int(r["dataset_id"]),
        dataset_name=r["dataset_name"],
        uploaded_by=r["uploaded_by"],
        uploaded_at=ingestion_summary.as_utc(r["uploaded_at"]),
        status=r["processing_status"],
        error_code=r["processing_error"],
        synced_records=r["synced_records"],
    )


async def _all_attempts(
    db: AsyncSession, access: ManagerAccess, domain: DomainName | None
) -> list[ingestion_summary.Attempt]:
    rows = (await db.execute(_ingestion_base(access, domain))).mappings().all()
    return [attempt_from_row(r) for r in rows]


async def ingestion_attempts(
    db: AsyncSession, scope_condition: Any, domain: str | None
) -> list[ingestion_summary.Attempt]:
    """Mọi lần nhập tệp (đã rút gọn) của các bộ dữ liệu thỏa `scope_condition`."""
    rows = (await db.execute(ingestion_query(scope_condition, domain))).mappings().all()
    return [attempt_from_row(r) for r in rows]


async def list_ingestion_jobs(
    db: AsyncSession,
    access: ManagerAccess,
    filters: ManagerIngestionFilters,
) -> ManagerIngestionPage:
    """Nhật ký nhập liệu (chỉ đọc), kèm lý do lỗi và lần lỗi nào đã được khắc phục."""
    access.require_scope(filters.domain)
    job = IngestionJob
    base = _ingestion_base(access, filters.domain)
    if filters.dataset_id is not None:
        base = base.where(Dataset.dataset_id == filters.dataset_id)
    if filters.processing_status is not None:
        base = base.where(filters.processing_status == staff_files.PROCESSING_STATUS)
    if filters.search:
        base = base.where(
            or_(
                job.upload_input["filename"].as_string().icontains(filters.search, autoescape=True),
                Dataset.dataset_name.icontains(filters.search, autoescape=True),
            )
        )

    total = int(
        (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one() or 0
    )
    rows = (
        (
            await db.execute(
                base.order_by(job.created_at.desc().nulls_last(), job.ingestion_job_id.desc())
                .offset(filters.offset)
                .limit(filters.limit)
            )
        )
        .mappings()
        .all()
    )
    # "Đã khắc phục" cần biết lần thành công gần nhất của cả bộ dữ liệu, không chỉ trong trang này.
    last_success = (
        ingestion_summary.last_success_by_dataset(await _all_attempts(db, access, filters.domain))
        if any(r["processing_status"] == ingestion_summary.FAILED_STATUS for r in rows)
        else {}
    )

    items = []
    for r in rows:
        failed = r["processing_status"] == ingestion_summary.FAILED_STATUS
        items.append(
            ManagerIngestionItem(
                job_id=int(r["job_id"]),
                file_name=r["file_name"],
                dataset_id=int(r["dataset_id"]),
                dataset_name=r["dataset_name"],
                domain=r["domain"],
                uploaded_by=r["uploaded_by"],
                uploaded_at=r["uploaded_at"],
                processing_status=r["processing_status"],
                quality_summary=IngestionQualitySummary(
                    valid_rows=r["valid_rows"],
                    merged_rows=r["merged_rows"],
                    rows_to_fix=r["rows_to_fix"],
                ),
                synchronization_status=IngestionSyncSummary(
                    gold_status=r["gold_status"],
                    business_sync_status=r["business_sync_status"],
                    synced_records=r["synced_records"],
                ),
                processing_error=r["processing_error"],
                error_text=ingestion_summary.explain_error(r["processing_error"])[0]
                if failed
                else None,
                resolved_at=ingestion_summary.resolved_at(attempt_from_row(r), last_success),
            )
        )
    return ManagerIngestionPage(
        items=items, total=total, limit=filters.limit, offset=filters.offset
    )


async def read_ingestion_summary(
    db: AsyncSession, access: ManagerAccess, domain: DomainName | None
) -> IngestionSummaryResponse:
    """Tổng hợp nhập liệu: lỗi còn treo, tình trạng từng bộ dữ liệu, kết luận (xem ingestion_summary)."""
    access.require_scope(domain)
    scope_conditions = [
        and_(Dataset.domain == area, Dataset.owner_department_id == dept_id)
        for area, dept_id in access.scopes
    ]
    query = select(Dataset.dataset_id, Dataset.dataset_code, Dataset.dataset_name).where(
        Dataset.status == "ACTIVE", or_(*scope_conditions)
    )
    if domain is not None:
        query = query.where(Dataset.domain == domain)
    datasets = [
        ingestion_summary.DatasetRef(int(r[0]), str(r[1]), str(r[2]))
        for r in (await db.execute(query)).all()
    ]
    return ingestion_summary.build_summary(await _all_attempts(db, access, domain), datasets)
