"""Số liệu nghiệp vụ toàn trường cho dashboard điều hành của VIEWER.

Đào tạo và Tuyển sinh dùng lại dashboard của manager (cùng cách tính), gọi với các phòng sở
hữu dữ liệu; phần này chỉ chuyển sang hợp đồng chung và bổ sung các phân bố còn thiếu.
Phạm vi bổ sung: bản ghi có dấu vết Gold từ bộ dữ liệu đang hoạt động của lĩnh vực.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import manager_analytics_repo
from app.repositories.department_access_repo import active_departments
from app.repositories.hr_dashboard_repo import _codes, _lookup, chart, grouped, pct
from app.shared.executive_dashboard import ExecutiveDomain, ExecutiveKpi
from app.shared.hr_dashboard import HrChart, HrChartItem, HrKpi, HrTable, HrTableColumn, HrTableRow

if TYPE_CHECKING:
    from app.modules.manager.analytics_schemas import ManagerChart, ManagerMetricValue

DOMAIN_DEPARTMENTS = {"academic": "PDT", "admissions": "PTS"}
LETTER_GRADES = ("A+", "A", "B+", "B", "C+", "C", "D+", "D", "F")

student_status_label = _lookup(
    {
        **_codes(("ACTIVE", "STUDYING", "DANGHOC", "ENROLLED"), "studying", "Đang học"),
        **_codes(
            ("RESERVED", "SUSPENDED", "DEFERRED", "BAOLUU", "ONLEAVE"),
            "paused",
            "Bảo lưu, tạm dừng",
        ),
        **_codes(("DROPPED", "WITHDRAWN", "EXPELLED", "THOIHOC", "DROPOUT"), "dropped", "Thôi học"),
        **_codes(("GRADUATED", "TOTNGHIEP"), "graduated", "Đã tốt nghiệp"),
    },
    ("unknown", "Chưa cập nhật"),
)
degree_level_label = _lookup(
    {
        **_codes(("BACHELOR", "DAIHOC", "UNDERGRADUATE", "CUNHAN"), "bachelor", "Đại học"),
        **_codes(("ENGINEER", "KYSU"), "engineer", "Kỹ sư"),
        **_codes(("MASTER", "THACSI", "GRADUATE"), "master", "Thạc sĩ"),
        **_codes(("DOCTORATE", "PHD", "TIENSI"), "doctorate", "Tiến sĩ"),
        **_codes(("COLLEGE", "CAODANG"), "college", "Cao đẳng"),
    },
    ("unknown", "Chưa phân loại"),
)

TRACED_CTE = """
WITH sources AS (
    SELECT dataset_id FROM app.dataset WHERE domain = :domain AND status = 'ACTIVE'
), traced AS (
    SELECT DISTINCT (r.target_key ->> :key)::bigint AS id
    FROM app.gold_record_identity r
    JOIN app.gold_job gj ON CAST(gj.job_id AS text) = r.last_gold_job_id
    JOIN sources s ON s.dataset_id = gj.dataset_id
    WHERE r.entity = :entity
)
"""


async def _rows(db: AsyncSession, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(row) for row in (await db.execute(text(TRACED_CTE + sql), params)).mappings()]


# --- Dùng lại dashboard của phòng ------------------------------------------------------------


async def domain_departments(db: AsyncSession, domain: str) -> tuple[int, ...]:
    code = DOMAIN_DEPARTMENTS[domain]
    return tuple(
        row["department_id"]
        for row in await active_departments(db)
        if row["department_code"] == code
    )


async def manager_dashboard(db: AsyncSession, domain: str) -> Any | None:
    """Dashboard của phòng Đào tạo hoặc Tuyển sinh; None nếu phòng chưa được cấu hình."""
    departments = await domain_departments(db, domain)
    if not departments:
        return None
    return await manager_analytics_repo.read_dashboard_for_departments(db, domain, departments)


def find_metric(dashboard: Any | None, key: str) -> ManagerMetricValue | None:
    if dashboard is None:
        return None
    return next((metric for metric in dashboard.metrics if metric.metric_key == key), None)


def find_manager_chart(dashboard: Any | None, chart_id: str) -> ManagerChart | None:
    if dashboard is None:
        return None
    return next((item for item in dashboard.charts if item.chart_id == chart_id), None)


def kpi_from_metric(
    dashboard: Any | None,
    key: str,
    domain: ExecutiveDomain,
    *,
    label: str | None = None,
    href: str | None = None,
) -> ExecutiveKpi:
    """Chỉ số của manager sang KPI chung; chỉ số chưa đủ nguồn hiện 'chưa đánh giá'."""
    metric = find_metric(dashboard, key)
    if metric is None:
        return ExecutiveKpi(
            key=key,
            label=label or key,
            value=None,
            unit_label="",
            availability_status="NOT_EVALUATED",
            description="Phòng chưa có dữ liệu cho chỉ số này.",
            domain=domain,
            href=href,
        )
    status = metric.availability_status
    available = status == "AVAILABLE" and metric.value is not None
    return ExecutiveKpi(
        key=key,
        label=label or metric.business_label,
        value=metric.value if available else None,
        unit_label=metric.unit_label,
        availability_status="AVAILABLE"
        if available
        else "NO_DATA"
        if status == "NO_DATA"
        else "NOT_EVALUATED",
        description=metric.business_definition,
        note=metric.note,
        domain=domain,
        href=href,
    )


def kpi_from_hr(
    kpi: HrKpi | None, *, label: str | None = None, href: str | None = None
) -> ExecutiveKpi | None:
    if kpi is None:
        return None
    return ExecutiveKpi(
        **kpi.model_dump(exclude={"label"}), label=label or kpi.label, domain="hr", href=href
    )


def chart_from_manager(
    dashboard: Any | None,
    chart_id: str,
    *,
    title: str,
    chart_type: str,
    description: str,
    limit: int | None = None,
) -> HrChart:
    source = find_manager_chart(dashboard, chart_id)
    items = [
        HrChartItem(key=str(item.key or item.label), label=item.label, value=item.value)
        for item in (source.items if source else [])
    ]
    items.sort(key=lambda item: -item.value)
    total = sum(item.value for item in items)
    for item in items:
        item.share_pct = pct(item.value, total)
    return chart(
        chart_id,
        title,
        chart_type,
        source.unit_label if source else "",
        description,
        items[:limit] if limit else items,
        note=f"Hiển thị {limit}/{len(items)} nhóm lớn nhất."
        if limit and len(items) > limit
        else None,
        evaluated=source is not None,
    )


def faculty_table(dashboard: Any | None) -> HrTable:
    """Hiệu suất học tập theo khoa, lấy từ dashboard Đào tạo."""
    faculties = (dashboard.faculty_performance if dashboard else None) or []
    columns = (
        ("students", "Sinh viên"),
        ("enrollments", "Lượt đăng ký"),
        ("graded", "Đã có điểm"),
        ("passed", "Đạt"),
        ("failed", "Không đạt"),
    )
    return HrTable(
        table_id="faculty_performance",
        title="Kết quả học tập theo khoa",
        description="Mỗi khoa: số sinh viên, lượt đăng ký học phần, lượt đã có điểm, đạt và "
        "không đạt; tỷ lệ đạt tính trên lượt đã có điểm.",
        row_header="Khoa",
        unit_label="lượt",
        availability_status="AVAILABLE" if faculties else "NO_DATA",
        columns=[HrTableColumn(key=key, label=label) for key, label in columns],
        rows=[
            HrTableRow(
                key=item.department_code,
                label=item.department_name,
                values=[
                    item.student_count,
                    item.total_enrollments,
                    item.graded_count,
                    item.passed_count,
                    item.failed_count,
                ],
                total=item.total_enrollments,
                extra={
                    "pass_rate": item.pass_rate,
                    "grade_completion_rate": item.grade_completion_rate,
                },
            )
            for item in faculties
        ],
        extra_columns=[
            HrTableColumn(key="pass_rate", label="Tỷ lệ đạt (%)"),
            HrTableColumn(key="grade_completion_rate", label="Đã có điểm (%)"),
        ],
        show_total=False,
    )


def admission_years_table(dashboard: Any | None) -> HrTable:
    years = (dashboard.admission_years if dashboard else None) or []
    columns = (
        ("applications", "Hồ sơ"),
        ("decided", "Có kết quả"),
        ("admitted", "Trúng tuyển"),
        ("confirmed", "Xác nhận nhập học"),
    )
    return HrTable(
        table_id="admissions_by_year",
        title="Tuyển sinh qua các năm",
        description="Số hồ sơ, hồ sơ có kết quả, trúng tuyển và xác nhận nhập học của từng năm.",
        row_header="Năm tuyển sinh",
        unit_label="hồ sơ",
        availability_status="AVAILABLE" if years else "NO_DATA",
        columns=[HrTableColumn(key=key, label=label) for key, label in columns],
        rows=[
            HrTableRow(
                key=year.year_label,
                label=year.year_label,
                values=[year.applications, year.decided, year.admitted, year.confirmed],
                total=year.applications,
                extra={
                    "acceptance_rate": pct(year.admitted, year.decided),
                    "confirmation_rate": pct(year.confirmed, year.admitted),
                },
            )
            for year in years
        ],
        extra_columns=[
            HrTableColumn(key="acceptance_rate", label="Trúng tuyển / có kết quả (%)"),
            HrTableColumn(key="confirmation_rate", label="Xác nhận / trúng tuyển (%)"),
        ],
        show_total=False,
    )


# --- Phân bố bổ sung -------------------------------------------------------------------------


async def student_breakdowns(db: AsyncSession) -> dict[str, list[HrChartItem]]:
    """Sinh viên theo trạng thái, theo khoa và bậc (đang học), và phân bố điểm chữ."""
    params = {"domain": "academic", "entity": "student", "key": "student_id"}
    status_rows = await _rows(
        db,
        """SELECT s.student_status AS raw, count(*) AS n
        FROM app.student s JOIN traced t ON t.id = s.student_id GROUP BY 1""",
        params,
    )
    detail_rows = await _rows(
        db,
        """SELECT coalesce(f.faculty_name, 'Chưa xác định khoa') AS faculty,
            p.degree_level AS degree, s.student_status AS status
        FROM app.student s JOIN traced t ON t.id = s.student_id
        LEFT JOIN app.program p ON p.program_id = s.program_id
        LEFT JOIN app.major m ON m.major_id = p.major_id
        LEFT JOIN app.faculty f ON f.faculty_id = m.faculty_id""",
        params,
    )
    grade_rows = await _rows(
        db,
        """SELECT upper(trim(g.letter_grade)) AS grade, count(*) AS n
        FROM app.enrollment_grade g
        JOIN app.enrollment e ON e.enrollment_id = g.enrollment_id
        JOIN traced t ON t.id = e.student_id
        WHERE nullif(trim(g.letter_grade), '') IS NOT NULL GROUP BY 1""",
        params,
    )
    studying = [r for r in detail_rows if student_status_label(r["status"])[0] == "studying"]
    faculties: dict[str, int] = {}
    for row in studying:
        faculties[row["faculty"]] = faculties.get(row["faculty"], 0) + 1
    grades = {r["grade"]: r["n"] for r in grade_rows}
    grade_total = sum(grades.values())
    return {
        "status": grouped(((r["raw"], r["n"]) for r in status_rows), student_status_label),
        "faculty": grouped(
            ((name, n) for name, n in faculties.items()), lambda raw: (str(raw), str(raw))
        ),
        "degree": grouped(((r["degree"], 1) for r in studying), degree_level_label),
        "grade": [
            HrChartItem(
                key=grade,
                label=grade,
                value=grades.get(grade, 0),
                share_pct=pct(grades.get(grade, 0), grade_total),
            )
            for grade in (*LETTER_GRADES, *sorted(set(grades) - set(LETTER_GRADES)))
            if grade in LETTER_GRADES or grades.get(grade)
        ],
    }


async def admissions_extra(db: AsyncSession, year_label: str | None) -> dict[str, Any]:
    """Hồ sơ năm đang xem đã thành sinh viên, và thí sinh theo tỉnh."""
    params = {
        "domain": "admissions",
        "entity": "admission",
        "key": "admission_id",
        "year": year_label,
    }
    year_filter = """JOIN app.admission_year y ON y.admission_year_id = a.admission_year_id
        WHERE CAST(:year AS text) IS NULL OR y.year_label = :year"""
    converted = await _rows(
        db,
        f"""SELECT count(DISTINCT s.student_id) AS n
        FROM app.admission a JOIN traced t ON t.id = a.admission_id
        JOIN app.student s ON s.admission_id = a.admission_id
        {year_filter}""",
        params,
    )
    provinces = await _rows(
        db,
        f"""SELECT nullif(trim(ap.province), '') AS province, count(DISTINCT ap.applicant_id) AS n
        FROM app.admission a JOIN traced t ON t.id = a.admission_id
        JOIN app.applicant ap ON ap.applicant_id = a.applicant_id
        {year_filter}
        GROUP BY 1 ORDER BY n DESC""",
        params,
    )
    known = [r for r in provinces if r["province"]]
    unknown = sum(r["n"] for r in provinces if not r["province"])
    total = sum(r["n"] for r in provinces)
    return {
        "converted": converted[0]["n"] if converted else 0,
        "provinces": [
            HrChartItem(
                key=r["province"], label=r["province"], value=r["n"], share_pct=pct(r["n"], total)
            )
            for r in known[:10]
        ],
        "provinces_total": len(known),
        "province_unknown": unknown,
    }
