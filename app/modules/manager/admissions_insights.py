"""Tính số liệu chi tiết tuyển sinh từ danh sách hồ sơ đã được lọc theo phạm vi phòng ban.

Hàm thuần (không truy cập DB) để dễ kiểm thử. Mỗi dòng đầu vào là một hồ sơ, có các khóa:
admission_id, applicant_id, year_label, major_code, major_name, method_code, method_name,
max_score (thang điểm của phương thức), preference_rank, application_date, admission_score,
admission_status, enrollment_status, enrollment_date, full_name, province, last_sync.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from app.modules.manager.analytics_schemas import (
    AdmissionCaseItem,
    AdmissionInsights,
    AdmissionInsightTotals,
    AdmissionMajorInsight,
    AdmissionMajorYear,
    AdmissionMethodInsight,
    AdmissionMethodScores,
    AdmissionMethodShare,
    AdmissionProvinceCount,
    AdmissionScoreBin,
    AdmissionSeasonPoint,
    AdmissionSeasonSeries,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import date

Row = dict[str, Any]

PENDING = {"APPLIED", "WAITLISTED"}
DECLINED = {"DECLINED", "WITHDRAWN"}
CASE_LIMIT = 100
PROVINCE_LIMIT = 10


def _status(row: Row) -> str:
    return str(row.get("admission_status") or "").upper()


def _enrollment(row: Row) -> str:
    return str(row.get("enrollment_status") or "").upper()


def is_admitted(row: Row) -> bool:
    return _status(row) == "ACCEPTED"


def is_confirmed(row: Row) -> bool:
    return is_admitted(row) and _enrollment(row) == "CONFIRMED"


def is_declined(row: Row) -> bool:
    return is_admitted(row) and _enrollment(row) in DECLINED


def is_awaiting(row: Row) -> bool:
    return is_admitted(row) and not is_confirmed(row) and not is_declined(row)


def totals(rows: Iterable[Row]) -> AdmissionInsightTotals:
    rows = list(rows)
    return AdmissionInsightTotals(
        applications=len(rows),
        applicants=len({r["applicant_id"] for r in rows if r.get("applicant_id") is not None}),
        first_choice=sum(1 for r in rows if r.get("preference_rank") == 1),
        decided=sum(1 for r in rows if _status(r) in {"ACCEPTED", "REJECTED"}),
        admitted=sum(1 for r in rows if is_admitted(r)),
        rejected=sum(1 for r in rows if _status(r) == "REJECTED"),
        pending=sum(1 for r in rows if _status(r) in PENDING),
        confirmed=sum(1 for r in rows if is_confirmed(r)),
        declined=sum(1 for r in rows if is_declined(r)),
        awaiting=sum(1 for r in rows if is_awaiting(r)),
    )


def _score(row: Row) -> float | None:
    value = row.get("admission_score")
    return None if value is None else float(value)


def _min_admitted_score(rows: Iterable[Row]) -> float | None:
    scores = [s for r in rows if is_admitted(r) and (s := _score(r)) is not None]
    return min(scores) if scores else None


def _rate(part: int, whole: int) -> float | None:
    return round(part * 100 / whole, 1) if whole else None


def year_order(rows: Iterable[Row]) -> list[str]:
    """Các năm, cũ trước mới sau, theo ngày nộp hồ sơ sớm nhất (năm chưa có ngày xếp sau)."""
    first: dict[str, date | None] = {}
    for row in rows:
        label = row.get("year_label")
        if not label:
            continue
        applied = row.get("application_date")
        current = first.get(label)
        if label not in first or (applied and (current is None or applied < current)):
            first[label] = applied
    return sorted(first, key=lambda y: (first[y] is None, first[y] or "", y))


def _confirmation_series(label: str, rows: list[Row]) -> AdmissionSeasonSeries:
    dated = sorted(
        r["enrollment_date"] for r in rows if is_confirmed(r) and r.get("enrollment_date")
    )
    points: list[AdmissionSeasonPoint] = []
    for index, day in enumerate(dated, start=1):
        if points and points[-1].applied_on == day:
            points[-1] = AdmissionSeasonPoint(day=points[-1].day, applied_on=day, cumulative=index)
        else:
            points.append(
                AdmissionSeasonPoint(day=(day - dated[0]).days, applied_on=day, cumulative=index)
            )
    return AdmissionSeasonSeries(year_label=label, points=points)


def _case(row: Row, today: date) -> AdmissionCaseItem:
    applied = row.get("application_date")
    return AdmissionCaseItem(
        admission_id=int(row["admission_id"]),
        full_name=row.get("full_name"),
        major_name=row.get("major_name"),
        method_name=row.get("method_name"),
        application_date=applied,
        admission_score=_score(row),
        days_waiting=(today - applied).days if applied else None,
    )


def bin_width(scale: float) -> float:
    """Độ rộng khoảng điểm theo thang: thang 10 -> 0,5; thang 30 -> 1; thang 100 -> 5;
    thang 1200 -> 50. Giữ khoảng 20-30 khoảng trên toàn thang."""
    for limit, width in ((10, 0.5), (40, 1), (150, 5), (600, 25)):
        if scale <= limit:
            return width
    return 50


def _method_scores(code: str, name: str, rows: list[Row]) -> AdmissionMethodScores:
    scored = [(r, s) for r in rows if (s := _score(r)) is not None]
    declared = next(
        (float(r["max_score"]) for r in rows if r.get("max_score") not in (None, 0)), None
    )
    # Thiếu thang khai báo thì suy từ điểm cao nhất đã có.
    width = bin_width(declared or max((s for _, s in scored), default=30.0))
    bins: dict[int, AdmissionScoreBin] = {}
    for row, value in scored:
        index = math.floor(value / width + 1e-9)
        if declared and value >= declared:
            # Điểm tối đa (30/30) thuộc khoảng cuối của thang, không mở thêm khoảng vượt thang.
            index = math.ceil(declared / width - 1e-9) - 1
        item = bins.setdefault(index, _bin(index, width))
        if is_admitted(row):
            item.admitted += 1
            item.confirmed += is_confirmed(row)
            item.declined += is_declined(row)
        else:
            item.rejected += 1
    if bins:
        # Lấp khoảng trống để trục điểm liên tục.
        for index in range(min(bins), max(bins) + 1):
            bins.setdefault(index, _bin(index, width))
    return AdmissionMethodScores(
        method_code=code,
        method_name=name,
        max_score=declared,
        bin_width=width,
        decided=len(rows),
        admitted=sum(1 for r in rows if is_admitted(r)),
        min_admitted_score=_min_admitted_score(rows),
        score_missing=len(rows) - len(scored),
        bins=[bins[k] for k in sorted(bins)],
    )


def _bin(index: int, width: float) -> AdmissionScoreBin:
    return AdmissionScoreBin(
        score_from=round(index * width, 2), score_to=round((index + 1) * width, 2)
    )


def build_insights(
    rows: list[Row], requested_year: str | None, today: date, compare_year: str | None = None
) -> AdmissionInsights:
    # Một hồ sơ có thể lặp lại do nhiều dòng lineage: giữ mỗi admission_id một lần.
    unique = list({row["admission_id"]: row for row in rows}.values())
    years = year_order(unique)
    selected = requested_year if requested_year in years else (years[-1] if years else None)
    index = years.index(selected) if selected in years else -1
    # Năm so sánh: năm người xem chọn, mặc định là năm liền trước năm đang xem.
    if compare_year in years and compare_year != selected:
        previous = compare_year
    else:
        previous = years[index - 1] if index > 0 else None
    current = [r for r in unique if r.get("year_label") == selected]
    before = [r for r in unique if r.get("year_label") == previous] if previous else []
    # Năm đang xem có thể chưa hết mùa: so số hồ sơ với cùng kỳ năm trước.
    until = max((r["application_date"] for r in current if r.get("application_date")), default=None)
    same_period = [
        r
        for r in before
        if until is None
        or (
            r.get("application_date")
            and (r["application_date"].month, r["application_date"].day) <= (until.month, until.day)
        )
    ]

    by_major: dict[str, list[Row]] = defaultdict(list)
    names: dict[str, str] = {}
    for row in current:
        code = row.get("major_code") or "—"
        by_major[code].append(row)
        names[code] = row.get("major_name") or code
    before_major: dict[str, list[Row]] = defaultdict(list)
    for row in before:
        before_major[row.get("major_code") or "—"].append(row)
    same_major: dict[str, int] = defaultdict(int)
    for row in same_period:
        same_major[row.get("major_code") or "—"] += 1

    majors = []
    for code, items in by_major.items():
        old = before_major.get(code, [])
        old_totals = totals(old)
        majors.append(
            AdmissionMajorInsight(
                major_code=code,
                major_name=names[code],
                **totals(items).model_dump(),
                previous_applications=same_major.get(code, 0) if previous else None,
                min_admitted_score=_min_admitted_score(items),
                previous_min_admitted_score=_min_admitted_score(old),
                previous_confirmation_rate=_rate(old_totals.confirmed, old_totals.admitted),
            )
        )
    majors.sort(key=lambda m: (-m.applications, m.major_name))

    method_rows: dict[str, list[Row]] = defaultdict(list)
    method_names: dict[str, str] = {}
    shares: dict[tuple[str, str], int] = defaultdict(int)
    for row in current:
        method = row.get("method_code") or "—"
        method_rows[method].append(row)
        method_names[method] = row.get("method_name") or "Chưa rõ phương thức"
        shares[(row.get("major_code") or "—", method)] += 1
    methods = sorted(
        (
            AdmissionMethodInsight(
                method_code=code,
                method_name=method_names[code],
                applications=(t := totals(items)).applications,
                decided=t.decided,
                admitted=t.admitted,
            )
            for code, items in method_rows.items()
        ),
        key=lambda m: -m.applications,
    )

    applicant_province: dict[Any, str | None] = {}
    for row in current:
        applicant_province[row.get("applicant_id")] = (row.get("province") or "").strip() or None
    province_counts: dict[str, int] = defaultdict(int)
    for province in applicant_province.values():
        if province:
            province_counts[province] += 1
    provinces = [
        AdmissionProvinceCount(province=name, applicants=count)
        for name, count in sorted(province_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ][:PROVINCE_LIMIT]

    decided = [r for r in current if _status(r) in {"ACCEPTED", "REJECTED"}]
    decided_by_method: dict[str, list[Row]] = defaultdict(list)
    for row in decided:
        decided_by_method[row.get("method_code") or "—"].append(row)
    score_methods = sorted(
        (
            _method_scores(code, method_names.get(code) or "Chưa rõ phương thức", items)
            for code, items in decided_by_method.items()
        ),
        key=lambda m: (-m.decided, m.method_name),
    )

    pending = sorted(
        (r for r in current if _status(r) in PENDING),
        key=lambda r: (r.get("application_date") is None, r.get("application_date")),
    )
    awaiting = sorted(
        (r for r in current if is_awaiting(r)),
        key=lambda r: (-(_score(r) or 0), r.get("full_name") or ""),
    )
    freshness = max((r["last_sync"] for r in unique if r.get("last_sync")), default=None)

    per_year: dict[tuple[str, str], AdmissionMajorYear] = {}
    for row in unique:
        label = row.get("year_label")
        if not label or not is_admitted(row):
            continue
        code = row.get("major_code") or "—"
        item = per_year.setdefault(
            (label, code),
            AdmissionMajorYear(
                year_label=label, major_code=code, major_name=row.get("major_name") or code
            ),
        )
        item.admitted += 1
        item.confirmed += is_confirmed(row)
        item.declined += is_declined(row)
    order = {label: i for i, label in enumerate(years)}

    return AdmissionInsights(
        selected_year=selected,
        previous_year=previous,
        years=years,
        data_freshness=freshness,
        totals=totals(current),
        previous_totals=totals(before) if previous else None,
        compare_until=until if previous else None,
        previous_same_period=len(same_period) if previous else None,
        majors=majors,
        methods=methods,
        method_by_major=[
            AdmissionMethodShare(major_code=major, method_code=method, applications=count)
            for (major, method), count in sorted(shares.items())
        ],
        provinces=provinces,
        province_missing=sum(1 for p in applicant_province.values() if not p),
        score_methods=score_methods,
        score_missing=sum(1 for r in decided if _score(r) is None),
        confirmation_season=[
            _confirmation_series(label, items)
            for label, items in ((previous, before), (selected, current))
            if label
        ],
        pending_cases=[_case(r, today) for r in pending[:CASE_LIMIT]],
        awaiting_cases=[_case(r, today) for r in awaiting[:CASE_LIMIT]],
        major_years=sorted(
            per_year.values(), key=lambda m: (order.get(m.year_label, 0), m.major_name)
        ),
    )
