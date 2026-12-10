"""Production statistics queries for ADMISSIONS_MANAGER (Phòng Tuyển sinh - PTS)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Date, String, and_, case, cast, func, literal, literal_column, or_, select

from app.modules.admissions.models import CORRECTIONS
from app.modules.datasources.models import Dataset, SourceSystem
from app.modules.manager.analytics_schemas import ManagerDashboardFilters
from app.modules.manager.stats_schemas import (
    AdmissionsFunnelResponse,
    AdmissionsFunnelStep,
    AdmissionsGeographyResponse,
    AdmissionsPreferencesMajorsResponse,
    AdmissionsScoreDistributionResponse,
    AdmissionsStatsFilters,
    AdmissionsYearComparisonItem,
    HighSchoolStatItem,
    MajorConversionItem,
    MethodScoreStatsItem,
    PreferenceRankStatItem,
    ProvinceStatItem,
)
from app.modules.users import models as m
from app.repositories import manager_analytics_repo as mgr_analytics
from app.repositories import staff_business_repo as business
from app.shared.stats_contracts import (
    StatChart,
    StatChartPoint,
    StatChartSeries,
    StatKpiCard,
    StatsEnvelope,
    UnsupportedNotice,
    pct,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess

# Label of the bucket for applicants without a province. Server-owned constant: it is
# rendered inline in SQL so SELECT and GROUP BY share one expression.
UNKNOWN_PROVINCE = "Chưa cập nhật"


async def _resolve_admissions_scope(
    db: AsyncSession,
    access: ManagerAccess,
    requested_dataset_id: int | None,
) -> tuple[tuple[int, ...], int | None, str | None]:
    access.require_scope("admissions")
    departments = tuple(dept_id for area, dept_id in access.scopes if area == "admissions")
    source_query = (
        select(
            func.min(Dataset.dataset_id).label("value"), SourceSystem.source_name.label("label")
        )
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
    dataset_id = requested_dataset_id or (sources[0]["value"] if sources else None)
    namespace: str | None = None
    if dataset_id is not None:
        # Identities are namespaced by str(source_system_id) (Gold business sync).
        namespace = (
            await db.execute(
                select(cast(SourceSystem.source_system_id, String))
                .join(Dataset, Dataset.source_system_id == SourceSystem.source_system_id)
                .where(
                    Dataset.dataset_id == dataset_id,
                    Dataset.domain == "admissions",
                    Dataset.status == "ACTIVE",
                    Dataset.owner_department_id.in_(departments),
                )
            )
        ).scalar_one_or_none()
    return departments, dataset_id, namespace


def _to_dash_filters(filters: AdmissionsStatsFilters) -> ManagerDashboardFilters:
    return ManagerDashboardFilters(
        domain="admissions",
        dataset_id=filters.dataset_id,
        granularity=filters.granularity,
        year_label=filters.year_label,
        major_code=filters.major_code,
        method_code=filters.method_code,
        admission_status=filters.admission_status,
        application_from=filters.application_from,
        application_through=filters.application_through,
    )


def _unpublished_response(cls, **extra):
    return cls(
        role_scope="ADMISSIONS_MANAGER",
        domain="admissions",
        availability_status="UNPUBLISHED",
        note="Chưa có nguồn dữ liệu tuyển sinh đang hoạt động trong phạm vi phòng ban.",
        **extra,
    )


def _scoped_admissions_subquery(
    departments: tuple[int, ...],
    dataset_id: int | None,
    namespace: str,
    filters: AdmissionsStatsFilters,
):
    dash_filters = _to_dash_filters(filters)
    adm_q, adm_tbl, _, _ = business.stats_query_for(
        "admissions",
        "applications",
        departments,
        namespace,
        dataset_id=dataset_id,
        staff_output=True,
    )
    adm_q = business.apply_business_filters(
        adm_q, "admissions", "applications", departments, dash_filters, subset=False
    )
    adm_sync = business.last_sync(adm_tbl, departments, "admissions")
    st_upper = func.upper(m.Admission.admission_status)
    enr_upper = func.upper(func.coalesce(m.Admission.enrollment_status, ""))
    return (
        adm_q.outerjoin(m.Student, m.Student.admission_id == m.Admission.admission_id)
        .with_only_columns(
            m.Admission.admission_id.label("admission_id"),
            m.Admission.applicant_id.label("applicant_id"),
            m.AdmissionYear.year_label.label("year_label"),
            m.Major.major_code.label("major_code"),
            m.Major.major_name.label("major_name"),
            m.Program.degree_level.label("degree_level"),
            m.AdmissionMethod.method_code.label("method_code"),
            m.AdmissionMethod.method_name.label("method_name"),
            m.AdmissionMethod.max_score.label("method_max_score"),
            m.Admission.preference_rank.label("preference_rank"),
            m.Admission.admission_score.label("admission_score"),
            m.Admission.application_date.label("application_date"),
            m.Admission.enrollment_date.label("enrollment_date"),
            st_upper.label("admission_status"),
            enr_upper.label("enrollment_status"),
            m.Applicant.province.label("province"),
            m.Applicant.high_school_name.label("high_school_name"),
            m.Applicant.gender.label("gender"),
            m.Student.student_id.is_not(None).label("is_enrolled_student"),
            (adm_sync if adm_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("scoped_admissions")
    )


async def admissions_funnel(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AdmissionsStatsFilters,
) -> AdmissionsFunnelResponse:
    """Multi-stage admissions funnel: Applicants -> Applications -> Decided -> Accepted -> Confirmed -> Enrolled Students."""
    departments, dataset_id, namespace = await _resolve_admissions_scope(
        db, access, filters.dataset_id
    )
    if namespace is None:
        return _unpublished_response(AdmissionsFunnelResponse)

    sub = _scoped_admissions_subquery(departments, dataset_id, namespace, filters)
    rows = list(
        (
            await db.execute(
                select(
                    sub.c.year_label,
                    func.count(func.distinct(sub.c.applicant_id)).label("unique_applicants"),
                    func.count(sub.c.admission_id).label("total_applications"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_status.in_(("ACCEPTED", "REJECTED")))
                    .label("decided_count"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_status == "ACCEPTED")
                    .label("admitted_count"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_status == "REJECTED")
                    .label("rejected_count"),
                    func.count(sub.c.admission_id)
                    .filter(
                        sub.c.admission_status == "ACCEPTED",
                        sub.c.enrollment_status == "CONFIRMED",
                    )
                    .label("confirmed_count"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.is_enrolled_student, sub.c.admission_status == "ACCEPTED", sub.c.enrollment_status == "CONFIRMED")
                    .label("enrolled_students_count"),
                    func.max(sub.c.last_sync).label("last_sync"),
                )
                .group_by(sub.c.year_label)
                .order_by(sub.c.year_label.asc())
            )
        ).mappings()
    )

    by_year: list[AdmissionsYearComparisonItem] = []
    tot_apps = 0
    tot_decided = 0
    tot_admitted = 0
    tot_confirmed = 0
    tot_students = 0
    freshness = None
    for r in rows:
        apps = int(r["total_applications"] or 0)
        decided = int(r["decided_count"] or 0)
        admitted = int(r["admitted_count"] or 0)
        confirmed = int(r["confirmed_count"] or 0)
        students = int(r["enrolled_students_count"] or 0)
        tot_apps += apps
        tot_decided += decided
        tot_admitted += admitted
        tot_confirmed += confirmed
        tot_students += students
        if r.get("last_sync") and (freshness is None or r["last_sync"] > freshness):
            freshness = r["last_sync"]
        by_year.append(
            AdmissionsYearComparisonItem(
                year_label=str(r["year_label"] or "N/A"),
                unique_applicants=int(r["unique_applicants"] or 0),
                total_applications=apps,
                admitted_count=admitted,
                confirmed_count=confirmed,
                enrolled_students_count=students,
                acceptance_rate_pct=pct(admitted, decided),
                confirmation_rate_pct=pct(confirmed, admitted),
            )
        )

    # Distinct unique applicants overall (do not sum across years in case same applicant applied in 2 years)
    overall_applicants = int(
        (
            await db.execute(select(func.count(func.distinct(sub.c.applicant_id))).select_from(sub))
        ).scalar_one()
        or 0
    )

    funnel = [
        AdmissionsFunnelStep(
            step_key="total_applications",
            label="Tổng hồ sơ / nguyện vọng",
            count=tot_apps,
            unit="hồ sơ",
            conversion_from_prev_pct=None,
        ),
        AdmissionsFunnelStep(
            step_key="decided_applications",
            label="Đã có kết quả xét tuyển",
            count=tot_decided,
            unit="hồ sơ",
            conversion_from_prev_pct=pct(tot_decided, tot_apps),
        ),
        AdmissionsFunnelStep(
            step_key="admitted_applications",
            label="Trúng tuyển (Accepted)",
            count=tot_admitted,
            unit="hồ sơ",
            conversion_from_prev_pct=pct(tot_admitted, tot_decided),
        ),
        AdmissionsFunnelStep(
            step_key="confirmed_applications",
            label="Xác nhận nhập học (Confirmed)",
            count=tot_confirmed,
            unit="hồ sơ",
            conversion_from_prev_pct=pct(tot_confirmed, tot_admitted),
        ),
    ]

    kpis = [
        StatKpiCard(
            key="unique_applicants",
            label="Thí sinh duy nhất",
            value=overall_applicants if tot_apps > 0 else None,
            unit="applicant",
            unit_label="thí sinh",
            availability_status="AVAILABLE" if tot_apps > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="total_applications",
            label="Tổng hồ sơ đăng ký",
            value=tot_apps if tot_apps > 0 else None,
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE" if tot_apps > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="acceptance_rate",
            label="Tỷ lệ trúng tuyển (trên hồ sơ đã xét)",
            value=pct(tot_admitted, tot_decided),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if tot_decided > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="confirmation_rate",
            label="Tỷ lệ xác nhận nhập học (trên trúng tuyển)",
            value=pct(tot_confirmed, tot_admitted),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if tot_admitted > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="student_conversion_rate",
            label="Tỷ lệ hồ sơ xác nhận đã liên kết hồ sơ SV",
            value=pct(tot_students, tot_confirmed),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if tot_confirmed > 0 else "NOT_EVALUATED",
            note="Đối chiếu qua liên kết app.student.admission_id.",
        ),
    ]

    charts = [
        StatChart(
            chart_id="admissions_funnel",
            title="Phễu chuyển đổi tuyển sinh",
            chart_type="funnel",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission, app.student",
            availability_status="AVAILABLE" if tot_apps > 0 else "NO_DATA",
            items=[
                StatChartPoint(
                    key=s.step_key,
                    label=s.label,
                    value=s.count,
                    extra={
                        "unit": s.unit,
                        "conversion_from_prev_pct": s.conversion_from_prev_pct,
                    },
                )
                for s in funnel
            ],
        ),
        StatChart(
            chart_id="admissions_yearly_comparison",
            title="So sánh quy mô đăng ký, trúng tuyển & xác nhận qua các năm",
            chart_type="bar",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission, app.admission_year",
            availability_status="AVAILABLE" if by_year else "NO_DATA",
            series=[
                StatChartSeries(
                    series_key="applications",
                    label="Tổng hồ sơ",
                    unit="hồ sơ",
                    points=[
                        StatChartPoint(key=y.year_label, label=y.year_label, value=y.total_applications)
                        for y in by_year
                    ],
                ),
                StatChartSeries(
                    series_key="admitted",
                    label="Trúng tuyển",
                    unit="hồ sơ",
                    points=[
                        StatChartPoint(key=y.year_label, label=y.year_label, value=y.admitted_count)
                        for y in by_year
                    ],
                ),
                StatChartSeries(
                    series_key="confirmed",
                    label="Xác nhận nhập học",
                    unit="hồ sơ",
                    points=[
                        StatChartPoint(key=y.year_label, label=y.year_label, value=y.confirmed_count)
                        for y in by_year
                    ],
                ),
            ],
        ),
    ]

    return AdmissionsFunnelResponse(
        role_scope="ADMISSIONS_MANAGER",
        domain="admissions",
        data_freshness=freshness,
        availability_status="AVAILABLE" if tot_apps > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        funnel=funnel,
        by_year=by_year,
        unsupported=[
            UnsupportedNotice(
                feature_key="admission_quota",
                label="Tỷ lệ đạt chỉ tiêu tuyển sinh",
                reason="CSDL chưa có bảng lưu chỉ tiêu tuyển sinh chính thức theo ngành/năm.",
            )
        ],
    )


async def admissions_score_distribution(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AdmissionsStatsFilters,
) -> AdmissionsScoreDistributionResponse:
    """Score statistics strictly segregated per admission_method (never mixing 30-pt and 1200-pt scales)."""
    departments, dataset_id, namespace = await _resolve_admissions_scope(
        db, access, filters.dataset_id
    )
    if namespace is None:
        return _unpublished_response(AdmissionsScoreDistributionResponse)

    sub = _scoped_admissions_subquery(departments, dataset_id, namespace, filters)

    rows = list(
        (
            await db.execute(
                select(
                    sub.c.method_code,
                    sub.c.method_name,
                    sub.c.method_max_score,
                    func.count(sub.c.admission_id).label("total_applications"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_score.is_not(None))
                    .label("scored_applications"),
                    func.min(sub.c.admission_score).label("min_score"),
                    func.avg(sub.c.admission_score).label("avg_score"),
                    func.percentile_cont(0.5)
                    .within_group(sub.c.admission_score)
                    .filter(sub.c.admission_score.is_not(None))
                    .label("p50_score"),
                    func.percentile_cont(0.75)
                    .within_group(sub.c.admission_score)
                    .filter(sub.c.admission_score.is_not(None))
                    .label("p75_score"),
                    func.max(sub.c.admission_score).label("max_score_observed"),
                    func.avg(sub.c.admission_score)
                    .filter(sub.c.admission_status == "ACCEPTED")
                    .label("accepted_avg"),
                    func.avg(sub.c.admission_score)
                    .filter(sub.c.admission_status == "REJECTED")
                    .label("rejected_avg"),
                    func.max(sub.c.last_sync).label("last_sync"),
                )
                .where(sub.c.method_code.is_not(None))
                .group_by(sub.c.method_code, sub.c.method_name, sub.c.method_max_score)
                .order_by(func.count(sub.c.admission_id).desc())
            )
        ).mappings()
    )

    # Normalized score ratio bands (admission_score / method_max_score) for methods with max_score > 0
    ratio_expr = case(
        (
            and_(sub.c.method_max_score > 0, sub.c.admission_score.is_not(None)),
            sub.c.admission_score * 100.0 / sub.c.method_max_score,
        ),
        else_=None,
    )
    band_expr = case(
        (ratio_expr.is_(None), "NO_SCORE_SCALE"),
        (ratio_expr < 50, "<50%"),
        (ratio_expr < 65, "50-64%"),
        (ratio_expr < 80, "65-79%"),
        (ratio_expr < 90, "80-89%"),
        else_=">=90%",
    )
    hist_rows = {
        str(r["band"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(band_expr.label("band"), func.count().label("cnt"))
                .select_from(sub)
                .where(sub.c.method_max_score > 0, sub.c.admission_score.is_not(None))
                .group_by(band_expr)
            )
        ).mappings()
    }

    methods: list[MethodScoreStatsItem] = []
    freshness = None
    for r in rows:
        max_sc = float(r["method_max_score"] or 0)
        tot = int(r["total_applications"] or 0)
        scored = int(r["scored_applications"] or 0)
        if r.get("last_sync") and (freshness is None or r["last_sync"] > freshness):
            freshness = r["last_sync"]
        is_no_score_method = max_sc <= 0
        methods.append(
            MethodScoreStatsItem(
                method_code=str(r["method_code"]),
                method_name=str(r["method_name"] or r["method_code"]),
                max_score=max_sc,
                total_applications=tot,
                scored_applications=scored,
                missing_score_count=max(0, tot - scored),
                min_score=round(float(r["min_score"]), 2) if r["min_score"] is not None else None,
                avg_score=round(float(r["avg_score"]), 2) if r["avg_score"] is not None else None,
                p50_score=round(float(r["p50_score"]), 2) if r["p50_score"] is not None else None,
                p75_score=round(float(r["p75_score"]), 2) if r["p75_score"] is not None else None,
                max_score_observed=round(float(r["max_score_observed"]), 2)
                if r["max_score_observed"] is not None
                else None,
                accepted_avg_score=round(float(r["accepted_avg"]), 2)
                if r["accepted_avg"] is not None
                else None,
                rejected_avg_score=round(float(r["rejected_avg"]), 2)
                if r["rejected_avg"] is not None
                else None,
                availability_status=(
                    "NOT_EVALUATED" if is_no_score_method or scored == 0 else "AVAILABLE"
                ),
            )
        )

    total_scored = sum(m_item.scored_applications for m_item in methods)
    total_apps = sum(m_item.total_applications for m_item in methods)

    kpis = [
        StatKpiCard(
            key="methods_evaluated",
            label="Số phương thức đang có hồ sơ",
            value=len(methods) if methods else None,
            unit="method",
            unit_label="phương thức",
            availability_status="AVAILABLE" if methods else "NO_DATA",
        ),
        StatKpiCard(
            key="scored_applications",
            label="Hồ sơ đã có điểm xét tuyển",
            value=total_scored if total_apps > 0 else None,
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE" if total_apps > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="score_coverage_rate",
            label="Tỷ lệ hồ sơ có điểm",
            value=pct(total_scored, total_apps),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total_apps > 0 else "NOT_EVALUATED",
            note="Không cộng gộp điểm trung bình giữa các thang điểm khác nhau (ví dụ 30 và 1200).",
        ),
    ]

    charts = [
        StatChart(
            chart_id="normalized_score_histogram",
            title="Phân bố điểm xét tuyển quy đổi (% so với thang điểm tối đa từng phương thức)",
            chart_type="histogram",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission, app.admission_method",
            availability_status="AVAILABLE" if sum(hist_rows.values()) > 0 else "NO_DATA",
            items=[
                StatChartPoint(key=b, label=lbl, value=hist_rows.get(b, 0))
                for b, lbl in (
                    ("<50%", "< 50% thang điểm"),
                    ("50-64%", "50% - 64% thang điểm"),
                    ("65-79%", "65% - 79% thang điểm"),
                    ("80-89%", "80% - 89% thang điểm"),
                    (">=90%", "≥ 90% thang điểm"),
                )
            ],
        )
    ]

    return AdmissionsScoreDistributionResponse(
        role_scope="ADMISSIONS_MANAGER",
        domain="admissions",
        data_freshness=freshness,
        availability_status="AVAILABLE" if methods else "NO_DATA",
        kpis=kpis,
        charts=charts,
        methods=methods,
        note="Thống kê điểm được tách riêng theo từng phương thức xét tuyển để đảm bảo chính xác khi thang điểm khác nhau (THPT/HOCBA thang 30, ĐGNL thang 1200, XTT không xét điểm).",
    )


async def admissions_preferences_and_majors(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AdmissionsStatsFilters,
) -> AdmissionsPreferencesMajorsResponse:
    """Preference rank conversion (NV1 vs NV2 vs NV3+) and Major conversion performance."""
    departments, dataset_id, namespace = await _resolve_admissions_scope(
        db, access, filters.dataset_id
    )
    if namespace is None:
        return _unpublished_response(AdmissionsPreferencesMajorsResponse)

    sub = _scoped_admissions_subquery(departments, dataset_id, namespace, filters)

    pref_bucket = case(
        (sub.c.preference_rank == 1, "NV1"),
        (sub.c.preference_rank == 2, "NV2"),
        (sub.c.preference_rank == 3, "NV3"),
        else_="NV4+",
    )
    pref_rows = list(
        (
            await db.execute(
                select(
                    pref_bucket.label("bucket"),
                    func.count(sub.c.admission_id).label("applications"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_status == "ACCEPTED")
                    .label("admitted_count"),
                    func.count(sub.c.admission_id)
                    .filter(
                        sub.c.admission_status == "ACCEPTED",
                        sub.c.enrollment_status == "CONFIRMED",
                    )
                    .label("confirmed_count"),
                    func.max(sub.c.last_sync).label("last_sync"),
                )
                .group_by(pref_bucket)
                .order_by(pref_bucket.asc())
            )
        ).mappings()
    )

    by_preference: list[PreferenceRankStatItem] = []
    freshness = None
    for r in pref_rows:
        apps = int(r["applications"] or 0)
        adm = int(r["admitted_count"] or 0)
        conf = int(r["confirmed_count"] or 0)
        if r.get("last_sync") and (freshness is None or r["last_sync"] > freshness):
            freshness = r["last_sync"]
        by_preference.append(
            PreferenceRankStatItem(
                preference_bucket=str(r["bucket"]),
                applications=apps,
                admitted_count=adm,
                confirmed_count=conf,
                acceptance_rate_pct=pct(adm, apps),
                confirmation_rate_pct=pct(conf, adm),
            )
        )

    major_rows = list(
        (
            await db.execute(
                select(
                    sub.c.major_code,
                    sub.c.major_name,
                    func.count(sub.c.admission_id).label("applications"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_status.in_(("ACCEPTED", "REJECTED")))
                    .label("decided_count"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_status == "ACCEPTED")
                    .label("admitted_count"),
                    func.count(sub.c.admission_id)
                    .filter(
                        sub.c.admission_status == "ACCEPTED",
                        sub.c.enrollment_status == "CONFIRMED",
                    )
                    .label("confirmed_count"),
                )
                .group_by(sub.c.major_code, sub.c.major_name)
                .order_by(func.count(sub.c.admission_id).desc(), sub.c.major_name)
            )
        ).mappings()
    )
    by_major = [
        MajorConversionItem(
            major_code=str(r["major_code"]),
            major_name=str(r["major_name"] or r["major_code"]),
            applications=int(r["applications"] or 0),
            decided_count=int(r["decided_count"] or 0),
            admitted_count=int(r["admitted_count"] or 0),
            confirmed_count=int(r["confirmed_count"] or 0),
            acceptance_rate_pct=pct(int(r["admitted_count"] or 0), int(r["decided_count"] or 0)),
            confirmation_rate_pct=pct(
                int(r["confirmed_count"] or 0), int(r["admitted_count"] or 0)
            ),
        )
        for r in major_rows
    ]

    total_apps = sum(p.applications for p in by_preference)
    nv1 = next((p for p in by_preference if p.preference_bucket == "NV1"), None)

    kpis = [
        StatKpiCard(
            key="nv1_share_pct",
            label="Tỷ trọng nguyện vọng 1 (NV1)",
            value=pct(nv1.applications, total_apps) if nv1 else None,
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total_apps > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="nv1_confirmation_rate",
            label="Tỷ lệ xác nhận nhập học của NV1",
            value=nv1.confirmation_rate_pct if nv1 else None,
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if nv1 and nv1.admitted_count > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="active_majors_count",
            label="Số ngành có hồ sơ đăng ký",
            value=len(by_major) if by_major else None,
            unit="major",
            unit_label="ngành",
            availability_status="AVAILABLE" if by_major else "NO_DATA",
        ),
    ]

    charts = [
        StatChart(
            chart_id="conversion_by_preference_rank",
            title="Hồ sơ & tỷ lệ xác nhận theo thứ tự nguyện vọng",
            chart_type="bar",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission",
            availability_status="AVAILABLE" if by_preference else "NO_DATA",
            items=[
                StatChartPoint(
                    key=p.preference_bucket,
                    label=p.preference_bucket,
                    value=p.applications,
                    extra={
                        "admitted_count": p.admitted_count,
                        "confirmed_count": p.confirmed_count,
                        "confirmation_rate_pct": p.confirmation_rate_pct,
                    },
                )
                for p in by_preference
            ],
        ),
        StatChart(
            chart_id="major_conversion_ranking",
            title="Top ngành theo số hồ sơ và xác nhận nhập học",
            chart_type="stacked_bar",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission, app.major",
            availability_status="AVAILABLE" if by_major else "NO_DATA",
            items=[
                StatChartPoint(
                    key=m_it.major_code,
                    label=m_it.major_name,
                    value=m_it.applications,
                    extra={
                        "admitted_count": m_it.admitted_count,
                        "confirmed_count": m_it.confirmed_count,
                        "acceptance_rate_pct": m_it.acceptance_rate_pct,
                        "confirmation_rate_pct": m_it.confirmation_rate_pct,
                    },
                )
                for m_it in by_major[:15]
            ],
        ),
    ]

    return AdmissionsPreferencesMajorsResponse(
        role_scope="ADMISSIONS_MANAGER",
        domain="admissions",
        data_freshness=freshness,
        availability_status="AVAILABLE" if total_apps > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        by_preference=by_preference,
        by_major=by_major,
    )


async def admissions_geography_demographics(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AdmissionsStatsFilters,
) -> AdmissionsGeographyResponse:
    """Geographic distribution by province & top feeder high schools + gender breakdown."""
    departments, dataset_id, namespace = await _resolve_admissions_scope(
        db, access, filters.dataset_id
    )
    if namespace is None:
        return _unpublished_response(AdmissionsGeographyResponse)

    sub = _scoped_admissions_subquery(departments, dataset_id, namespace, filters)
    # Server-owned constants rendered inline: separate bind parameters in SELECT and
    # GROUP BY would make PostgreSQL treat them as different expressions.
    province_group = func.coalesce(
        func.nullif(func.trim(sub.c.province), literal_column("''")),
        literal_column(f"'{UNKNOWN_PROVINCE}'"),
    )

    prov_rows = list(
        (
            await db.execute(
                select(
                    province_group.label("province"),
                    func.count(func.distinct(sub.c.applicant_id)).label("unique_applicants"),
                    func.count(sub.c.admission_id).label("applications"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_status == "ACCEPTED")
                    .label("admitted_count"),
                    func.count(sub.c.admission_id)
                    .filter(
                        sub.c.admission_status == "ACCEPTED",
                        sub.c.enrollment_status == "CONFIRMED",
                    )
                    .label("confirmed_count"),
                    func.max(sub.c.last_sync).label("last_sync"),
                )
                .group_by(province_group)
                .order_by(func.count(func.distinct(sub.c.applicant_id)).desc())
                .limit(20)
            )
        ).mappings()
    )

    school_rows = list(
        (
            await db.execute(
                select(
                    func.trim(sub.c.high_school_name).label("high_school_name"),
                    func.min(sub.c.province).label("province"),
                    func.count(func.distinct(sub.c.applicant_id)).label("unique_applicants"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_status == "ACCEPTED")
                    .label("admitted_count"),
                    func.count(sub.c.admission_id)
                    .filter(
                        sub.c.admission_status == "ACCEPTED",
                        sub.c.enrollment_status == "CONFIRMED",
                    )
                    .label("confirmed_count"),
                )
                .where(sub.c.high_school_name.is_not(None), func.trim(sub.c.high_school_name) != "")
                .group_by(func.trim(sub.c.high_school_name))
                .order_by(func.count(func.distinct(sub.c.applicant_id)).desc())
                .limit(15)
            )
        ).mappings()
    )

    gender_sub = (
        select(
            sub.c.applicant_id,
            func.coalesce(func.nullif(func.trim(sub.c.gender), ""), "Chưa cập nhật").label("gender"),
        )
        .distinct()
        .subquery("distinct_applicant_gender")
    )
    gender_rows = list(
        (
            await db.execute(
                select(gender_sub.c.gender, func.count().label("cnt"))
                .select_from(gender_sub)
                .group_by(gender_sub.c.gender)
                .order_by(func.count().desc())
            )
        ).mappings()
    )

    freshness = max((r["last_sync"] for r in prov_rows if r.get("last_sync")), default=None)
    top_provinces = [
        ProvinceStatItem(
            province=str(r["province"]),
            unique_applicants=int(r["unique_applicants"] or 0),
            applications=int(r["applications"] or 0),
            admitted_count=int(r["admitted_count"] or 0),
            confirmed_count=int(r["confirmed_count"] or 0),
            confirmation_rate_pct=pct(
                int(r["confirmed_count"] or 0), int(r["admitted_count"] or 0)
            ),
        )
        for r in prov_rows
    ]
    top_high_schools = [
        HighSchoolStatItem(
            high_school_name=str(r["high_school_name"]),
            province=r["province"],
            unique_applicants=int(r["unique_applicants"] or 0),
            admitted_count=int(r["admitted_count"] or 0),
            confirmed_count=int(r["confirmed_count"] or 0),
        )
        for r in school_rows
    ]

    total_applicants = sum(int(g["cnt"] or 0) for g in gender_rows)
    distinct_provinces = int(
        (
            await db.execute(
                select(func.count(func.distinct(func.trim(sub.c.province))))
                .select_from(sub)
                .where(sub.c.province.is_not(None), func.trim(sub.c.province) != "")
            )
        ).scalar_one()
        or 0
    )

    missing_province = int(
        (
            await db.execute(
                select(func.count(func.distinct(sub.c.applicant_id)))
                .select_from(sub)
                .where(or_(sub.c.province.is_(None), func.trim(sub.c.province) == ""))
            )
        ).scalar_one()
        or 0
    )
    # The "not updated" bucket is a data gap, never the leading area.
    known_provinces = [p for p in top_provinces if p.province != UNKNOWN_PROVINCE]
    missing_note = f"{missing_province} thí sinh chưa cập nhật tỉnh/thành." if missing_province else None

    kpis = [
        StatKpiCard(
            key="provinces_covered",
            label="Số tỉnh / thành phố có thí sinh",
            value=distinct_provinces if total_applicants > 0 else None,
            unit="province",
            unit_label="tỉnh/thành",
            availability_status="AVAILABLE" if total_applicants > 0 else "NO_DATA",
            note=missing_note,
        ),
        StatKpiCard(
            key="top_province_applicants",
            label="Địa bàn dẫn đầu",
            value=known_provinces[0].unique_applicants if known_provinces else None,
            unit="applicant",
            unit_label="thí sinh",
            availability_status=(
                "AVAILABLE" if known_provinces else "NOT_EVALUATED" if total_applicants > 0 else "NO_DATA"
            ),
            note=(
                known_provinces[0].province
                if known_provinces
                else "Chưa có thí sinh nào cập nhật tỉnh/thành." if total_applicants > 0 else None
            ),
        ),
    ]

    charts = [
        StatChart(
            chart_id="applicants_by_province",
            title="Top tỉnh/thành phố theo số thí sinh",
            chart_type="bar",
            counting_unit="applicant",
            unit_label="thí sinh",
            data_source="app.applicant, app.admission",
            availability_status="AVAILABLE" if top_provinces else "NO_DATA",
            items=[
                StatChartPoint(
                    key=p.province,
                    label=p.province,
                    value=p.unique_applicants,
                    extra={
                        "confirmed_count": p.confirmed_count,
                        "confirmation_rate_pct": p.confirmation_rate_pct,
                    },
                )
                for p in top_provinces
            ],
        ),
        StatChart(
            chart_id="applicants_by_gender",
            title="Cơ cấu giới tính thí sinh",
            chart_type="donut",
            counting_unit="applicant",
            unit_label="thí sinh",
            data_source="app.applicant",
            availability_status="AVAILABLE" if gender_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(g["gender"]),
                    label=str(g["gender"]),
                    value=int(g["cnt"] or 0),
                    extra={"share_pct": pct(int(g["cnt"] or 0), total_applicants)},
                )
                for g in gender_rows
            ],
        ),
    ]

    return AdmissionsGeographyResponse(
        role_scope="ADMISSIONS_MANAGER",
        domain="admissions",
        data_freshness=freshness,
        availability_status="AVAILABLE" if total_applicants > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
        top_provinces=top_provinces,
        top_high_schools=top_high_schools,
    )


async def admissions_timeline_and_quality(
    db: AsyncSession,
    access: ManagerAccess,
    filters: AdmissionsStatsFilters,
) -> StatsEnvelope:
    """Dual timeline (application_date vs enrollment_date) and correction/quality supervision."""
    departments, dataset_id, namespace = await _resolve_admissions_scope(
        db, access, filters.dataset_id
    )
    if namespace is None:
        return _unpublished_response(StatsEnvelope)

    sub = _scoped_admissions_subquery(departments, dataset_id, namespace, filters)
    granularity = filters.granularity

    app_period = cast(func.date_trunc(granularity, sub.c.application_date), Date)
    enr_period = cast(func.date_trunc(granularity, sub.c.enrollment_date), Date)

    app_rows = list(
        (
            await db.execute(
                select(app_period.label("period"), func.count().label("cnt"))
                .select_from(sub)
                .where(sub.c.application_date.is_not(None))
                .group_by(app_period)
                .order_by(app_period.asc())
            )
        ).mappings()
    )
    enr_rows = list(
        (
            await db.execute(
                select(enr_period.label("period"), func.count().label("cnt"))
                .select_from(sub)
                .where(sub.c.enrollment_date.is_not(None), sub.c.enrollment_status == "CONFIRMED")
                .group_by(enr_period)
                .order_by(enr_period.asc())
            )
        ).mappings()
    )

    corr_rows = {
        str(r["status"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(CORRECTIONS.c.status, func.count().label("cnt"))
                .join(Dataset, Dataset.dataset_id == CORRECTIONS.c.dataset_id)
                .where(
                    Dataset.domain == "admissions",
                    Dataset.owner_department_id.in_(departments),
                    *(
                        (CORRECTIONS.c.dataset_id == dataset_id,)
                        if dataset_id is not None
                        else ()
                    ),
                )
                .group_by(CORRECTIONS.c.status)
            )
        ).mappings()
    }
    quality = await mgr_analytics.dataset_quality_supervision(
        db, access, domain="admissions", dataset_id=filters.dataset_id
    )
    open_issues = sum(d.open_issues for d in quality.items)
    verified_issues = sum(d.verified_issues for d in quality.items)

    kpis = [
        StatKpiCard(
            key="corrections_requested",
            label="Yêu cầu đính chính chờ xử lý",
            value=corr_rows.get("REQUESTED", 0),
            unit="correction",
            unit_label="yêu cầu",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="corrections_applied",
            label="Yêu cầu đính chính đã áp dụng",
            value=corr_rows.get("APPLIED", 0),
            unit="correction",
            unit_label="yêu cầu",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="open_quality_issues",
            label="Phiếu lỗi dữ liệu đang mở (PTS)",
            value=open_issues,
            unit="issue",
            unit_label="phiếu",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="verified_quality_issues",
            label="Phiếu lỗi đã xác minh (PTS)",
            value=verified_issues,
            unit="issue",
            unit_label="phiếu",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="admissions_dual_timeline",
            title="Diễn biến nhận hồ sơ vs xác nhận nhập học theo thời gian",
            chart_type="line",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission",
            availability_status="AVAILABLE" if (app_rows or enr_rows) else "NO_DATA",
            series=[
                StatChartSeries(
                    series_key="applications",
                    label="Hồ sơ đăng ký (application_date)",
                    unit="hồ sơ",
                    points=[
                        StatChartPoint(
                            key=r["period"].isoformat(),
                            label=r["period"].isoformat(),
                            value=int(r["cnt"] or 0),
                        )
                        for r in app_rows
                    ],
                ),
                StatChartSeries(
                    series_key="confirmations",
                    label="Xác nhận nhập học (enrollment_date)",
                    unit="hồ sơ",
                    points=[
                        StatChartPoint(
                            key=r["period"].isoformat(),
                            label=r["period"].isoformat(),
                            value=int(r["cnt"] or 0),
                        )
                        for r in enr_rows
                    ],
                ),
            ],
        )
    ]

    return StatsEnvelope(
        role_scope="ADMISSIONS_MANAGER",
        domain="admissions",
        availability_status="AVAILABLE" if (app_rows or enr_rows or quality.items) else "NO_DATA",
        kpis=kpis,
        charts=charts,
    )
