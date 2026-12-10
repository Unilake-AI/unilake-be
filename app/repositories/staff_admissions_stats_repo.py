"""Operational statistics queries for ADMISSIONS_STAFF (Nhân viên Tuyển sinh - PTS)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import Date, case, cast, func, literal, or_, select

from app.modules.admissions.models import CORRECTIONS, EVENTS
from app.modules.datasources.models import Dataset, SourceSystem
from app.modules.manager.analytics_schemas import ManagerDashboardFilters
from app.modules.staff.stats_schemas import (
    AdmissionsPendingUnitItem,
    RecentCorrectionItem,
    StaffAdmissionsBacklogResponse,
    StaffAdmissionsCorrectionsResponse,
    StaffAdmissionsStatsFilters,
)
from app.modules.users import models as m
from app.repositories import staff_business_repo as business
from app.shared.stats_contracts import (
    StatChart,
    StatChartPoint,
    StatKpiCard,
    StatsEnvelope,
    pct,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


async def _resolve_staff_admissions_namespace(
    db: AsyncSession,
    user: dict,
    departments: tuple[int, ...] | None,
    requested_dataset_id: int | None,
) -> tuple[int | None, str | None]:
    q = (
        select(func.min(Dataset.dataset_id).label("value"))
        .join(SourceSystem, SourceSystem.source_system_id == Dataset.source_system_id)
        .where(Dataset.domain == "admissions", Dataset.status == "ACTIVE", SourceSystem.is_active)
        .group_by(SourceSystem.source_system_id, SourceSystem.source_name)
        .order_by(SourceSystem.source_name, SourceSystem.source_system_id)
    )
    if departments is not None:
        q = q.where(Dataset.owner_department_id.in_(departments))
    sources = list((await db.execute(q)).scalars())
    dataset_id = requested_dataset_id or (sources[0] if sources else None)
    if dataset_id is None:
        return None, None
    namespace = await business.namespace_for(db, user, departments, dataset_id)
    return dataset_id, namespace


def _to_dash_filters(filters: StaffAdmissionsStatsFilters) -> ManagerDashboardFilters:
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


def _unpublished(cls, **extra):
    return cls(
        role_scope="ADMISSIONS_STAFF",
        domain="admissions",
        availability_status="UNPUBLISHED",
        note="Chưa có nguồn dữ liệu tuyển sinh đang hoạt động trong phạm vi phòng ban.",
        **extra,
    )


def _scoped_apps(
    departments: tuple[int, ...] | None,
    dataset_id: int,
    namespace: str,
    filters: StaffAdmissionsStatsFilters,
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
    return (
        adm_q.with_only_columns(
            m.Admission.admission_id.label("admission_id"),
            m.Admission.applicant_id.label("applicant_id"),
            m.Major.major_code.label("major_code"),
            m.Major.major_name.label("major_name"),
            m.AdmissionMethod.method_code.label("method_code"),
            m.AdmissionMethod.method_name.label("method_name"),
            m.AdmissionMethod.max_score.label("max_score"),
            m.Admission.admission_score.label("admission_score"),
            m.Admission.application_date.label("application_date"),
            func.upper(m.Admission.admission_status).label("admission_status"),
            func.upper(func.coalesce(m.Admission.enrollment_status, "")).label("enrollment_status"),
            (adm_sync if adm_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_adm_apps")
    )


async def admissions_staff_overview(
    db: AsyncSession,
    user: dict,
    departments: tuple[int, ...] | None,
    filters: StaffAdmissionsStatsFilters,
) -> StatsEnvelope:
    """Operational KPIs and status breakdown for Admissions Staff."""
    dataset_id, namespace = await _resolve_staff_admissions_namespace(
        db, user, departments, filters.dataset_id
    )
    if dataset_id is None or namespace is None:
        return _unpublished(StatsEnvelope)

    sub = _scoped_apps(departments, dataset_id, namespace, filters)
    agg = (
        await db.execute(
            select(
                func.count(sub.c.admission_id).label("total"),
                func.count(sub.c.admission_id)
                .filter(sub.c.admission_status.in_(("APPLIED", "WAITLISTED")))
                .label("pending_review"),
                func.count(sub.c.admission_id)
                .filter(
                    sub.c.admission_status == "ACCEPTED",
                    sub.c.enrollment_status == "PENDING",
                )
                .label("pending_confirm"),
                func.count(sub.c.admission_id)
                .filter(
                    sub.c.admission_status == "ACCEPTED",
                    sub.c.enrollment_status == "CONFIRMED",
                )
                .label("confirmed"),
                func.count(sub.c.admission_id)
                .filter(sub.c.max_score > 0, sub.c.admission_score.is_(None))
                .label("missing_score"),
                func.count(sub.c.admission_id)
                .filter(sub.c.application_date.is_(None))
                .label("missing_app_date"),
                func.max(sub.c.last_sync).label("last_sync"),
            ).select_from(sub)
        )
    ).mappings().one()

    open_corrections = int(
        (
            await db.execute(
                select(func.count())
                .select_from(CORRECTIONS)
                .where(CORRECTIONS.c.dataset_id == dataset_id, CORRECTIONS.c.status == "REQUESTED")
            )
        ).scalar_one()
        or 0
    )

    status_rows = list(
        (
            await db.execute(
                select(sub.c.admission_status, func.count().label("cnt"))
                .select_from(sub)
                .group_by(sub.c.admission_status)
                .order_by(func.count().desc())
            )
        ).mappings()
    )

    period_col = cast(func.date_trunc(filters.granularity, sub.c.application_date), Date)
    trend_rows = list(
        (
            await db.execute(
                select(period_col.label("period"), func.count().label("cnt"))
                .select_from(sub)
                .where(sub.c.application_date.is_not(None))
                .group_by(period_col)
                .order_by(period_col.asc())
                .limit(30)
            )
        ).mappings()
    )

    total = int(agg["total"] or 0)
    kpis = [
        StatKpiCard(
            key="total_applications",
            label="Tổng hồ sơ trong phạm vi",
            value=total if total > 0 else None,
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="pending_review_applications",
            label="Hồ sơ chờ xét duyệt (Applied / Waitlisted)",
            value=int(agg["pending_review"] or 0),
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="pending_confirmation_applications",
            label="Trúng tuyển chờ xác nhận nhập học",
            value=int(agg["pending_confirm"] or 0),
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="missing_score_applications",
            label="Hồ sơ thiếu điểm (phương thức có thang điểm)",
            value=int(agg["missing_score"] or 0),
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="open_corrections",
            label="Yêu cầu đính chính đang chờ",
            value=open_corrections,
            unit="correction",
            unit_label="yêu cầu",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="applications_by_status",
            title="Phân bố hồ sơ theo trạng thái xét tuyển",
            chart_type="donut",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission",
            availability_status="AVAILABLE" if status_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["admission_status"]),
                    label=str(r["admission_status"]),
                    value=int(r["cnt"] or 0),
                )
                for r in status_rows
            ],
        ),
        StatChart(
            chart_id="application_intake_trend",
            title="Lượng hồ sơ tiếp nhận theo thời gian",
            chart_type="line",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission",
            availability_status="AVAILABLE" if trend_rows else "NO_DATA",
            items=[
                StatChartPoint(
                    key=r["period"].isoformat(),
                    label=r["period"].isoformat(),
                    value=int(r["cnt"] or 0),
                )
                for r in trend_rows
            ],
        ),
    ]

    return StatsEnvelope(
        role_scope="ADMISSIONS_STAFF",
        domain="admissions",
        data_freshness=agg.get("last_sync"),
        availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
    )


async def admissions_staff_pending_backlog(
    db: AsyncSession,
    user: dict,
    departments: tuple[int, ...] | None,
    filters: StaffAdmissionsStatsFilters,
) -> StaffAdmissionsBacklogResponse:
    """Pending review & confirmation backlog by major/method + aging buckets."""
    dataset_id, namespace = await _resolve_staff_admissions_namespace(
        db, user, departments, filters.dataset_id
    )
    if dataset_id is None or namespace is None:
        return _unpublished(StaffAdmissionsBacklogResponse)

    sub = _scoped_apps(departments, dataset_id, namespace, filters)
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()

    rows = list(
        (
            await db.execute(
                select(
                    sub.c.major_code,
                    sub.c.major_name,
                    sub.c.method_code,
                    func.coalesce(sub.c.method_name, "Chưa xác định").label("method_name"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.admission_status.in_(("APPLIED", "WAITLISTED")))
                    .label("pending_review"),
                    func.count(sub.c.admission_id)
                    .filter(
                        sub.c.admission_status == "ACCEPTED",
                        sub.c.enrollment_status.in_(("PENDING", "")),
                    )
                    .label("pending_confirm"),
                    func.count(sub.c.admission_id)
                    .filter(sub.c.max_score > 0, sub.c.admission_score.is_(None))
                    .label("missing_score"),
                    func.max(sub.c.last_sync).label("last_sync"),
                )
                .group_by(sub.c.major_code, sub.c.major_name, sub.c.method_code, sub.c.method_name)
                .having(
                    or_(
                        func.count(sub.c.admission_id).filter(
                            sub.c.admission_status.in_(("APPLIED", "WAITLISTED"))
                        )
                        > 0,
                        func.count(sub.c.admission_id).filter(
                            sub.c.admission_status == "ACCEPTED",
                            sub.c.enrollment_status.in_(("PENDING", "")),
                        )
                        > 0,
                        func.count(sub.c.admission_id).filter(
                            sub.c.max_score > 0, sub.c.admission_score.is_(None)
                        )
                        > 0,
                    )
                )
                .order_by(
                    (
                        func.count(sub.c.admission_id).filter(
                            sub.c.admission_status.in_(("APPLIED", "WAITLISTED"))
                        )
                        + func.count(sub.c.admission_id).filter(
                            sub.c.admission_status == "ACCEPTED",
                            sub.c.enrollment_status.in_(("PENDING", "")),
                        )
                    ).desc()
                )
                .limit(25)
            )
        ).mappings()
    )

    age_days = literal(today) - sub.c.application_date
    age_bucket = case(
        (sub.c.application_date.is_(None), "NO_DATE"),
        (age_days <= 7, "0_7D"),
        (age_days <= 14, "8_14D"),
        (age_days <= 30, "15_30D"),
        else_="OVER_30D",
    )
    aging_rows = {
        str(r["bucket"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(age_bucket.label("bucket"), func.count().label("cnt"))
                .select_from(sub)
                .where(sub.c.admission_status.in_(("APPLIED", "WAITLISTED")))
                .group_by(age_bucket)
            )
        ).mappings()
    }

    backlog_items = [
        AdmissionsPendingUnitItem(
            major_code=str(r["major_code"]),
            major_name=str(r["major_name"]),
            method_code=r["method_code"],
            method_name=str(r["method_name"]),
            pending_review_count=int(r["pending_review"] or 0),
            pending_confirmation_count=int(r["pending_confirm"] or 0),
            missing_score_count=int(r["missing_score"] or 0),
        )
        for r in rows
    ]
    tot_pending_review = sum(i.pending_review_count for i in backlog_items)
    tot_pending_confirm = sum(i.pending_confirmation_count for i in backlog_items)
    freshness = max((r["last_sync"] for r in rows if r.get("last_sync")), default=None)

    kpis = [
        StatKpiCard(
            key="pending_review_total",
            label="Tổng hồ sơ chờ xét tuyển",
            value=tot_pending_review,
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="pending_confirmation_total",
            label="Tổng trúng tuyển chờ xác nhận",
            value=tot_pending_confirm,
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="aging_over_30d",
            label="Hồ sơ chờ xét quá 30 ngày",
            value=aging_rows.get("OVER_30D", 0),
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="pending_review_aging",
            title="Tuổi tồn đọng hồ sơ chờ xét tuyển",
            chart_type="bar",
            counting_unit="application",
            unit_label="hồ sơ",
            data_source="app.admission",
            availability_status="AVAILABLE" if sum(aging_rows.values()) > 0 else "NO_DATA",
            items=[
                StatChartPoint(key=b, label=lbl, value=aging_rows.get(b, 0))
                for b, lbl in (
                    ("0_7D", "0-7 ngày"),
                    ("8_14D", "8-14 ngày"),
                    ("15_30D", "15-30 ngày"),
                    ("OVER_30D", "Trên 30 ngày"),
                    ("NO_DATE", "Thiếu ngày nộp"),
                )
            ],
        )
    ]

    return StaffAdmissionsBacklogResponse(
        role_scope="ADMISSIONS_STAFF",
        domain="admissions",
        data_freshness=freshness,
        availability_status="AVAILABLE",
        kpis=kpis,
        charts=charts,
        backlog_items=backlog_items,
    )


async def admissions_staff_corrections_and_audit(
    db: AsyncSession,
    user: dict,
    departments: tuple[int, ...] | None,
    filters: StaffAdmissionsStatsFilters,
) -> StaffAdmissionsCorrectionsResponse:
    """Correction requests (app.admission_correction) and audit events (app.admission_event)."""
    dataset_id, namespace = await _resolve_staff_admissions_namespace(
        db, user, departments, filters.dataset_id
    )
    if dataset_id is None or namespace is None:
        return _unpublished(StaffAdmissionsCorrectionsResponse)

    corr_by_status = {
        str(r["status"]): int(r["cnt"] or 0)
        for r in (
            await db.execute(
                select(CORRECTIONS.c.status, func.count().label("cnt"))
                .where(CORRECTIONS.c.dataset_id == dataset_id)
                .group_by(CORRECTIONS.c.status)
            )
        ).mappings()
    }
    corr_by_op = list(
        (
            await db.execute(
                select(CORRECTIONS.c.operation, func.count().label("cnt"))
                .where(CORRECTIONS.c.dataset_id == dataset_id)
                .group_by(CORRECTIONS.c.operation)
                .order_by(func.count().desc())
            )
        ).mappings()
    )
    recent_rows = list(
        (
            await db.execute(
                select(
                    CORRECTIONS.c.correction_id,
                    CORRECTIONS.c.dataset_id,
                    CORRECTIONS.c.operation,
                    CORRECTIONS.c.status,
                    CORRECTIONS.c.created_at,
                )
                .where(CORRECTIONS.c.dataset_id == dataset_id)
                .order_by(CORRECTIONS.c.created_at.desc())
                .limit(15)
            )
        ).mappings()
    )

    event_count = int(
        (
            await db.execute(
                select(func.count()).select_from(EVENTS).where(EVENTS.c.dataset_id == dataset_id)
            )
        ).scalar_one()
        or 0
    )

    total_corr = sum(corr_by_status.values())
    kpis = [
        StatKpiCard(
            key="total_corrections",
            label="Tổng yêu cầu đính chính",
            value=total_corr,
            unit="correction",
            unit_label="yêu cầu",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="requested_corrections",
            label="Đang chờ áp dụng (REQUESTED)",
            value=corr_by_status.get("REQUESTED", 0),
            unit="correction",
            unit_label="yêu cầu",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="applied_corrections",
            label="Đã áp dụng (APPLIED)",
            value=corr_by_status.get("APPLIED", 0),
            unit="correction",
            unit_label="yêu cầu",
            availability_status="AVAILABLE",
        ),
        StatKpiCard(
            key="audit_events_count",
            label="Tổng sự kiện kiểm toán hồ sơ (Events)",
            value=event_count,
            unit="event",
            unit_label="sự kiện",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="corrections_by_operation",
            title="Phân loại yêu cầu đính chính theo nghiệp vụ",
            chart_type="bar",
            counting_unit="correction",
            unit_label="yêu cầu",
            data_source="app.admission_correction",
            availability_status="AVAILABLE" if corr_by_op else "NO_DATA",
            items=[
                StatChartPoint(
                    key=str(r["operation"]),
                    label=str(r["operation"]),
                    value=int(r["cnt"] or 0),
                )
                for r in corr_by_op
            ],
        )
    ]

    return StaffAdmissionsCorrectionsResponse(
        role_scope="ADMISSIONS_STAFF",
        domain="admissions",
        availability_status="AVAILABLE",
        kpis=kpis,
        charts=charts,
        recent_corrections=[
            RecentCorrectionItem(
                correction_id=str(r["correction_id"]),
                dataset_id=int(r["dataset_id"]),
                operation=str(r["operation"]),
                status=str(r["status"]),
                created_at=r["created_at"],
            )
            for r in recent_rows
        ],
    )


async def admissions_staff_applicant_data_quality(
    db: AsyncSession,
    user: dict,
    departments: tuple[int, ...] | None,
    filters: StaffAdmissionsStatsFilters,
) -> StatsEnvelope:
    """Applicant profile completeness & invalid score checks for Admissions Staff."""
    dataset_id, namespace = await _resolve_staff_admissions_namespace(
        db, user, departments, filters.dataset_id
    )
    if dataset_id is None or namespace is None:
        return _unpublished(StatsEnvelope)

    dash_filters = _to_dash_filters(filters)
    app_q, app_tbl, _, _ = business.stats_query_for(
        "admissions", "applicants", departments, namespace, dataset_id=dataset_id, staff_output=True
    )
    app_q = business.apply_business_filters(
        app_q, "admissions", "applicants", departments, dash_filters, subset=False
    )
    app_q = business.filter_applicants(app_q, departments, namespace, dash_filters)
    app_sync = business.last_sync(app_tbl, departments, "admissions")

    def _blank(col):
        return or_(col.is_(None), func.trim(col) == "")

    app_sub = (
        app_q.with_only_columns(
            m.Applicant.applicant_id.label("applicant_id"),
            _blank(m.Applicant.national_id).label("missing_nid"),
            m.Applicant.date_of_birth.is_(None).label("missing_dob"),
            _blank(m.Applicant.phone).label("missing_phone"),
            _blank(m.Applicant.email).label("missing_email"),
            _blank(m.Applicant.high_school_name).label("missing_school"),
            _blank(m.Applicant.province).label("missing_province"),
            (app_sync if app_sync is not None else literal(None)).label("last_sync"),
            maintain_column_froms=True,
        )
        .distinct()
        .subquery("staff_adm_app_quality")
    )

    comp = (
        await db.execute(
            select(
                func.count(app_sub.c.applicant_id).label("total"),
                func.count(app_sub.c.applicant_id).filter(app_sub.c.missing_nid).label("missing_nid"),
                func.count(app_sub.c.applicant_id).filter(app_sub.c.missing_dob).label("missing_dob"),
                func.count(app_sub.c.applicant_id)
                .filter(app_sub.c.missing_phone)
                .label("missing_phone"),
                func.count(app_sub.c.applicant_id)
                .filter(app_sub.c.missing_email)
                .label("missing_email"),
                func.count(app_sub.c.applicant_id)
                .filter(app_sub.c.missing_school)
                .label("missing_school"),
                func.count(app_sub.c.applicant_id)
                .filter(app_sub.c.missing_province)
                .label("missing_province"),
                func.count(app_sub.c.applicant_id)
                .filter(
                    ~or_(
                        app_sub.c.missing_nid,
                        app_sub.c.missing_dob,
                        app_sub.c.missing_phone,
                        app_sub.c.missing_email,
                        app_sub.c.missing_school,
                        app_sub.c.missing_province,
                    )
                )
                .label("complete"),
                func.max(app_sub.c.last_sync).label("last_sync"),
            ).select_from(app_sub)
        )
    ).mappings().one()

    # Check out-of-range admission scores (> max_score when max_score > 0)
    adm_sub = _scoped_apps(departments, dataset_id, namespace, filters)
    out_of_range = int(
        (
            await db.execute(
                select(func.count())
                .select_from(adm_sub)
                .where(
                    adm_sub.c.max_score > 0,
                    adm_sub.c.admission_score.is_not(None),
                    or_(
                        adm_sub.c.admission_score < 0,
                        adm_sub.c.admission_score > adm_sub.c.max_score,
                    ),
                )
            )
        ).scalar_one()
        or 0
    )

    total = int(comp["total"] or 0)
    complete = int(comp["complete"] or 0)

    kpis = [
        StatKpiCard(
            key="total_applicants",
            label="Tổng thí sinh được kiểm tra",
            value=total if total > 0 else None,
            unit="applicant",
            unit_label="thí sinh",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        ),
        StatKpiCard(
            key="applicant_profile_completeness_rate",
            label="Tỷ lệ thí sinh đủ 6 trường hồ sơ chính",
            value=pct(complete, total),
            unit="percentage",
            unit_label="%",
            availability_status="AVAILABLE" if total > 0 else "NOT_EVALUATED",
        ),
        StatKpiCard(
            key="out_of_range_scores",
            label="Hồ sơ có điểm vượt thang / âm",
            value=out_of_range,
            unit="application",
            unit_label="hồ sơ",
            availability_status="AVAILABLE",
        ),
    ]

    charts = [
        StatChart(
            chart_id="applicant_missing_fields",
            title="Hồ sơ thí sinh thiếu thông tin theo trường dữ liệu",
            chart_type="bar",
            counting_unit="applicant",
            unit_label="thí sinh",
            data_source="app.applicant",
            availability_status="AVAILABLE" if total > 0 else "NO_DATA",
            items=[
                StatChartPoint(key="national_id", label="Thiếu CCCD", value=int(comp["missing_nid"] or 0)),
                StatChartPoint(key="date_of_birth", label="Thiếu Ngày sinh", value=int(comp["missing_dob"] or 0)),
                StatChartPoint(key="phone", label="Thiếu SĐT", value=int(comp["missing_phone"] or 0)),
                StatChartPoint(key="email", label="Thiếu Email", value=int(comp["missing_email"] or 0)),
                StatChartPoint(key="high_school_name", label="Thiếu Trường THPT", value=int(comp["missing_school"] or 0)),
                StatChartPoint(key="province", label="Thiếu Tỉnh/TP", value=int(comp["missing_province"] or 0)),
            ],
        )
    ]

    return StatsEnvelope(
        role_scope="ADMISSIONS_STAFF",
        domain="admissions",
        data_freshness=comp.get("last_sync"),
        availability_status="AVAILABLE" if total > 0 else "NO_DATA",
        kpis=kpis,
        charts=charts,
    )
