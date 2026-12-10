"""University-wide, zero-PII statistics for VIEWER (Ban Giám hiệu).

Business figures count business records that carry Gold lineage from an active
dataset: each record once, however many files published it. Per-file Gold
record_count would repeat a record for every file that published it. Gold
publication readiness still comes from the Gold catalog (viewer service).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from app.modules.viewer import service as viewer_service
from app.modules.viewer.stats_schemas import (
    DomainExecutivePillar,
    DomainGovernanceHealthItem,
    ViewerExecutiveOverviewResponse,
    ViewerGovernanceHealthResponse,
    ViewerStatsFilters,
)
from app.repositories.role_dashboard_repo import (
    CURRENT_ASSIGNMENT,
    SOURCE_CTE,
    owned,
    published_counts,
)
from app.shared.reporting import DOMAIN_NAMES
from app.shared.stats_contracts import (
    StatChart,
    StatChartPoint,
    StatChartSeries,
    StatKpiCard,
    StatsEnvelope,
    pct,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

PUBLISHED_SOURCE = "Bản ghi nghiệp vụ có dấu vết Gold từ dataset đang hoạt động"
PUBLISHED_NOTE = (
    "Đếm bản ghi nghiệp vụ đã đồng bộ từ Gold, mỗi bản ghi một lần; "
    "chỉ số tổng hợp, không truy xuất hồ sơ chi tiết hoặc PII."
)


def _blank(column: str) -> str:
    return f"coalesce(nullif(trim({column}),''),'Chưa cập nhật')"


# Breakdown queries: (key, label, count) per group. Server-owned SQL; inputs are bound.
STUDENTS_BY_STATUS = f"""SELECT {_blank('s.student_status')} AS key, {_blank('s.student_status')} AS label,
    count(*) AS count FROM app.student s WHERE {owned('s', 'student', 'student_id')} GROUP BY 1, 2"""
STUDENTS_BY_DEGREE = f"""SELECT {_blank('p.degree_level')} AS key, {_blank('p.degree_level')} AS label,
    count(*) AS count FROM app.student s JOIN app.program p ON p.program_id = s.program_id
    WHERE {owned('s', 'student', 'student_id')} GROUP BY 1, 2"""
STUDENTS_BY_FACULTY = f"""SELECT coalesce(f.faculty_code, 'UNKNOWN') AS key,
    coalesce(f.faculty_name, 'Chưa xác định khoa') AS label, count(*) AS count
    FROM app.student s JOIN app.program p ON p.program_id = s.program_id
    JOIN app.major mj ON mj.major_id = p.major_id LEFT JOIN app.faculty f ON f.faculty_id = mj.faculty_id
    WHERE {owned('s', 'student', 'student_id')} GROUP BY 1, 2"""
STUDENTS_BY_COHORT = f"""SELECT ay.year_label AS key, ay.year_label AS label, count(*) AS count
    FROM app.student s JOIN app.admission_year ay ON ay.admission_year_id = s.admission_year_id
    WHERE {owned('s', 'student', 'student_id')} GROUP BY 1, 2"""
CLASSES_BY_STATUS = f"""SELECT {_blank('c.class_status')} AS key, {_blank('c.class_status')} AS label,
    count(*) AS count FROM app."class" c WHERE {owned('c', 'class', 'class_id')} GROUP BY 1, 2"""

APPLICATIONS_BY_YEAR = f"""SELECT ay.year_label AS key, ay.year_label AS label, count(*) AS count
    FROM app.admission a JOIN app.admission_year ay ON ay.admission_year_id = a.admission_year_id
    WHERE {owned('a', 'admission', 'admission_id')} GROUP BY 1, 2"""
APPLICATIONS_BY_METHOD = f"""SELECT am.method_code AS key, am.method_name AS label, count(*) AS count
    FROM app.admission a JOIN app.admission_method am ON am.admission_method_id = a.admission_method_id
    WHERE {owned('a', 'admission', 'admission_id')} GROUP BY 1, 2"""
APPLICATIONS_BY_STATUS = f"""SELECT {_blank('upper(a.admission_status)')} AS key,
    {_blank('upper(a.admission_status)')} AS label, count(*) AS count
    FROM app.admission a WHERE {owned('a', 'admission', 'admission_id')} GROUP BY 1, 2"""
APPLICANTS_BY_PROVINCE = f"""SELECT {_blank('ap.province')} AS key, {_blank('ap.province')} AS label,
    count(*) AS count FROM app.applicant ap WHERE {owned('ap', 'applicant', 'applicant_id')} GROUP BY 1, 2"""

EMPLOYEES_BY_STATUS = f"""SELECT {_blank('upper(e.employee_status)')} AS key,
    {_blank('upper(e.employee_status)')} AS label, count(*) AS count
    FROM app.employee e WHERE {owned('e', 'employee', 'employee_id')} GROUP BY 1, 2"""
LECTURERS_BY_DEGREE = f"""SELECT {_blank('l.academic_degree')} AS key, {_blank('l.academic_degree')} AS label,
    count(*) AS count FROM app.lecturer l WHERE {owned('l', 'lecturer', 'employee_id')} GROUP BY 1, 2"""
LECTURERS_BY_TITLE = f"""SELECT {_blank('l.academic_title')} AS key, {_blank('l.academic_title')} AS label,
    count(*) AS count FROM app.lecturer l WHERE {owned('l', 'lecturer', 'employee_id')} GROUP BY 1, 2"""
PUBLISHED_EMPLOYEE = f"""EXISTS (SELECT 1 FROM app.employee e WHERE e.employee_id = a.employee_id
    AND {owned('e', 'employee', 'employee_id')})"""
ASSIGNMENTS_BY_DEPARTMENT = f"""SELECT d.department_code AS key, d.department_name AS label, count(*) AS count
    FROM app.assignment a JOIN app.department d ON d.department_id = a.department_id
    WHERE {CURRENT_ASSIGNMENT} AND {PUBLISHED_EMPLOYEE} GROUP BY 1, 2"""
ASSIGNMENT_TOTALS = f"""SELECT count(*) AS any_assignments,
    count(*) FILTER (WHERE {CURRENT_ASSIGNMENT}) AS current_assignments
    FROM app.assignment a WHERE {PUBLISHED_EMPLOYEE}"""


def _params(domain: str, dataset_id: int | None) -> dict[str, Any]:
    return {"domains": [domain], "departments": None, "dataset_id": dataset_id}


async def _breakdown(
    db: AsyncSession,
    domain: str,
    dataset_id: int | None,
    query: str,
    *,
    order: str = "count DESC, key",
    limit: int = 20,
) -> list[dict[str, Any]]:
    sql = f"WITH {SOURCE_CTE} {query} ORDER BY {order} LIMIT :limit"
    params = _params(domain, dataset_id) | {"limit": limit}
    return [dict(r) for r in (await db.execute(text(sql), params)).mappings()]


def _kpi(key: str, label: str, value: int | None, unit: str, unit_label: str, note: str | None = None) -> StatKpiCard:
    status = "NOT_EVALUATED" if value is None else "AVAILABLE" if value > 0 else "NO_DATA"
    return StatKpiCard(
        key=key, label=label, value=value, unit=unit, unit_label=unit_label,
        availability_status=status, note=note,
    )


def _chart(
    chart_id: str, title: str, chart_type: str, unit: str, unit_label: str, data: list[dict[str, Any]]
) -> StatChart:
    return StatChart(
        chart_id=chart_id,
        title=title,
        chart_type=chart_type,
        counting_unit=unit,
        unit_label=unit_label,
        data_source=PUBLISHED_SOURCE,
        availability_status="AVAILABLE" if data else "NO_DATA",
        items=[StatChartPoint(key=str(r["key"]), label=str(r["label"]), value=int(r["count"])) for r in data],
    )


def _envelope_status(counts: dict[str, int]) -> str:
    return "AVAILABLE" if any(counts.values()) else "NO_DATA"


async def viewer_executive_overview(
    db: AsyncSession, filters: ViewerStatsFilters
) -> ViewerExecutiveOverviewResponse:
    """University executive overview: Gold readiness plus published headline counts per domain."""
    overview = await viewer_service.overview(db)
    quality = await viewer_service.quality_overview(db)
    counts = await published_counts(db, ("academic", "admissions", "hr"), filters.dataset_id)

    domain_map = {d.domain: d for d in overview.domains}
    headline_specs = {
        "academic": ("Quy mô sinh viên", counts["students"], "sinh viên"),
        "admissions": ("Thí sinh tuyển sinh", counts["applicants"], "thí sinh"),
        "hr": ("Quy mô nhân sự", counts["employees"], "người"),
    }

    pillars: list[DomainExecutivePillar] = []
    for dom in ("academic", "admissions", "hr"):
        d_ov = domain_map[dom]
        h_label, h_val, h_unit = headline_specs[dom]
        pillars.append(
            DomainExecutivePillar(
                domain=dom,
                domain_name=DOMAIN_NAMES[dom],
                readiness_status=d_ov.status,
                active_datasets=d_ov.datasets,
                gold_current_sources=d_ov.sources.current,
                gold_total_sources=d_ov.sources.total,
                last_published_at=d_ov.last_published_at,
                headline_label=h_label,
                headline_value=h_val,
                headline_unit=h_unit,
                availability_status="AVAILABLE" if h_val else "NO_DATA",
            )
        )

    freshness_vals = [p.last_published_at for p in pillars if p.last_published_at is not None]
    max_freshness = max(freshness_vals) if freshness_vals else None

    kpis = [
        _kpi("gold_students_total", "Quy mô sinh viên", counts["students"], "student", "sinh viên", PUBLISHED_NOTE),
        _kpi("gold_applicants_total", "Thí sinh tuyển sinh", counts["applicants"], "applicant", "thí sinh", PUBLISHED_NOTE),
        _kpi("gold_employees_total", "Quy mô nhân sự", counts["employees"], "employee", "người", PUBLISHED_NOTE),
        StatKpiCard(
            key="ready_domains",
            label="Lĩnh vực sẵn sàng Gold toàn phần",
            value=overview.summary.ready_domains,
            unit="domain",
            unit_label="lĩnh vực",
            availability_status="AVAILABLE",
            note=f"Tổng {overview.summary.datasets} bộ dữ liệu đang hoạt động.",
        ),
        StatKpiCard(
            key="open_quality_issues",
            label="Phiếu chất lượng dữ liệu đang xử lý",
            value=quality.quality.assigned + quality.quality.pending_verification,
            unit="issue",
            unit_label="phiếu",
            availability_status="AVAILABLE",
            note=f"Đã xác minh: {quality.quality.verified}.",
        ),
    ]

    charts = [
        StatChart(
            chart_id="domain_gold_readiness",
            title="Tỷ lệ nguồn dữ liệu đã có Gold hiện hành theo phòng ban",
            chart_type="bar",
            counting_unit="percentage",
            unit_label="%",
            data_source="app.gold_scope, app.gold_job",
            availability_status="AVAILABLE",
            items=[
                StatChartPoint(
                    key=p.domain,
                    label=p.domain_name,
                    value=pct(p.gold_current_sources, p.gold_total_sources) or 0,
                    extra={
                        "readiness_status": p.readiness_status,
                        "current": p.gold_current_sources,
                        "total": p.gold_total_sources,
                        "active_datasets": p.active_datasets,
                    },
                )
                for p in pillars
            ],
        )
    ]

    return ViewerExecutiveOverviewResponse(
        role_scope="VIEWER",
        domain="university",
        data_freshness=max_freshness,
        availability_status="AVAILABLE" if overview.summary.datasets > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        pillars=pillars,
        note=PUBLISHED_NOTE + " Mức sẵn sàng lấy từ danh mục công bố Gold.",
    )


async def viewer_academic_summary(
    db: AsyncSession, filters: ViewerStatsFilters
) -> StatsEnvelope:
    """University academic summary over published business records."""
    ds = filters.dataset_id
    counts = await published_counts(db, ("academic",), ds)
    kpis = [
        _kpi("gold_students", "Tổng sinh viên", counts["students"], "student", "sinh viên"),
        _kpi("gold_programs", "Chương trình đào tạo", counts["programs"], "program", "chương trình"),
        _kpi("gold_classes", "Lớp học phần", counts["classes"], "class", "lớp"),
        _kpi("gold_enrollments", "Lượt đăng ký học phần", counts["enrollments"], "enrollment", "lượt"),
    ]
    charts = [
        _chart("viewer_students_by_status", "Cơ cấu sinh viên theo trạng thái học tập", "donut", "student",
               "sinh viên", await _breakdown(db, "academic", ds, STUDENTS_BY_STATUS)),
        _chart("viewer_academic_by_degree_level", "Sinh viên theo bậc đào tạo", "donut", "student", "sinh viên",
               await _breakdown(db, "academic", ds, STUDENTS_BY_DEGREE)),
        _chart("viewer_students_by_faculty", "Quy mô sinh viên theo khoa", "bar", "student", "sinh viên",
               await _breakdown(db, "academic", ds, STUDENTS_BY_FACULTY, limit=15)),
        _chart("viewer_students_by_cohort_trend", "Quy mô sinh viên theo khóa tuyển sinh", "line", "student",
               "sinh viên", await _breakdown(db, "academic", ds, STUDENTS_BY_COHORT, order="key")),
        _chart("viewer_classes_by_status", "Tình hình lớp học phần theo trạng thái", "bar", "class", "lớp",
               await _breakdown(db, "academic", ds, CLASSES_BY_STATUS)),
    ]
    return StatsEnvelope(
        role_scope="VIEWER",
        domain="academic",
        availability_status=_envelope_status(counts),
        kpis=kpis,
        charts=charts,
        note=PUBLISHED_NOTE,
    )


async def viewer_admissions_summary(
    db: AsyncSession, filters: ViewerStatsFilters
) -> StatsEnvelope:
    """University admissions summary over published business records (zero applicant PII)."""
    ds = filters.dataset_id
    counts = await published_counts(db, ("admissions",), ds)
    kpis = [
        _kpi("gold_distinct_applicants", "Thí sinh", counts["applicants"], "applicant", "thí sinh"),
        _kpi("gold_registrations", "Hồ sơ xét tuyển", counts["applications"], "application", "hồ sơ"),
    ]
    charts = [
        _chart("viewer_admissions_by_year", "Quy mô hồ sơ tuyển sinh theo năm", "line", "application", "hồ sơ",
               await _breakdown(db, "admissions", ds, APPLICATIONS_BY_YEAR, order="key")),
        _chart("viewer_admissions_by_method", "Cơ cấu hồ sơ theo phương thức xét tuyển", "donut", "application",
               "hồ sơ", await _breakdown(db, "admissions", ds, APPLICATIONS_BY_METHOD)),
        _chart("viewer_admissions_by_status", "Hồ sơ theo trạng thái xét tuyển", "bar", "application", "hồ sơ",
               await _breakdown(db, "admissions", ds, APPLICATIONS_BY_STATUS)),
        _chart("viewer_applicants_by_province", "Top tỉnh/thành phố theo số thí sinh", "bar", "applicant",
               "thí sinh", await _breakdown(db, "admissions", ds, APPLICANTS_BY_PROVINCE, limit=15)),
    ]
    return StatsEnvelope(
        role_scope="VIEWER",
        domain="admissions",
        availability_status=_envelope_status(counts),
        kpis=kpis,
        charts=charts,
        note=PUBLISHED_NOTE,
    )


async def viewer_hr_summary(db: AsyncSession, filters: ViewerStatsFilters) -> StatsEnvelope:
    """University HR summary over published business records (zero employee PII)."""
    ds = filters.dataset_id
    counts = await published_counts(db, ("hr",), ds)
    assignments = (
        await db.execute(text(f"WITH {SOURCE_CTE} {ASSIGNMENT_TOTALS}"), _params("hr", ds))
    ).mappings().one()
    # Without any assignment of a published employee, "0 current" would read as a finding.
    assignment_note = None if assignments["any_assignments"] else (
        "Chưa có dữ liệu phân công của nhân sự đã công bố; chưa đánh giá."
    )
    kpis = [
        _kpi("gold_employees", "Tổng nhân sự", counts["employees"], "employee", "người"),
        _kpi("gold_lecturers", "Giảng viên", counts["lecturers"], "lecturer", "giảng viên"),
        _kpi("gold_assignments", "Phân công công tác hiện hành",
             assignments["current_assignments"] if assignments["any_assignments"] else None,
             "assignment", "phân công", assignment_note),
    ]
    department_chart = _chart(
        "viewer_assignments_by_department", "Phân công hiện hành theo đơn vị", "bar", "assignment", "phân công",
        await _breakdown(db, "hr", ds, ASSIGNMENTS_BY_DEPARTMENT),
    )
    if assignment_note:
        department_chart.availability_status = "NOT_EVALUATED"
        department_chart.note = assignment_note
    charts = [
        _chart("viewer_hr_by_status", "Cơ cấu nhân sự theo trạng thái công tác", "donut", "employee", "người",
               await _breakdown(db, "hr", ds, EMPLOYEES_BY_STATUS)),
        _chart("viewer_lecturers_by_degree", "Phân bố học vị giảng viên", "bar", "lecturer", "giảng viên",
               await _breakdown(db, "hr", ds, LECTURERS_BY_DEGREE)),
        _chart("viewer_lecturers_by_title", "Phân bố học hàm giảng viên", "bar", "lecturer", "giảng viên",
               await _breakdown(db, "hr", ds, LECTURERS_BY_TITLE)),
        department_chart,
    ]
    return StatsEnvelope(
        role_scope="VIEWER",
        domain="hr",
        availability_status=_envelope_status(counts),
        kpis=kpis,
        charts=charts,
        note=PUBLISHED_NOTE,
    )


async def viewer_data_governance_health(db: AsyncSession) -> ViewerGovernanceHealthResponse:
    """Cross-department data readiness, cleaning quality, and issue resolution health."""
    overview = await viewer_service.overview(db)

    cleaning_rows = {
        str(r["domain"]): r
        for r in (
            await db.execute(
                text("""
                    WITH latest_cr AS (
                        SELECT DISTINCT ON (d.dataset_id)
                               d.domain,
                               COALESCE(cr.records_passed, 0) AS records_passed,
                               COALESCE(cr.records_quarantined, 0) AS records_quarantined
                        FROM app.dataset d
                        JOIN app.cleaning_run cr ON cr.dataset_id = d.dataset_id AND cr.domain = d.domain
                        WHERE d.status = 'ACTIVE' AND d.domain IN ('hr', 'academic', 'admissions')
                        ORDER BY d.dataset_id, cr.started_at DESC, cr.run_id DESC
                    )
                    SELECT domain,
                           COALESCE(SUM(records_passed), 0) AS passed,
                           COALESCE(SUM(records_quarantined), 0) AS quarantined
                    FROM latest_cr
                    GROUP BY domain
                """)
            )
        ).mappings()
    }

    issue_rows = {
        str(r["domain"]): r
        for r in (
            await db.execute(
                text("""
                    SELECT i.domain,
                           COUNT(*) FILTER (WHERE i.status = 'ASSIGNED') AS assigned,
                           COUNT(*) FILTER (WHERE i.status = 'PENDING_VERIFICATION') AS pending_verification,
                           COUNT(*) FILTER (WHERE i.status = 'VERIFIED') AS verified
                    FROM app.data_quality_issue i
                    JOIN app.dataset d ON d.dataset_id = i.dataset_id AND d.domain = i.domain
                    WHERE d.status = 'ACTIVE' AND i.domain IN ('hr', 'academic', 'admissions')
                    GROUP BY i.domain
                """)
            )
        ).mappings()
    }

    domains: list[DomainGovernanceHealthItem] = []
    for d_ov in overview.domains:
        cr = cleaning_rows.get(d_ov.domain, {})
        iss = issue_rows.get(d_ov.domain, {})
        domains.append(
            DomainGovernanceHealthItem(
                domain=d_ov.domain,
                domain_name=d_ov.name,
                readiness_status=d_ov.status,
                active_datasets=d_ov.datasets,
                datasets_without_scope=d_ov.sources.datasets_without_scope,
                gold_current=d_ov.sources.current,
                gold_total=d_ov.sources.total,
                gold_failed=d_ov.sources.gold_job_failed,
                sync_failed=d_ov.sources.sync_failed,
                latest_cleaning_passed=int(cr.get("passed") or 0),
                latest_cleaning_quarantined=int(cr.get("quarantined") or 0),
                issues_assigned=int(iss.get("assigned") or 0),
                issues_pending_verification=int(iss.get("pending_verification") or 0),
                issues_verified=int(iss.get("verified") or 0),
                last_published_at=d_ov.last_published_at,
            )
        )

    tot_quar = sum(d.latest_cleaning_quarantined for d in domains)
    tot_open = sum(d.issues_assigned + d.issues_pending_verification for d in domains)
    tot_verified = sum(d.issues_verified for d in domains)

    kpis = [
        StatKpiCard(
            key="university_cleaning_pass_rate",
            label="Tỷ lệ chất lượng toàn trường chưa đánh giá",
            value=None,
            unit="percentage",
            unit_label="%",
            availability_status="NOT_EVALUATED",
            note="Không gộp mẫu số giữa các dataset khác đơn vị hoặc chồng lấn.",
        ),
        StatKpiCard(
            key="university_quarantined_records",
            label="Lượt bản ghi cách ly ở lần làm sạch mới nhất từng dataset",
            value=tot_quar,
            unit="record",
            unit_label="bản ghi",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="university_open_issues",
            label="Phiếu lỗi chất lượng đang xử lý",
            value=tot_open,
            unit="issue",
            unit_label="phiếu",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="university_verified_issues",
            label="Phiếu lỗi chất lượng đã xác minh",
            value=tot_verified,
            unit="issue",
            unit_label="phiếu",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="governance_issues_by_domain",
            title="Tình trạng xử lý phiếu lỗi chất lượng theo phòng ban",
            chart_type="stacked_bar",
            counting_unit="issue",
            unit_label="phiếu",
            data_source="app.data_quality_issue",
            availability_status="AVAILABLE",
            series=[
                StatChartSeries(
                    series_key="assigned",
                    label="Đang sửa",
                    unit="phiếu",
                    points=[
                        StatChartPoint(key=d.domain, label=d.domain_name, value=d.issues_assigned)
                        for d in domains
                    ],
                ),
                StatChartSeries(
                    series_key="pending_verification",
                    label="Chờ xác minh",
                    unit="phiếu",
                    points=[
                        StatChartPoint(
                            key=d.domain, label=d.domain_name, value=d.issues_pending_verification
                        )
                        for d in domains
                    ],
                ),
                StatChartSeries(
                    series_key="verified",
                    label="Đã xác minh",
                    unit="phiếu",
                    points=[
                        StatChartPoint(key=d.domain, label=d.domain_name, value=d.issues_verified)
                        for d in domains
                    ],
                ),
            ],
        )
    ]

    return ViewerGovernanceHealthResponse(
        role_scope="VIEWER",
        domain="university",
        availability_status="AVAILABLE",
        kpis=kpis,
        charts=charts,
        domains=domains,
    )
