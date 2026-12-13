"""Báo cáo tổng hợp và danh sách xuất của Phòng Tuyển sinh (hàm thuần, dễ test).

Báo cáo tổng hợp dựng từ đúng số liệu của ba trang phân tích (`AdmissionInsights`), nên con số
trong PDF khớp với màn hình:

| kind        | Báo cáo                     | Trang tương ứng          |
|-------------|-----------------------------|--------------------------|
| season      | Báo cáo mùa tuyển sinh      | Phân tích tuyển sinh     |
| results     | Báo cáo kết quả xét tuyển   | Kết quả xét tuyển        |
| enrollment  | Báo cáo nhập học            | Phân tích nhập học       |

Danh sách xuất Excel dựng từ cùng các hồ sơ đã công bố, lọc theo năm, ngành, phương thức.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal

from app.modules.manager import admissions_insights as ai
from app.modules.manager.report_document import (
    PeriodicReport,
    ReportBand,
    ReportKpi,
    ReportSection,
    ReportTable,
    fmt_num,
    fmt_pct,
    more_text,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.modules.manager.analytics_schemas import AdmissionInsights, AdmissionScoreBin

AdmissionReportKind = Literal["season", "results", "enrollment"]
AdmissionListKind = Literal["applications", "results", "enrollment", "pending", "awaiting"]
Row = dict[str, Any]

REPORT_TITLES: dict[str, str] = {
    "season": "Báo cáo mùa tuyển sinh",
    "results": "Báo cáo kết quả xét tuyển",
    "enrollment": "Báo cáo nhập học",
}
# Tên file PDF (không dấu để mọi hệ điều hành đều mở được).
REPORT_FILES: dict[str, str] = {
    "season": "bao-cao-mua-tuyen-sinh",
    "results": "bao-cao-ket-qua-xet-tuyen",
    "enrollment": "bao-cao-nhap-hoc",
}
TOP_ROWS = 15

_STATUS = {
    "APPLIED": "Chờ kết quả",
    "WAITLISTED": "Chờ kết quả",
    "ACCEPTED": "Trúng tuyển",
    "REJECTED": "Không trúng tuyển",
}
_ENROLLMENT = {
    "CONFIRMED": "Đã xác nhận",
    "DECLINED": "Từ chối",
    "WITHDRAWN": "Rút hồ sơ",
    "PENDING": "Chưa trả lời",
}


# --- Định dạng ----------------------------------------------------------------------------------


def rate(part: int, whole: int) -> float | None:
    return part * 100 / whole if whole else None


def pct(part: int, whole: int) -> str:
    return fmt_pct(rate(part, whole))


def score(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def band(item: AdmissionScoreBin) -> str:
    """Khoảng điểm [từ, đến): "18-19", "900-950"."""
    return f"{score(item.score_from)}-{score(item.score_to)}"


def change_pct(now: int, then: int | None) -> str:
    """ "+25%" / "-8%" / "0%"; "—" khi không so được."""
    if not then:
        return "—"
    value = round((now - then) * 100 / then)
    return "0%" if value == 0 else f"{'+' if value > 0 else '-'}{abs(value)}%"


def change_points(now: float | None, then: float | None, unit: str) -> str:
    """ "▲ 1,41 điểm" / "▼ 12,5 điểm %"; "—" khi không so được. Điểm % làm tròn 1 chữ số."""
    if now is None or then is None:
        return "—"
    diff = round(now - then, 1 if unit.endswith("%") else 2)
    if diff == 0:
        return "Không đổi"
    return f"{'▲' if diff > 0 else '▼'} {score(abs(diff))} {unit}"


def day(value: date | None) -> str:
    return value.strftime("%d/%m/%Y") if value else "—"


def _scope(ins: AdmissionInsights) -> str:
    label = f"Năm {ins.selected_year}" if ins.selected_year else "Chưa có năm tuyển sinh"
    if ins.previous_year:
        label += f" · so với năm {ins.previous_year}"
    return label


def _report(
    kind: AdmissionReportKind,
    ins: AdmissionInsights,
    *,
    department: str,
    filter_label: str | None,
    conclusion: list[str],
    kpis: list[ReportKpi],
    sections: list[ReportSection],
    warnings: list[str],
    note: str,
    now: datetime | None,
) -> PeriodicReport:
    return PeriodicReport(
        kind=kind,
        title=REPORT_TITLES[kind],
        department=department,
        period_label=_scope(ins),
        faculty_label=filter_label,
        published_at=ins.data_freshness,
        generated_at=now or datetime.now(UTC),
        conclusion=conclusion,
        kpis=kpis,
        sections=sections,
        data_warnings=warnings,
        thresholds_note=note,
    )


def _no_data(
    kind: AdmissionReportKind,
    ins: AdmissionInsights,
    department: str,
    filter_label: str | None,
    now: datetime | None,
) -> PeriodicReport:
    return _report(
        kind,
        ins,
        department=department,
        filter_label=filter_label,
        conclusion=["Chưa có hồ sơ tuyển sinh đã công bố trong phạm vi đang chọn."],
        kpis=[ReportKpi(label="Hồ sơ", value="0", context="chưa có dữ liệu")],
        sections=[],
        warnings=[],
        note="Báo cáo có số liệu sau khi Phòng Tuyển sinh nạp và công bố hồ sơ.",
        now=now,
    )


def _common_warnings(ins: AdmissionInsights) -> list[str]:
    warnings = []
    if ins.province_missing:
        warnings.append(f"{fmt_num(ins.province_missing)} thí sinh chưa có tỉnh/thành phố.")
    if ins.score_missing:
        warnings.append(
            f"{fmt_num(ins.score_missing)} hồ sơ đã có kết quả nhưng chưa có điểm xét tuyển."
        )
    return warnings


# --- Báo cáo mùa tuyển sinh ---------------------------------------------------------------------


def build_season_report(
    ins: AdmissionInsights,
    *,
    department: str,
    filter_label: str | None = None,
    now: datetime | None = None,
) -> PeriodicReport:
    t = ins.totals
    if not t.applications:
        return _no_data("season", ins, department, filter_label, now)
    then = ins.previous_same_period
    until = ins.compare_until.strftime("%d/%m") if ins.compare_until else None
    first = f"Năm {ins.selected_year}: {fmt_num(t.applications)} hồ sơ của {fmt_num(t.applicants)} thí sinh"
    if then:
        first += (
            f", {change_pct(t.applications, then)} so với cùng kỳ năm {ins.previous_year} "
            f"({fmt_num(then)} hồ sơ tới {until})"
        )
    conclusion = [first + "."]
    compared = [m for m in ins.majors if m.previous_applications]
    if len(compared) > 1:
        ordered = sorted(compared, key=lambda m: m.applications / m.previous_applications)
        best, worst = ordered[-1], ordered[0]
        conclusion.append(
            f"Tăng mạnh nhất: {best.major_name} "
            f"({change_pct(best.applications, best.previous_applications)}); giảm nhiều nhất: "
            f"{worst.major_name} ({change_pct(worst.applications, worst.previous_applications)})."
        )
    conclusion.append(f"{pct(t.first_choice, t.applications)} hồ sơ chọn ngành làm nguyện vọng 1.")
    if ins.provinces:
        top = ins.provinces[0]
        known = t.applicants - ins.province_missing
        conclusion.append(
            f"Nhiều thí sinh nhất đến từ {top.province} ({pct(top.applicants, known)})."
        )

    majors = sorted(ins.majors, key=lambda m: -m.applications)
    sections = [
        ReportSection(
            key="majors",
            title="Ngành nào thu hút nhiều hồ sơ nhất?",
            takeaway=(
                f"So với cùng kỳ năm {ins.previous_year}, tính tới {until}."
                if then
                else "Chưa có năm trước để so sánh."
            ),
            bands=[
                ReportBand(label=m.major_name, count=m.applications, unit="hồ sơ")
                for m in majors[:TOP_ROWS]
            ],
            table=ReportTable(
                title="Hồ sơ theo ngành",
                columns=[
                    "Ngành",
                    f"Năm {ins.selected_year}",
                    f"Cùng kỳ {ins.previous_year or 'năm trước'}",
                    "Thay đổi",
                    "Nguyện vọng 1",
                ],
                rows=[
                    [
                        m.major_name,
                        fmt_num(m.applications),
                        fmt_num(m.previous_applications)
                        if m.previous_applications is not None
                        else "—",
                        change_pct(m.applications, m.previous_applications),
                        pct(m.first_choice, m.applications),
                    ]
                    for m in majors
                ],
            ),
        ),
        ReportSection(
            key="methods",
            title="Hồ sơ đến qua phương thức nào?",
            takeaway="",
            bands=[
                ReportBand(label=m.method_name, count=m.applications, unit="hồ sơ")
                for m in ins.methods
            ],
            table=ReportTable(
                title="Hồ sơ theo phương thức",
                columns=["Phương thức", "Hồ sơ", "Tỷ trọng", "Trúng tuyển", "Tỷ lệ trúng tuyển"],
                rows=[
                    [
                        m.method_name,
                        fmt_num(m.applications),
                        pct(m.applications, t.applications),
                        fmt_num(m.admitted),
                        pct(m.admitted, m.decided),
                    ]
                    for m in ins.methods
                ],
            ),
        ),
        ReportSection(
            key="provinces",
            title="Thí sinh đến từ đâu?",
            takeaway="10 tỉnh/thành phố có nhiều thí sinh nhất." if ins.provinces else "",
            bands=[
                ReportBand(label=p.province, count=p.applicants, unit="thí sinh")
                for p in ins.provinces
            ],
            table=None
            if ins.provinces
            else ReportTable(
                title="Thí sinh theo tỉnh",
                columns=["Tỉnh/thành phố", "Thí sinh"],
                rows=[],
                empty_text="Hồ sơ chưa có tỉnh/thành phố của thí sinh.",
            ),
        ),
    ]
    before = ins.previous_totals
    return _report(
        "season",
        ins,
        department=department,
        filter_label=filter_label,
        conclusion=conclusion,
        kpis=[
            ReportKpi(
                label="Hồ sơ",
                value=fmt_num(t.applications),
                context=f"cùng kỳ năm trước: {fmt_num(then)}" if then else "chưa có năm so sánh",
            ),
            ReportKpi(label="Thí sinh", value=fmt_num(t.applicants), context="có ít nhất 1 hồ sơ"),
            ReportKpi(
                label="Nguyện vọng 1",
                value=pct(t.first_choice, t.applications),
                context=f"{fmt_num(t.first_choice)} hồ sơ",
            ),
            ReportKpi(
                label="Cả mùa năm trước",
                value=fmt_num(before.applications) if before else "—",
                context=f"năm {ins.previous_year}" if ins.previous_year else "chưa có",
            ),
        ],
        sections=sections,
        warnings=_common_warnings(ins),
        note=(
            "Số hồ sơ năm đang xem được so với năm so sánh tính tới cùng ngày/tháng, để mùa "
            "đang diễn ra không bị so với cả mùa đã kết thúc."
        ),
        now=now,
    )


# --- Báo cáo kết quả xét tuyển ------------------------------------------------------------------


def build_results_report(
    ins: AdmissionInsights,
    *,
    department: str,
    filter_label: str | None = None,
    now: datetime | None = None,
) -> PeriodicReport:
    t = ins.totals
    if not t.applications:
        return _no_data("results", ins, department, filter_label, now)
    before = ins.previous_totals
    conclusion = [
        f"Đã có kết quả {fmt_num(t.decided)}/{fmt_num(t.applications)} hồ sơ "
        f"({pct(t.decided, t.applications)})."
    ]
    if t.decided:
        line = f"Trúng tuyển {fmt_num(t.admitted)}, tỷ lệ {pct(t.admitted, t.decided)}"
        if before and before.decided:
            line += f" (năm {ins.previous_year}: {pct(before.admitted, before.decided)})"
        conclusion.append(line + ".")
    oldest = ins.pending_cases[0].days_waiting if ins.pending_cases else None
    if t.pending:
        conclusion.append(
            f"Còn {fmt_num(t.pending)} hồ sơ chưa có kết quả"
            + (f", lâu nhất đã chờ {fmt_num(oldest)} ngày." if oldest is not None else ".")
        )
    cutoffs = [m.min_admitted_score for m in ins.majors if m.min_admitted_score is not None]
    if cutoffs:
        conclusion.append(f"Điểm trúng tuyển thấp nhất toàn trường: {score(min(cutoffs))}.")

    by_rate = sorted(ins.majors, key=lambda m: -(rate(m.admitted, m.decided) or -1))
    cutoff_rows = sorted(
        (
            m
            for m in ins.majors
            if m.min_admitted_score is not None or m.previous_min_admitted_score is not None
        ),
        key=lambda m: (
            -abs((m.min_admitted_score or 0) - (m.previous_min_admitted_score or 0))
            if m.min_admitted_score is not None and m.previous_min_admitted_score is not None
            else 1
        ),
    )
    pending = ins.pending_cases[:TOP_ROWS]
    sections = [
        ReportSection(
            key="majors",
            title="Ngành nào có tỷ lệ trúng tuyển cao nhất?",
            takeaway="Tỷ lệ tính trên hồ sơ đã có kết quả; hồ sơ còn chờ không được tính.",
            table=ReportTable(
                title="Kết quả theo ngành",
                columns=["Ngành", "Hồ sơ", "Trúng tuyển", "Không trúng", "Chờ kết quả", "Tỷ lệ"],
                rows=[
                    [
                        m.major_name,
                        fmt_num(m.applications),
                        fmt_num(m.admitted),
                        fmt_num(m.rejected),
                        fmt_num(m.pending),
                        pct(m.admitted, m.decided),
                    ]
                    for m in by_rate
                ],
            ),
        ),
        ReportSection(
            key="cutoff",
            title="Điểm trúng tuyển thấp nhất thay đổi thế nào?",
            takeaway="Điểm tăng nghĩa là năm đang xem khó trúng tuyển vào ngành hơn năm so sánh.",
            table=ReportTable(
                title="Điểm trúng tuyển thấp nhất",
                columns=[
                    "Ngành",
                    f"Năm {ins.previous_year or 'trước'}",
                    f"Năm {ins.selected_year}",
                    "Tăng/giảm",
                ],
                rows=[
                    [
                        m.major_name,
                        score(m.previous_min_admitted_score),
                        score(m.min_admitted_score),
                        change_points(m.min_admitted_score, m.previous_min_admitted_score, "điểm"),
                    ]
                    for m in cutoff_rows
                ],
                empty_text="Chưa có thí sinh trúng tuyển có điểm.",
            ),
        ),
        ReportSection(
            key="scores",
            title="Điểm của hồ sơ đã có kết quả phân bố ra sao?",
            takeaway=(
                "Số hồ sơ trúng tuyển và không trúng tuyển theo khoảng điểm, tách theo phương "
                "thức vì mỗi phương thức có thang điểm riêng."
            ),
            table=ReportTable(
                title="Phân bố điểm theo phương thức",
                columns=["Phương thức", "Khoảng điểm", "Trúng tuyển", "Không trúng tuyển"],
                rows=[
                    [
                        method.method_name,
                        band(b),
                        fmt_num(b.admitted),
                        fmt_num(b.rejected),
                    ]
                    for method in ins.score_methods
                    for b in reversed(method.bins)
                    if b.admitted or b.rejected
                ],
                empty_text="Chưa có hồ sơ đã có kết quả kèm điểm.",
            ),
        ),
        ReportSection(
            key="pending",
            title="Hồ sơ nào chờ kết quả lâu nhất?",
            takeaway="",
            bands=[],
            table=ReportTable(
                title="Hồ sơ chưa có kết quả",
                columns=["Thí sinh", "Ngành", "Phương thức", "Ngày nộp", "Số ngày chờ"],
                rows=[
                    [
                        c.full_name or "—",
                        c.major_name or "—",
                        c.method_name or "—",
                        day(c.application_date),
                        fmt_num(c.days_waiting) if c.days_waiting is not None else "—",
                    ]
                    for c in pending
                ],
                note=more_text(t.pending - len(pending), "hồ sơ"),
                empty_text="Tất cả hồ sơ đã có kết quả.",
            ),
        ),
    ]
    return _report(
        "results",
        ins,
        department=department,
        filter_label=filter_label,
        conclusion=conclusion,
        kpis=[
            ReportKpi(
                label="Đã có kết quả",
                value=f"{fmt_num(t.decided)}/{fmt_num(t.applications)}",
                context=pct(t.decided, t.applications),
            ),
            ReportKpi(
                label="Trúng tuyển",
                value=fmt_num(t.admitted),
                context=f"tỷ lệ {pct(t.admitted, t.decided)}",
            ),
            ReportKpi(label="Không trúng tuyển", value=fmt_num(t.rejected), context="hồ sơ"),
            ReportKpi(
                label="Chờ kết quả",
                value=fmt_num(t.pending),
                context=f"lâu nhất {fmt_num(oldest)} ngày" if oldest is not None else "không có",
            ),
        ],
        sections=sections,
        warnings=_common_warnings(ins),
        note="Tỷ lệ trúng tuyển = số trúng tuyển / số hồ sơ đã có kết quả.",
        now=now,
    )


# --- Báo cáo nhập học ---------------------------------------------------------------------------


def build_enrollment_report(
    ins: AdmissionInsights,
    *,
    department: str,
    filter_label: str | None = None,
    now: datetime | None = None,
) -> PeriodicReport:
    t = ins.totals
    if not t.applications:
        return _no_data("enrollment", ins, department, filter_label, now)
    before = ins.previous_totals
    if t.admitted:
        line = (
            f"{fmt_num(t.admitted)} thí sinh trúng tuyển; {fmt_num(t.confirmed)} đã xác nhận "
            f"nhập học ({pct(t.confirmed, t.admitted)}"
        )
        if before and before.admitted:
            line += f", năm {ins.previous_year}: {pct(before.confirmed, before.admitted)}"
        conclusion = [line + ")."]
        if t.declined:
            conclusion.append(f"{fmt_num(t.declined)} thí sinh từ chối hoặc rút hồ sơ.")
        if t.awaiting:
            conclusion.append(f"Còn {fmt_num(t.awaiting)} thí sinh trúng tuyển chưa trả lời.")
    else:
        conclusion = [f"Năm {ins.selected_year} chưa có thí sinh trúng tuyển."]

    admitted = [m for m in ins.majors if m.admitted]
    weakest = sorted(admitted, key=lambda m: rate(m.confirmed, m.admitted) or 0)
    awaiting = ins.awaiting_cases[:TOP_ROWS]
    sections = [
        ReportSection(
            key="majors",
            title="Ngành nào giữ chân thí sinh kém nhất?",
            takeaway="Tỷ lệ xác nhận = số đã xác nhận nhập học / số trúng tuyển.",
            table=ReportTable(
                title="Xác nhận nhập học theo ngành",
                columns=[
                    "Ngành",
                    "Trúng tuyển",
                    "Đã xác nhận",
                    "Từ chối/rút",
                    "Chưa trả lời",
                    "Tỷ lệ",
                    f"So với năm {ins.previous_year or 'trước'}",
                ],
                rows=[
                    [
                        m.major_name,
                        fmt_num(m.admitted),
                        fmt_num(m.confirmed),
                        fmt_num(m.declined),
                        fmt_num(m.awaiting),
                        pct(m.confirmed, m.admitted),
                        change_points(
                            rate(m.confirmed, m.admitted), m.previous_confirmation_rate, "điểm %"
                        ),
                    ]
                    for m in weakest
                ],
                empty_text="Chưa có thí sinh trúng tuyển.",
            ),
        ),
        ReportSection(
            key="scores",
            title="Thí sinh điểm cao có bỏ trường không?",
            takeaway=(
                "Tỷ lệ xác nhận nhập học theo khoảng điểm của thí sinh trúng tuyển, tách theo "
                "phương thức xét tuyển."
            ),
            table=ReportTable(
                title="Xác nhận theo khoảng điểm và phương thức",
                columns=[
                    "Phương thức",
                    "Khoảng điểm",
                    "Trúng tuyển",
                    "Đã xác nhận",
                    "Từ chối/rút",
                    "Tỷ lệ",
                ],
                rows=[
                    [
                        method.method_name,
                        band(b),
                        fmt_num(b.admitted),
                        fmt_num(b.confirmed),
                        fmt_num(b.declined),
                        pct(b.confirmed, b.admitted),
                    ]
                    for method in ins.score_methods
                    for b in reversed(method.bins)
                    if b.admitted
                ],
                empty_text="Chưa có thí sinh trúng tuyển kèm điểm.",
            ),
        ),
        ReportSection(
            key="awaiting",
            title="Cần liên hệ thí sinh nào trước?",
            takeaway="Thí sinh trúng tuyển chưa trả lời, điểm cao ở trên.",
            table=ReportTable(
                title="Trúng tuyển, chưa trả lời",
                columns=["Thí sinh", "Ngành", "Phương thức", "Điểm"],
                rows=[
                    [
                        c.full_name or "—",
                        c.major_name or "—",
                        c.method_name or "—",
                        score(c.admission_score),
                    ]
                    for c in awaiting
                ],
                note=more_text(t.awaiting - len(awaiting), "thí sinh"),
                empty_text="Không còn thí sinh trúng tuyển nào chưa trả lời.",
            ),
        ),
    ]
    return _report(
        "enrollment",
        ins,
        department=department,
        filter_label=filter_label,
        conclusion=conclusion,
        kpis=[
            ReportKpi(label="Trúng tuyển", value=fmt_num(t.admitted), context="thí sinh"),
            ReportKpi(
                label="Đã xác nhận",
                value=fmt_num(t.confirmed),
                context=f"tỷ lệ {pct(t.confirmed, t.admitted)}",
            ),
            ReportKpi(label="Từ chối hoặc rút", value=fmt_num(t.declined), context="thí sinh"),
            ReportKpi(label="Chưa trả lời", value=fmt_num(t.awaiting), context="cần liên hệ"),
        ],
        sections=sections,
        warnings=[
            *_common_warnings(ins),
            "Chưa có chỉ tiêu theo ngành nên chưa so được số nhập học với chỉ tiêu.",
        ],
        note="Tỷ lệ xác nhận = số đã xác nhận nhập học / số trúng tuyển. Thay đổi tính theo điểm %.",
        now=now,
    )


BUILDERS: dict[str, Callable[..., PeriodicReport]] = {
    "season": build_season_report,
    "results": build_results_report,
    "enrollment": build_enrollment_report,
}


# --- Danh sách xuất Excel -----------------------------------------------------------------------

LIST_TITLES: dict[str, str] = {
    "applications": "Hồ sơ xét tuyển",
    "results": "Kết quả xét tuyển",
    "enrollment": "Xác nhận nhập học",
    "pending": "Hồ sơ chờ kết quả",
    "awaiting": "Trúng tuyển chưa trả lời",
}
LIST_COLUMNS = [
    "Thí sinh",
    "Ngành",
    "Phương thức",
    "Nguyện vọng",
    "Ngày nộp",
    "Điểm",
    "Kết quả xét tuyển",
    "Nhập học",
    "Ngày xác nhận",
    "Tỉnh/thành phố",
]

_PICK: dict[str, Callable[[Row], bool]] = {
    "applications": lambda r: True,
    "results": lambda r: ai._status(r) in {"ACCEPTED", "REJECTED"},
    "enrollment": ai.is_admitted,
    "pending": lambda r: ai._status(r) in ai.PENDING,
    "awaiting": ai.is_awaiting,
}


def _sort_key(kind: str) -> Callable[[Row], tuple]:
    if kind == "pending":
        return lambda r: (r.get("application_date") is None, r.get("application_date") or date.max)
    if kind == "awaiting":
        return lambda r: (-(ai._score(r) or 0), r.get("full_name") or "")
    return lambda r: (r.get("major_name") or "", r.get("full_name") or "")


def list_year(rows: list[Row], requested: str | None) -> str | None:
    years = ai.year_order(rows)
    return requested if requested in years else (years[-1] if years else None)


def build_list(
    rows: list[Row], kind: AdmissionListKind, year: str | None
) -> tuple[list[list[Any]], int]:
    """Các dòng của danh sách cho năm đã chọn, mỗi hồ sơ một dòng."""
    unique = {r["admission_id"]: r for r in rows if r.get("year_label") == year}.values()
    picked = sorted((r for r in unique if _PICK[kind](r)), key=_sort_key(kind))
    out = [
        [
            r.get("full_name"),
            r.get("major_name"),
            r.get("method_name"),
            r.get("preference_rank"),
            r.get("application_date"),
            ai._score(r),
            _STATUS.get(ai._status(r), ai._status(r) or None),
            _ENROLLMENT.get(ai._enrollment(r)) if ai.is_admitted(r) else None,
            r.get("enrollment_date"),
            (r.get("province") or "").strip() or None,
        ]
        for r in picked
    ]
    return out, len(out)
