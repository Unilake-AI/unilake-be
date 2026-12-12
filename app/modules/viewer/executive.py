"""Dashboard điều hành của VIEWER: gộp KPI và cảnh báo của Đào tạo, Tuyển sinh, Nhân sự."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.modules.viewer import service
from app.repositories import hr_dashboard_detail_repo as hr_detail
from app.repositories import hr_dashboard_repo as hr
from app.repositories import viewer_executive_repo as repo
from app.shared.executive_dashboard import (
    ExecutiveAlert,
    ExecutiveAlerts,
    ExecutiveDashboard,
    ExecutiveKpi,
    ExecutiveMeta,
)
from app.shared.hr_dashboard import HrChartItem, HrDashboard

if TYPE_CHECKING:
    from datetime import date

    from sqlalchemy.ext.asyncio import AsyncSession

SCOPE_NOTE = (
    "Số liệu nghiệp vụ hiện hành của toàn trường, lấy từ các bộ dữ liệu đang hoạt động của "
    "3 phòng; cùng cách tính với dashboard của từng phòng."
)
TABS = {
    "academic": "/viewer?tab=academic",
    "admissions": "/viewer?tab=admissions",
    "hr": "/viewer?tab=workforce",
    "data": "/viewer?tab=data",
}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
# Tỷ lệ đạt chỉ đáng tin khi khoa có đủ lượt đã có điểm.
MIN_GRADED_FOR_PASS_RATE = 20


def _meta(report: str, as_of: date, freshness: dict[str, Any], filters: dict | None = None):
    return ExecutiveMeta(
        report=report,
        as_of=as_of,
        data_freshness=freshness,
        scope_note=SCOPE_NOTE,
        applied_filters=filters or {},
    )


def _value(kpi: ExecutiveKpi | None) -> float | None:
    return kpi.value if kpi and kpi.availability_status == "AVAILABLE" else None


def _ratio_kpi(students: ExecutiveKpi, lecturers: ExecutiveKpi | None) -> ExecutiveKpi:
    student_count = _value(students)
    lecturer_count = _value(lecturers)
    evaluated = bool(student_count is not None and lecturer_count)
    return ExecutiveKpi(
        key="student_lecturer_ratio",
        label="Sinh viên / giảng viên",
        value=round(student_count / lecturer_count, 1) if evaluated else None,  # type: ignore[operator]
        unit_label="SV/GV",
        availability_status="AVAILABLE" if evaluated else "NOT_EVALUATED",
        numerator=int(student_count) if evaluated else None,
        denominator=int(lecturer_count) if evaluated else None,
        description="Sinh viên đang học chia cho giảng viên đang công tác của toàn trường; "
        "chưa quy đổi theo chức danh, học vị như cách tính trong báo cáo kiểm định.",
        note=None if evaluated else "Thiếu số sinh viên đang học hoặc số giảng viên.",
        domain="university",
        href=TABS["hr"],
    )


async def _sources(db: AsyncSession) -> Any:
    return await service.overview(db)


def _data_kpi(publication: Any) -> ExecutiveKpi:
    current = sum(item.sources.current for item in publication.domains)
    total = sum(item.sources.total for item in publication.domains)
    without_scope = sum(item.sources.datasets_without_scope for item in publication.domains)
    return ExecutiveKpi(
        **hr.rate_kpi(
            "published_sources",
            "Nguồn dữ liệu đã công bố",
            current,
            total,
            "Tỷ lệ nguồn dữ liệu của 3 phòng đang có bản Gold hiện hành; số liệu trên dashboard "
            "chỉ đầy đủ khi các nguồn đã công bố.",
            note=f"{without_scope} bộ dữ liệu chưa được thiết lập phạm vi Gold, chưa tính."
            if without_scope
            else None,
        ).model_dump(),
        domain="data",
        href=TABS["data"],
    )


async def overview(db: AsyncSession) -> ExecutiveDashboard:
    """KPI toàn trường gộp 3 phòng, kèm tỷ lệ sinh viên/giảng viên và mức công bố dữ liệu."""
    as_of = hr.today()
    academic = await repo.manager_dashboard(db, "academic")
    admissions = await repo.manager_dashboard(db, "admissions")
    workforce = await hr.manager_workforce(db, None, None, as_of)
    lecturers = await hr.manager_lecturers(db, None, None, as_of)
    publication = await _sources(db)
    year = admissions.selected_year if admissions else None
    students = repo.kpi_from_metric(
        academic, "active_students", "academic", label="Sinh viên đang học", href=TABS["academic"]
    )
    active_lecturers = repo.kpi_from_hr(
        next((k for k in lecturers.kpis if k.key == "active_lecturers"), None),
        label="Giảng viên đang công tác",
        href=TABS["hr"],
    )
    kpis = [
        students,
        repo.kpi_from_metric(
            academic, "pass_rate", "academic", label="Tỷ lệ đạt học phần", href=TABS["academic"]
        ),
        repo.kpi_from_metric(
            academic,
            "lecturer_assignment_rate",
            "academic",
            label="Lớp đã có giảng viên",
            href=TABS["academic"],
        ),
        repo.kpi_from_metric(
            admissions,
            "total_applications",
            "admissions",
            label=f"Hồ sơ tuyển sinh {year}" if year else "Hồ sơ tuyển sinh",
            href=TABS["admissions"],
        ),
        repo.kpi_from_metric(
            admissions,
            "acceptance_rate",
            "admissions",
            label="Tỷ lệ trúng tuyển",
            href=TABS["admissions"],
        ),
        repo.kpi_from_metric(
            admissions,
            "confirmation_rate",
            "admissions",
            label="Tỷ lệ xác nhận nhập học",
            href=TABS["admissions"],
        ),
        repo.kpi_from_hr(
            next((k for k in workforce.kpis if k.key == "active_employees"), None),
            label="Nhân sự đang công tác",
            href=TABS["hr"],
        ),
        active_lecturers,
        repo.kpi_from_hr(
            next((k for k in lecturers.kpis if k.key == "doctor_rate"), None),
            label="Giảng viên có học vị Tiến sĩ",
            href=TABS["hr"],
        ),
        _ratio_kpi(students, active_lecturers),
        _data_kpi(publication),
    ]
    return ExecutiveDashboard(
        meta=_meta(
            "overview",
            as_of,
            {
                "academic": academic.data_freshness if academic else None,
                "admissions": admissions.data_freshness if admissions else None,
                "hr": workforce.meta.data_freshness,
            },
            {"year_label": year} if year else None,
        ),
        kpis=[kpi for kpi in kpis if kpi is not None],
    )


def _alert(
    key: str,
    severity: str,
    domain: str,
    title: str,
    detail: str,
    rule: str,
    value: float | None = None,
    unit_label: str = "",
) -> ExecutiveAlert:
    return ExecutiveAlert(
        key=key,
        severity=severity,  # type: ignore[arg-type]
        domain=domain,  # type: ignore[arg-type]
        title=title,
        detail=detail,
        rule=rule,
        value=value,
        unit_label=unit_label,
        href=TABS.get(domain),
    )


async def alerts(db: AsyncSession) -> ExecutiveAlerts:
    """Cảnh báo điều hành gộp 3 phòng, sinh theo luật nêu rõ trong từng cảnh báo."""
    as_of = hr.today()
    academic = await repo.manager_dashboard(db, "academic")
    admissions = await repo.manager_dashboard(db, "admissions")
    assignments = await hr.assignment_alerts(
        db, None, None, as_of, horizon_days=60, limit=1, offset=0, audience="manager"
    )
    publication = await _sources(db)
    quality = await service.quality_overview(db)
    items: list[ExecutiveAlert] = []

    for faculty in (academic.faculty_performance if academic else None) or []:
        if (
            faculty.pass_rate is not None
            and faculty.graded_count >= MIN_GRADED_FOR_PASS_RATE
            and faculty.pass_rate < 70
        ):
            items.append(
                _alert(
                    f"low_pass_rate_{faculty.department_code}",
                    "high" if faculty.pass_rate < 50 else "medium",
                    "academic",
                    f"Tỷ lệ đạt thấp ở {faculty.department_name}",
                    f"{faculty.passed_count}/{faculty.graded_count} lượt đã có điểm đạt học phần.",
                    "Tỷ lệ đạt dưới 70% (dưới 50% là mức cao) trên khoa có từ "
                    f"{MIN_GRADED_FOR_PASS_RATE} lượt đã có điểm.",
                    faculty.pass_rate,
                    "%",
                )
            )
    assignment = academic.lecturer_assignment if academic else None
    if assignment and assignment.unassigned_sections:
        items.append(
            _alert(
                "unassigned_sections",
                "medium",
                "academic",
                "Lớp học phần chưa có giảng viên",
                f"{assignment.unassigned_sections}/{assignment.sections_requiring_lecturer} lớp "
                "cần giảng viên chưa được phân công.",
                "Có ít nhất một lớp học phần cần giảng viên nhưng chưa được phân công.",
                assignment.unassigned_sections,
                "lớp",
            )
        )
    grading = repo.find_metric(academic, "grade_completion_rate")
    if grading and grading.value is not None and grading.value < 80:
        items.append(
            _alert(
                "grade_completion",
                "low",
                "academic",
                "Tiến độ nhập điểm chậm",
                f"Mới có {grading.value}% lượt đăng ký học phần có điểm.",
                "Tỷ lệ lượt đăng ký đã có điểm dưới 80%.",
                grading.value,
                "%",
            )
        )
    admitted = repo.find_metric(admissions, "admitted_count")
    confirmed = repo.find_metric(admissions, "confirmed_count")
    if admitted and confirmed and admitted.value is not None and confirmed.value is not None:
        waiting = int(admitted.value - confirmed.value)
        if waiting > 0:
            items.append(
                _alert(
                    "unconfirmed_admitted",
                    "medium",
                    "admissions",
                    "Thí sinh trúng tuyển chưa xác nhận nhập học",
                    f"{waiting}/{int(admitted.value)} hồ sơ trúng tuyển chưa xác nhận nhập học.",
                    "Có hồ sơ trúng tuyển chưa xác nhận nhập học trong năm tuyển sinh đang xem.",
                    waiting,
                    "hồ sơ",
                )
            )
    pending = repo.find_metric(admissions, "pending_count")
    if pending and pending.value:
        items.append(
            _alert(
                "pending_results",
                "low",
                "admissions",
                "Hồ sơ chưa có kết quả xét tuyển",
                f"{int(pending.value)} hồ sơ chưa có kết quả cuối.",
                "Có hồ sơ trong năm tuyển sinh đang xem chưa có kết quả cuối.",
                pending.value,
                "hồ sơ",
            )
        )
    counts = {kpi.key: kpi.value for kpi in assignments.kpis}
    for key, severity, title, rule in (
        (
            "departed_active",
            "high",
            "Nhân sự đã nghỉ còn phân công hiệu lực",
            "Có nhân sự đã nghỉ việc/nghỉ hưu nhưng phân công vẫn ở trạng thái hiệu lực.",
        ),
        (
            "overdue_active",
            "medium",
            "Phân công quá hạn vẫn hiệu lực",
            "Có phân công đã qua ngày kết thúc nhưng vẫn ở trạng thái hiệu lực.",
        ),
        (
            "expiring_soon",
            "low",
            "Phân công sắp hết hạn, chưa có phân công tiếp nối",
            "Có phân công hết hạn trong 60 ngày tới mà chưa có phân công tiếp nối.",
        ),
    ):
        value = counts.get(key)
        if value:
            items.append(
                _alert(
                    key,
                    severity,
                    "hr",
                    title,
                    f"{int(value)} phân công cần phòng Nhân sự rà soát.",
                    rule,
                    value,
                    "phân công",
                )
            )
    for domain in publication.domains:
        if domain.sources.gold_job_failed or domain.sources.sync_failed:
            failed = domain.sources.gold_job_failed + domain.sources.sync_failed
            items.append(
                _alert(
                    f"publication_failed_{domain.domain}",
                    "medium",
                    "data",
                    f"Lần cập nhật dữ liệu {domain.name.lower()} gần nhất bị lỗi",
                    f"{failed} nguồn có lượt tạo hoặc đồng bộ Gold mới nhất thất bại; dashboard "
                    "vẫn dùng bản đã công bố trước đó, số liệu mới nhất chưa lên.",
                    "Có nguồn dữ liệu có lượt tạo hoặc đồng bộ Gold mới nhất thất bại.",
                    failed,
                    "nguồn",
                )
            )
        if domain.status in {"PARTIAL", "PENDING"}:
            items.append(
                _alert(
                    f"publication_partial_{domain.domain}",
                    "medium",
                    "data",
                    f"Dữ liệu {domain.name.lower()} chưa công bố đầy đủ",
                    (
                        f"{domain.sources.datasets_without_scope} bộ dữ liệu chưa được thiết lập "
                        f"phạm vi Gold, {domain.sources.not_current} nguồn chưa có bản Gold "
                        "hiện hành."
                    ),
                    "Lĩnh vực có bộ dữ liệu chưa thiết lập phạm vi Gold hoặc nguồn chưa có bản "
                    "Gold hiện hành.",
                    domain.sources.datasets_without_scope + domain.sources.not_current,
                    "mục",
                )
            )
    open_issues = quality.quality.assigned + quality.quality.pending_verification
    if open_issues:
        items.append(
            _alert(
                "open_quality_issues",
                "low",
                "data",
                "Yêu cầu sửa dữ liệu đang mở",
                f"{quality.quality.assigned} yêu cầu đang xử lý, "
                f"{quality.quality.pending_verification} chờ xác minh.",
                "Có yêu cầu sửa dữ liệu chưa được xác minh xong.",
                open_issues,
                "yêu cầu",
            )
        )
    items.sort(key=lambda item: (SEVERITY_ORDER[item.severity], item.domain, item.key))
    return ExecutiveAlerts(
        meta=_meta("alerts", as_of, {}),
        items=items,
        counts={
            severity: sum(item.severity == severity for item in items)
            for severity in SEVERITY_ORDER
        },
    )


async def admissions(db: AsyncSession) -> ExecutiveDashboard:
    """Tuyển sinh toàn trường: phễu đến sinh viên, phương thức, ngành, tỉnh, các năm."""
    as_of = hr.today()
    data = await repo.manager_dashboard(db, "admissions")
    year = data.selected_year if data else None
    extra = await repo.admissions_extra(db, year)
    confirmed = repo.find_metric(data, "confirmed_count")
    confirmed_value = int(confirmed.value) if confirmed and confirmed.value is not None else 0
    kpis = [
        repo.kpi_from_metric(data, key, "admissions", label=label)
        for key, label in (
            ("unique_applicants", "Thí sinh"),
            ("total_applications", "Hồ sơ đăng ký"),
            ("admitted_count", "Trúng tuyển"),
            ("acceptance_rate", "Tỷ lệ trúng tuyển"),
            ("confirmation_rate", "Tỷ lệ xác nhận nhập học"),
        )
    ]
    kpis.append(
        ExecutiveKpi(
            **hr.rate_kpi(
                "converted_students",
                "Xác nhận đã thành sinh viên",
                extra["converted"],
                confirmed_value,
                "Tỷ lệ hồ sơ đã xác nhận nhập học có hồ sơ sinh viên tương ứng (sinh viên gắn với "
                "hồ sơ xét tuyển) trong năm đang xem.",
                note=None if confirmed_value else "Chưa có hồ sơ xác nhận nhập học.",
            ).model_dump(),
            domain="admissions",
        )
    )
    funnel = [
        ("applications", "Hồ sơ", repo.find_metric(data, "total_applications")),
        ("decided", "Có kết quả", repo.find_metric(data, "decided_count")),
        ("admitted", "Trúng tuyển", repo.find_metric(data, "admitted_count")),
        ("confirmed", "Xác nhận nhập học", confirmed),
    ]
    funnel_items = [
        HrChartItem(key=key, label=label, value=int(metric.value or 0) if metric else 0)
        for key, label, metric in funnel
    ]
    funnel_items.append(
        HrChartItem(key="students", label="Đã thành sinh viên", value=extra["converted"])
    )
    base = funnel_items[0].value
    for item in funnel_items:
        item.share_pct = hr.pct(item.value, base)
    unknown = extra["province_unknown"]
    return ExecutiveDashboard(
        meta=_meta(
            "admissions",
            as_of,
            {"admissions": data.data_freshness if data else None},
            {"year_label": year} if year else None,
        ),
        kpis=kpis,
        charts=[
            hr.chart(
                "admissions_funnel",
                f"Phễu tuyển sinh {year}" if year else "Phễu tuyển sinh",
                "bar",
                "hồ sơ",
                "Từ hồ sơ đăng ký đến khi trở thành sinh viên; tỷ lệ tính trên tổng hồ sơ.",
                funnel_items,
            ),
            repo.chart_from_manager(
                data,
                "breakdown_by_method",
                title="Hồ sơ theo phương thức xét tuyển",
                chart_type="donut",
                description="Số hồ sơ của năm đang xem theo phương thức xét tuyển.",
            ),
            repo.chart_from_manager(
                data,
                "breakdown_by_major",
                title="Ngành có nhiều hồ sơ nhất",
                chart_type="bar",
                description="Số hồ sơ của năm đang xem theo ngành đăng ký.",
                limit=10,
            ),
            hr.chart(
                "applicants_by_province",
                "Thí sinh theo tỉnh",
                "bar",
                "thí sinh",
                f"10 tỉnh có nhiều thí sinh nhất trên {extra['provinces_total']} tỉnh có thí sinh.",
                extra["provinces"],
                note=f"{unknown} thí sinh chưa cập nhật tỉnh, không tính." if unknown else None,
            ),
        ],
        tables=[repo.admission_years_table(data)],
    )


async def academic(db: AsyncSession) -> ExecutiveDashboard:
    """Đào tạo toàn trường: quy mô, trạng thái, kết quả học tập theo khoa, điểm chữ."""
    as_of = hr.today()
    data = await repo.manager_dashboard(db, "academic")
    breakdowns = await repo.student_breakdowns(db)
    kpis = [
        repo.kpi_from_metric(data, key, "academic", label=label)
        for key, label in (
            ("unique_students", "Tổng sinh viên"),
            ("active_students", "Sinh viên đang học"),
            ("total_programs", "Chương trình đào tạo"),
            ("pass_rate", "Tỷ lệ đạt học phần"),
            ("grade_completion_rate", "Lượt đăng ký đã có điểm"),
            ("lecturer_assignment_rate", "Lớp đã có giảng viên"),
        )
    ]
    return ExecutiveDashboard(
        meta=_meta("academic", as_of, {"academic": data.data_freshness if data else None}),
        kpis=kpis,
        charts=[
            hr.chart(
                "students_by_status",
                "Sinh viên theo trạng thái",
                "donut",
                "sinh viên",
                "Toàn bộ hồ sơ sinh viên theo trạng thái học tập hiện tại.",
                breakdowns["status"],
            ),
            hr.chart(
                "studying_by_faculty",
                "Sinh viên đang học theo khoa",
                "bar",
                "sinh viên",
                "Sinh viên đang học theo khoa quản lý ngành của chương trình.",
                breakdowns["faculty"],
            ),
            hr.chart(
                "studying_by_degree",
                "Sinh viên đang học theo bậc đào tạo",
                "donut",
                "sinh viên",
                "Sinh viên đang học theo bậc của chương trình đào tạo.",
                breakdowns["degree"],
            ),
            hr.chart(
                "grades_by_letter",
                "Phân bố điểm chữ",
                "bar",
                "lượt",
                "Số lượt học phần đã có điểm theo điểm chữ, mọi học kỳ.",
                breakdowns["grade"],
            ),
        ],
        tables=[repo.faculty_table(data)],
    )


def _pick(dashboard: HrDashboard, key: str):
    return next((k for k in dashboard.kpis if k.key == key), None)


async def workforce(db: AsyncSession) -> ExecutiveDashboard:
    """Nhân sự toàn trường: dùng lại dashboard của phòng Nhân sự cho mọi bộ dữ liệu."""
    as_of = hr.today()
    staff = await hr.manager_workforce(db, None, None, as_of)
    lecturers = await hr.manager_lecturers(db, None, None, as_of)
    ages = await hr_detail.workforce_age_gender(db, None, None, as_of)
    academic = await repo.manager_dashboard(db, "academic")
    active_lecturers = repo.kpi_from_hr(_pick(lecturers, "active_lecturers"))
    students = repo.kpi_from_metric(academic, "active_students", "academic")
    kpis = [
        repo.kpi_from_hr(_pick(staff, "active_employees"), label="Nhân sự đang công tác"),
        active_lecturers,
        repo.kpi_from_hr(_pick(lecturers, "doctor_rate")),
        repo.kpi_from_hr(_pick(lecturers, "professor_rate")),
        repo.kpi_from_hr(_pick(lecturers, "teaching_rate")),
        repo.kpi_from_hr(_pick(ages, "average_age")),
        repo.kpi_from_hr(_pick(ages, "over_55_rate")),
        _ratio_kpi(students, active_lecturers),
    ]
    charts = {chart.chart_id: chart for chart in (*staff.charts, *lecturers.charts)}
    return ExecutiveDashboard(
        meta=_meta(
            "workforce",
            as_of,
            {"hr": staff.meta.data_freshness},
            dict(lecturers.meta.applied_filters),
        ),
        kpis=[kpi for kpi in kpis if kpi is not None],
        charts=[
            charts[key]
            for key in (
                "lecturers_by_degree",
                "active_by_highest_level",
                "active_by_age",
                "active_by_gender",
                "hires_by_year",
                "lecturers_by_class_load",
            )
            if key in charts
        ],
        tables=[table for table in ages.tables if table.table_id == "age_by_staff_type"],
    )
