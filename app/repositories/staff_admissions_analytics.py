"""Aggregate the authorized, unpaginated Staff application projection."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import Date, case, cast, func, select, tuple_

from app.repositories.staff_business_repo import SUBSETS

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql import Select


RESULT_COUNTS = {
    "finalized_count": "decided",
    "admitted_count": "accepted",
    "rejected_count": "rejected",
    "pending_result_count": "pending-result",
    "confirmed_count": "confirmed",
}
ALL_COUNTS = {
    **RESULT_COUNTS,
    "pending_confirmation_count": "pending-confirmation",
    "declined_count": "declined",
}


def aggregation_query(applications: Select, granularity: str):
    columns = applications.selected_columns
    known_method = func.nullif(func.btrim(columns.method_code), "").is_not(None)
    # A primary-key-backed row contributes once, regardless of lineage matches.
    rows = (
        applications.with_only_columns(
            columns.admission_id,
            columns.applicant_id,
            columns.major_code,
            columns.major_name,
            columns.last_sync,
            case((known_method, columns.method_code)).label("method_code"),
            case((known_method, columns.method_name)).label("method_name"),
            cast(func.date_trunc(granularity, columns.application_date), Date).label(
                "period_start"
            ),
            *(
                SUBSETS["applications"][subset]().label(field)
                for field, subset in ALL_COUNTS.items()
            ),
        )
        .distinct()
        .subquery("authorized_admissions")
    )
    c = rows.c
    return select(
        func.grouping(c.major_code, c.method_code, c.period_start).label("group_kind"),
        c.major_code,
        c.major_name,
        c.method_code,
        c.method_name,
        c.period_start,
        func.count().label("application_count"),
        *(func.count().filter(c[field]).label(field) for field in ALL_COUNTS),
        func.count(func.distinct(c.applicant_id))
        .filter(c.confirmed_count)
        .label("confirmed_applicant_count"),
        func.max(c.last_sync).label("last_sync"),
    ).group_by(
        func.grouping_sets(
            tuple_(c.major_code, c.major_name),
            tuple_(c.method_code, c.method_name),
            tuple_(c.period_start),
            tuple_(),
        )
    )


def period_end(start, granularity):
    if granularity == "month":
        following_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return following_month - timedelta(days=1)
    return start + timedelta(days=6 if granularity == "week" else 0)


def empty_analytics(granularity):
    return {
        "unit": "application",
        "application_count": 0,
        "confirmed_applicant_count": 0,
        "confirmed_applicant_unit": "applicant",
        "unknown_method_count": 0,
        "by_major": [],
        "by_method": [],
        "registration_trend": {
            "granularity": granularity,
            "missing_application_date_count": 0,
            "points": [],
        },
    }


async def aggregate(db: AsyncSession, applications: Select, granularity: str):
    grouped = (await db.execute(aggregation_query(applications, granularity))).mappings().all()
    total = next(row for row in grouped if row["group_kind"] == 7)
    payload = empty_analytics(granularity)
    payload["application_count"] = total["application_count"]
    payload["confirmed_applicant_count"] = total["confirmed_applicant_count"]
    for row in grouped:
        kind = row["group_kind"]
        count = row["application_count"]
        if kind == 3:
            payload["by_major"].append(
                {
                    field: row[field]
                    for field in ("major_code", "major_name", "application_count", *RESULT_COUNTS)
                }
            )
        elif kind == 5:
            if row["method_code"] is None:
                payload["unknown_method_count"] = count
            payload["by_method"].append(
                {
                    "method_code": row["method_code"],
                    "method_name": row["method_name"]
                    or row["method_code"]
                    or "Chưa xác định phương thức",
                    "application_count": count,
                    "share_pct": float(round(Decimal(count * 100) / total["application_count"], 2))
                    if total["application_count"]
                    else None,
                }
            )
        elif kind == 6:
            start = row["period_start"]
            if start is None:
                payload["registration_trend"]["missing_application_date_count"] = count
            else:
                payload["registration_trend"]["points"].append(
                    {
                        "period_start": start,
                        "period_end": period_end(start, granularity),
                        "application_count": count,
                    }
                )
    payload["by_major"].sort(
        key=lambda row: (-row["application_count"], row["major_name"], row["major_code"])
    )
    payload["by_method"].sort(
        key=lambda row: (-row["application_count"], row["method_name"], row["method_code"] or "")
    )
    payload["registration_trend"]["points"].sort(key=lambda row: row["period_start"])
    return payload, total
