"""Số liệu dashboard phòng Nhân sự cho HR_MANAGER và HR_STAFF.

Phạm vi: mọi nhân sự được nạp qua các bộ dữ liệu nhân sự đang hoạt động do phòng sở hữu
(dấu vết Gold trong app.gold_record_identity). Phòng Nhân sự quản lý hồ sơ toàn trường,
nên không lọc theo nơi làm việc của nhân sự. Phân công, giảng viên, văn bằng được tính
theo nhân sự trong phạm vi này.

Mọi câu SQL là hằng số phía server; giá trị người dùng truyền đều qua tham số.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.hr_dashboard import (
    HrAssignmentAlert,
    HrAssignmentAlerts,
    HrChart,
    HrChartItem,
    HrDashboard,
    HrDashboardMeta,
    HrKpi,
    HrLecturerPage,
    HrLecturerRow,
    HrProfileGap,
    HrProfileQuality,
)

TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")
ACTIVE_STATUSES = ["ACTIVE", "WORKING", "ON_LEAVE"]
DEPARTED_STATUSES = ["RESIGNED", "RETIRED", "TERMINATED"]
SCOPE_NOTE = (
    "Nhân sự được nạp qua các bộ dữ liệu nhân sự đang hoạt động của phòng Nhân sự, "
    "mỗi người tính một lần; số liệu hiện hành, không phải ảnh chụp theo kỳ."
)

SCOPE_CTE = """
WITH sources AS (
    SELECT dataset_id FROM app.dataset
    WHERE domain = 'hr' AND status = 'ACTIVE'
      AND (CAST(:departments AS bigint[]) IS NULL
           OR owner_department_id = ANY(CAST(:departments AS bigint[])))
      AND (CAST(:dataset_id AS bigint) IS NULL OR dataset_id = :dataset_id)
), traced AS (
    SELECT (r.target_key ->> 'employee_id')::bigint AS employee_id, max(r.updated_at) AS synced_at
    FROM app.gold_record_identity r
    JOIN app.gold_job gj ON CAST(gj.job_id AS text) = r.last_gold_job_id
    JOIN sources s ON s.dataset_id = gj.dataset_id
    WHERE r.entity = 'employee'
    GROUP BY 1
), emp AS (
    SELECT e.employee_id, e.employee_code, e.full_name, e.gender, e.date_of_birth, e.hire_date,
           e.email, e.phone, upper(trim(e.employee_status)) AS status, t.synced_at,
           l.employee_id IS NOT NULL AS is_lecturer, l.academic_degree, l.academic_title,
           l.research_field,
           upper(trim(e.employee_status)) = ANY(CAST(:active AS text[])) AS is_active,
           upper(trim(e.employee_status)) = ANY(CAST(:departed AS text[])) AS is_departed
    FROM app.employee e
    JOIN traced t ON t.employee_id = e.employee_id
    LEFT JOIN app.lecturer l ON l.employee_id = e.employee_id
), asg AS (
    SELECT a.assignment_id, a.employee_id, a.start_date, a.end_date, a.is_primary,
           upper(trim(a.assignment_status)) AS asg_status,
           d.department_code, d.department_name, p.position_code, p.position_name,
           p.position_level, e.employee_code, e.full_name, e.status, e.is_active, e.is_departed,
           (upper(trim(a.assignment_status)) = 'ACTIVE'
            AND a.start_date <= CAST(:today AS date)
            AND (a.end_date IS NULL OR a.end_date >= CAST(:today AS date))) AS is_current
    FROM app.assignment a
    JOIN emp e ON e.employee_id = a.employee_id
    JOIN app.department d ON d.department_id = a.department_id
    JOIN app.position p ON p.position_id = a.position_id
)
"""


# --- Nhãn hiển thị ---------------------------------------------------------------------------


def _plain(raw: Any) -> str:
    """Chuẩn hóa để so khớp: viết hoa, bỏ dấu, bỏ khoảng trắng và ký tự phân cách."""
    value = unicodedata.normalize("NFD", str(raw or "").strip().upper().replace("Đ", "D"))
    return "".join(ch for ch in value if ch.isalnum())


def _lookup(table: dict[str, tuple[str, str]], empty: tuple[str, str]):
    def label(raw: Any) -> tuple[str, str]:
        plain = _plain(raw)
        if not plain:
            return empty
        return table.get(plain, (plain.lower(), str(raw).strip()))

    return label


def _codes(codes: Iterable[str], key: str, label: str) -> dict[str, tuple[str, str]]:
    return dict.fromkeys(codes, (key, label))


status_label = _lookup(
    {
        **_codes(("ACTIVE", "WORKING"), "ACTIVE", "Đang công tác"),
        **_codes(("ONLEAVE",), "ON_LEAVE", "Nghỉ phép"),
        **_codes(("INACTIVE", "SUSPENDED"), "INACTIVE", "Tạm ngừng công tác"),
        **_codes(("RESIGNED", "TERMINATED"), "RESIGNED", "Đã nghỉ việc"),
        **_codes(("RETIRED",), "RETIRED", "Đã nghỉ hưu"),
    },
    ("UNKNOWN", "Chưa cập nhật"),
)
gender_label = _lookup(
    {
        **_codes(("M", "MALE", "NAM"), "male", "Nam"),
        **_codes(("F", "FEMALE", "NU"), "female", "Nữ"),
        **_codes(("OTHER", "KHAC"), "other", "Khác"),
    },
    ("unknown", "Chưa cập nhật"),
)
degree_label = _lookup(
    {
        **_codes(("TSKH", "DSC"), "doctor_science", "Tiến sĩ khoa học"),
        **_codes(("PHD", "TS", "TIENSI", "DOCTORATE", "DR"), "doctor", "Tiến sĩ"),
        **_codes(
            ("MSC", "MA", "MBA", "MS", "MENG", "THS", "THACSI", "MASTER"), "master", "Thạc sĩ"
        ),
        **_codes(
            ("BSC", "BA", "BENG", "CN", "CUNHAN", "KS", "KYSU", "BACHELOR", "ENGINEER", "DAIHOC"),
            "bachelor",
            "Đại học",
        ),
    },
    ("unknown", "Chưa cập nhật"),
)
title_label = _lookup(
    {
        **_codes(("PROF", "PROFESSOR", "GS", "GIAOSU"), "professor", "Giáo sư"),
        **_codes(
            ("ASSOCPROF", "ASSOCIATEPROFESSOR", "PGS", "PHOGIAOSU"),
            "associate_professor",
            "Phó giáo sư",
        ),
    },
    ("none", "Chưa có học hàm"),
)
level_label = _lookup(
    {
        **_codes(("LEADERSHIP", "LANHDAO", "BOARD"), "leadership", "Lãnh đạo"),
        **_codes(("MANAGEMENT", "QUANLY", "MANAGER"), "management", "Quản lý"),
        **_codes(("ACADEMIC", "GIANGDAY", "LECTURER"), "academic", "Giảng dạy"),
        **_codes(("STAFF", "NHANVIEN", "CHUYENVIEN"), "staff", "Chuyên viên, nhân viên"),
    },
    ("unknown", "Chưa phân loại"),
)
qualification_label = _lookup(
    {
        **_codes(("BACHELOR", "DAIHOC", "CUNHAN", "KYSU"), "bachelor", "Đại học"),
        **_codes(("MASTER", "THACSI"), "master", "Thạc sĩ"),
        **_codes(("DOCTORATE", "PHD", "TIENSI"), "doctorate", "Tiến sĩ"),
        **_codes(("CERTIFICATE", "CHUNGCHI"), "certificate", "Chứng chỉ"),
        **_codes(("DEGREE", "VANBANG"), "degree", "Văn bằng chưa rõ bậc"),
    },
    ("unknown", "Chưa phân loại"),
)

PROFILE_FIELDS = {
    "email": "Email",
    "phone": "Số điện thoại",
    "date_of_birth": "Ngày sinh",
    "gender": "Giới tính",
    "hire_date": "Ngày vào làm",
    "academic_degree": "Học vị (giảng viên)",
    "research_field": "Lĩnh vực nghiên cứu (giảng viên)",
}
ALERT_LABELS = {
    "DEPARTED_ACTIVE": "Đã nghỉ nhưng còn phân công hiệu lực",
    "OVERDUE_ACTIVE": "Quá ngày kết thúc nhưng vẫn hiệu lực",
    "EXPIRING_SOON": "Sắp hết hạn, chưa có phân công tiếp nối",
    "UNASSIGNED": "Đang công tác nhưng chưa có phân công",
}
AGE_BUCKETS = ("Dưới 30", "30-39", "40-49", "50-59", "Từ 60")
TENURE_BUCKETS = ("Dưới 1 năm", "1-3 năm", "3-5 năm", "5-10 năm", "Từ 10 năm")
CLASS_BUCKETS = ("Chưa đứng lớp", "1 lớp", "2 lớp", "3-4 lớp", "Từ 5 lớp")
# Bậc đào tạo cao nhất: văn bằng trong hồ sơ, bổ sung bằng học vị khai trong hồ sơ giảng viên.
LEVELS = (
    ("doctor", "Tiến sĩ"),
    ("master", "Thạc sĩ"),
    ("bachelor", "Đại học"),
    ("other", "Chưa rõ bậc"),
    ("none", "Chưa có bằng"),
)
# Nhãn trục ngắn để không đè nhau; nghĩa đầy đủ ghi ở phần ghi chú dưới biểu đồ.
LEVEL_NOTE = (
    "Chưa rõ bậc: chỉ có chứng chỉ hoặc văn bằng chưa xác định bậc; "
    "Chưa có bằng: hồ sơ chưa ghi nhận văn bằng nào."
)
LEVEL_RANK = {
    "doctor": 3,
    "doctor_science": 3,
    "doctorate": 3,
    "master": 2,
    "bachelor": 1,
}


def employee_levels(
    qualifications: Iterable[tuple[int, Any]],
    lecturer_degrees: Iterable[tuple[int, Any]],
) -> dict[int, str]:
    """Bậc cao nhất của từng người có văn bằng hoặc học vị; người không có thì không xuất hiện."""
    best: dict[int, int] = {}
    for employee_id, raw in qualifications:
        rank = LEVEL_RANK.get(qualification_label(raw)[0], 0)
        best[employee_id] = max(best.get(employee_id, 0), rank)
    for employee_id, raw in lecturer_degrees:
        rank = LEVEL_RANK.get(degree_label(raw)[0])
        if rank is not None:
            best[employee_id] = max(best.get(employee_id, 0), rank)
    names = {3: "doctor", 2: "master", 1: "bachelor", 0: "other"}
    return {employee_id: names[rank] for employee_id, rank in best.items()}


def highest_levels(
    active_ids: Iterable[int],
    qualifications: Iterable[tuple[int, Any]],
    lecturer_degrees: Iterable[tuple[int, Any]],
) -> dict[str, int]:
    """Đếm số người theo bậc cao nhất; người chỉ có chứng chỉ xếp 'other'."""
    levels = employee_levels(qualifications, lecturer_degrees)
    counts = dict.fromkeys((key for key, _ in LEVELS), 0)
    for employee_id in active_ids:
        counts[levels.get(employee_id, "none")] += 1
    return counts


# --- Dựng chỉ số và biểu đồ ------------------------------------------------------------------


def pct(numerator: int | float, denominator: int | float) -> float | None:
    if not denominator:
        return None
    return float(round(Decimal(str(numerator)) * 100 / Decimal(str(denominator)), 2))


def count_kpi(
    key: str,
    label: str,
    value: int | float | None,
    unit_label: str,
    description: str,
    *,
    note: str | None = None,
    evaluated: bool = True,
) -> HrKpi:
    return HrKpi(
        key=key,
        label=label,
        value=value if evaluated else None,
        unit_label=unit_label,
        availability_status="AVAILABLE" if evaluated else "NOT_EVALUATED",
        description=description,
        note=note,
    )


def rate_kpi(
    key: str,
    label: str,
    numerator: int,
    denominator: int,
    description: str,
    *,
    note: str | None = None,
    evaluated: bool = True,
) -> HrKpi:
    value = pct(numerator, denominator) if evaluated else None
    return HrKpi(
        key=key,
        label=label,
        value=value,
        unit_label="%",
        availability_status="AVAILABLE" if value is not None else "NOT_EVALUATED",
        numerator=numerator if evaluated else None,
        denominator=denominator if evaluated else None,
        description=description,
        note=note,
    )


def grouped(
    rows: Iterable[tuple[Any, int]],
    labeler: Callable[[Any], tuple[str, str]],
    *,
    order: Iterable[str] | None = None,
) -> list[HrChartItem]:
    """Gộp các giá trị gốc cùng nhãn (vd. 'Ph.D.' và 'TS'), tính tỷ trọng trên tổng."""
    merged: dict[str, list[Any]] = {}
    for raw, count in rows:
        key, label = labeler(raw)
        merged.setdefault(key, [label, 0])[1] += int(count or 0)
    total = sum(value for _, value in merged.values())
    items = [
        HrChartItem(key=key, label=label, value=value, share_pct=pct(value, total))
        for key, (label, value) in merged.items()
    ]
    if order is not None:
        rank = {key: index for index, key in enumerate(order)}
        return sorted(items, key=lambda item: (rank.get(item.key, len(rank)), -item.value))
    return sorted(items, key=lambda item: (-item.value, item.label))


def buckets(counts: dict[str, int], names: Iterable[str]) -> list[HrChartItem]:
    names = tuple(names)
    total = sum(counts.get(name, 0) for name in names)
    return [
        HrChartItem(
            key=name,
            label=name,
            value=counts.get(name, 0),
            share_pct=pct(counts.get(name, 0), total),
        )
        for name in names
    ]


def chart(
    chart_id: str,
    title: str,
    chart_type: str,
    unit_label: str,
    description: str,
    items: list[HrChartItem],
    *,
    note: str | None = None,
    evaluated: bool = True,
) -> HrChart:
    status = (
        "NOT_EVALUATED"
        if not evaluated
        else "AVAILABLE"
        if any(item.value for item in items)
        else "NO_DATA"
    )
    return HrChart(
        chart_id=chart_id,
        title=title,
        chart_type=chart_type,  # type: ignore[arg-type]
        unit_label=unit_label,
        description=description,
        availability_status=status,
        items=items if evaluated else [],
        note=note,
    )


# --- Truy vấn --------------------------------------------------------------------------------


def today() -> date:
    return datetime.now(TIMEZONE).date()


def _params(departments: tuple[int, ...] | None, dataset_id: int | None, as_of: date) -> dict:
    return {
        "departments": list(departments) if departments is not None else None,
        "dataset_id": dataset_id,
        "today": as_of,
        "active": ACTIVE_STATUSES,
        "departed": DEPARTED_STATUSES,
    }


async def _rows(db: AsyncSession, sql: str, params: dict) -> list[dict[str, Any]]:
    return [dict(row) for row in (await db.execute(text(SCOPE_CTE + sql), params)).mappings()]


async def _one(db: AsyncSession, sql: str, params: dict) -> dict[str, Any]:
    return (await _rows(db, sql, params))[0]


async def _dashboard(
    db: AsyncSession, audience: str, report: str, params: dict, filters: dict
) -> HrDashboard:
    meta = await _one(
        db,
        "SELECT (SELECT count(*) FROM sources) AS sources, (SELECT max(synced_at) FROM emp) AS fresh",
        params,
    )
    dashboard = HrDashboard(
        meta=HrDashboardMeta(
            audience=audience,  # type: ignore[arg-type]
            report=report,
            as_of=params["today"],
            data_freshness=meta["fresh"],
            source_datasets=meta["sources"],
            scope_note=SCOPE_NOTE,
            applied_filters={key: value for key, value in filters.items() if value is not None},
        )
    )
    if not meta["sources"]:
        dashboard.warnings.append("Phòng chưa có bộ dữ liệu nhân sự nào đang hoạt động.")
    return dashboard


def _missing_note(**counts: int) -> str | None:
    parts = [f"{label}: {count}" for label, count in counts.items() if count]
    return "Không tính người thiếu dữ liệu — " + "; ".join(parts) + "." if parts else None


# --- Manager --------------------------------------------------------------------------------


async def manager_workforce(
    db: AsyncSession, departments: tuple[int, ...] | None, dataset_id: int | None, as_of: date
) -> HrDashboard:
    """Cơ cấu lực lượng: quy mô, trạng thái, giới tính, độ tuổi, thâm niên, tuyển mới."""
    params = _params(departments, dataset_id, as_of)
    out = await _dashboard(db, "manager", "workforce", params, {"dataset_id": dataset_id})
    s = await _one(
        db,
        """SELECT count(*) AS total,
            count(*) FILTER (WHERE is_active) AS active,
            count(*) FILTER (WHERE is_departed) AS departed,
            count(*) FILTER (WHERE is_active AND is_lecturer) AS lecturers,
            count(*) FILTER (WHERE extract(year FROM hire_date) = extract(year FROM CAST(:today AS date))) AS hired_this_year,
            count(*) FILTER (WHERE is_active AND date_of_birth IS NULL) AS no_dob,
            count(*) FILTER (WHERE is_active AND hire_date IS NULL) AS no_hire,
            count(*) FILTER (WHERE is_active AND nullif(trim(gender), '') IS NULL) AS no_gender
        FROM emp""",
        params,
    )
    status_rows = await _rows(db, "SELECT status AS raw, count(*) AS n FROM emp GROUP BY 1", params)
    gender_rows = await _rows(
        db, "SELECT gender AS raw, count(*) AS n FROM emp WHERE is_active GROUP BY 1", params
    )
    age_rows = await _rows(
        db,
        """SELECT CASE WHEN y < 30 THEN 'Dưới 30' WHEN y < 40 THEN '30-39' WHEN y < 50 THEN '40-49'
                   WHEN y < 60 THEN '50-59' ELSE 'Từ 60' END AS bucket, count(*) AS n
        FROM (SELECT date_part('year', age(CAST(:today AS date), date_of_birth)) AS y
              FROM emp WHERE is_active AND date_of_birth IS NOT NULL) x GROUP BY 1""",
        params,
    )
    tenure_rows = await _rows(
        db,
        """SELECT CASE WHEN y < 1 THEN 'Dưới 1 năm' WHEN y < 3 THEN '1-3 năm' WHEN y < 5 THEN '3-5 năm'
                   WHEN y < 10 THEN '5-10 năm' ELSE 'Từ 10 năm' END AS bucket, count(*) AS n
        FROM (SELECT date_part('year', age(CAST(:today AS date), hire_date)) AS y
              FROM emp WHERE is_active AND hire_date IS NOT NULL
                AND hire_date <= CAST(:today AS date)) x GROUP BY 1""",
        params,
    )
    level_people = await _rows(
        db,
        """SELECT e.employee_id, 'q' AS source, qu.qualification_type AS raw
        FROM app.employee_qualification eq
        JOIN emp e ON e.employee_id = eq.employee_id AND e.is_active
        JOIN app.qualification qu ON qu.qualification_id = eq.qualification_id
        UNION ALL
        SELECT employee_id, 'd', academic_degree FROM emp WHERE is_active AND is_lecturer
        UNION ALL
        SELECT employee_id, 'a', NULL FROM emp WHERE is_active""",
        params,
    )
    first_year = as_of.year - 9
    hire_rows = await _rows(
        db,
        """SELECT extract(year FROM hire_date)::int AS y, count(*) AS n FROM emp
        WHERE hire_date >= make_date(CAST(:first_year AS int), 1, 1)
          AND hire_date <= CAST(:today AS date) GROUP BY 1""",
        {**params, "first_year": first_year},
    )
    total, active = s["total"], s["active"]
    out.kpis = [
        count_kpi(
            "total_employees",
            "Tổng nhân sự",
            total,
            "người",
            "Số hồ sơ nhân sự trong phạm vi phòng, mỗi người tính một lần, gồm cả người đã nghỉ.",
        ),
        count_kpi(
            "active_employees",
            "Đang công tác",
            active,
            "người",
            "Nhân sự có trạng thái đang công tác hoặc đang nghỉ phép.",
            note=f"Chiếm {pct(active, total) or 0}% tổng nhân sự." if total else None,
        ),
        count_kpi(
            "active_lecturers",
            "Giảng viên đang công tác",
            s["lecturers"],
            "người",
            "Nhân sự đang công tác có hồ sơ giảng viên.",
            note=f"Chiếm {pct(s['lecturers'], active) or 0}% nhân sự đang công tác."
            if active
            else None,
        ),
        count_kpi(
            "departed_employees",
            "Đã nghỉ việc / nghỉ hưu",
            s["departed"],
            "người",
            "Hồ sơ có trạng thái đã nghỉ việc, đã nghỉ hưu hoặc chấm dứt hợp đồng.",
        ),
        count_kpi(
            "hired_this_year",
            f"Vào làm năm {as_of.year}",
            s["hired_this_year"],
            "người",
            f"Nhân sự có ngày vào làm trong năm {as_of.year}, kể cả người đã nghỉ.",
        ),
    ]
    hires = {row["y"]: row["n"] for row in hire_rows}
    qualifications_known = any(r["source"] == "q" for r in level_people)
    levels = highest_levels(
        (r["employee_id"] for r in level_people if r["source"] == "a"),
        ((r["employee_id"], r["raw"]) for r in level_people if r["source"] == "q"),
        ((r["employee_id"], r["raw"]) for r in level_people if r["source"] == "d"),
    )
    out.charts = [
        chart(
            "employees_by_status",
            "Nhân sự theo trạng thái công tác",
            "donut",
            "người",
            "Toàn bộ hồ sơ nhân sự trong phạm vi, nhóm theo trạng thái hiện tại.",
            grouped(((r["raw"], r["n"]) for r in status_rows), status_label),
        ),
        chart(
            "active_by_gender",
            "Giới tính",
            "donut",
            "người",
            "Nhân sự đang công tác theo giới tính.",
            grouped(((r["raw"], r["n"]) for r in gender_rows), gender_label),
        ),
        chart(
            "active_by_age",
            "Độ tuổi",
            "bar",
            "người",
            "Tuổi tròn năm tính đến hôm nay của nhân sự đang công tác.",
            buckets({r["bucket"]: r["n"] for r in age_rows}, AGE_BUCKETS),
            note=_missing_note(**{"Chưa có ngày sinh": s["no_dob"]}),
        ),
        chart(
            "active_by_tenure",
            "Thâm niên",
            "bar",
            "người",
            "Số năm tròn từ ngày vào làm đến hôm nay của nhân sự đang công tác.",
            buckets({r["bucket"]: r["n"] for r in tenure_rows}, TENURE_BUCKETS),
            note=_missing_note(**{"Chưa có ngày vào làm": s["no_hire"]}),
        ),
        chart(
            "hires_by_year",
            "Số người vào làm theo năm",
            "line",
            "người",
            f"Số nhân sự (kể cả người đã nghỉ) có ngày vào làm trong từng năm, {first_year}-{as_of.year}.",
            [
                HrChartItem(key=str(year), label=str(year), value=hires.get(year, 0))
                for year in range(first_year, as_of.year + 1)
            ],
        ),
        chart(
            "active_by_highest_level",
            "Trình độ cao nhất",
            "bar",
            "người",
            "Bậc đào tạo cao nhất của từng người đang công tác, lấy từ văn bằng trong hồ sơ và "
            "học vị khai trong hồ sơ giảng viên; mỗi người tính một lần.",
            [
                HrChartItem(
                    key=key, label=label, value=levels[key], share_pct=pct(levels[key], active)
                )
                for key, label in LEVELS
            ],
            note=LEVEL_NOTE if qualifications_known else "Chưa có dữ liệu văn bằng trong phạm vi.",
            evaluated=qualifications_known,
        ),
    ]
    if s["no_gender"]:
        out.charts[1].note = f"Gồm {s['no_gender']} người chưa cập nhật giới tính."
    return out


async def manager_organization(
    db: AsyncSession, departments: tuple[int, ...] | None, dataset_id: int | None, as_of: date
) -> HrDashboard:
    """Phân bổ: nhân sự theo đơn vị, cấp chức vụ, kiêm nhiệm, phân công sắp hết hạn."""
    params = _params(departments, dataset_id, as_of)
    out = await _dashboard(db, "manager", "organization", params, {"dataset_id": dataset_id})
    s = await _one(
        db,
        """SELECT (SELECT count(*) FROM asg) AS any_assignments,
            (SELECT count(*) FROM asg WHERE is_current) AS current_assignments,
            (SELECT count(*) FROM asg WHERE is_current AND end_date
                BETWEEN CAST(:today AS date) AND CAST(:today AS date) + 60) AS expiring,
            count(*) FILTER (WHERE e.is_active) AS active,
            count(*) FILTER (WHERE e.is_active AND c.n >= 1) AS assigned,
            count(*) FILTER (WHERE e.is_active AND c.n >= 2) AS concurrent
        FROM emp e
        LEFT JOIN (SELECT employee_id, count(*) AS n FROM asg WHERE is_current GROUP BY 1) c
          ON c.employee_id = e.employee_id""",
        params,
    )
    known = s["any_assignments"] > 0
    no_assignment_note = None if known else "Chưa có dữ liệu phân công công tác trong phạm vi."
    dept_rows = await _rows(
        db,
        """SELECT department_code AS key, department_name AS label,
            count(DISTINCT employee_id) AS people, count(*) AS assignments
        FROM asg WHERE is_current GROUP BY 1, 2 ORDER BY people DESC, label""",
        params,
    )
    level_rows = await _rows(
        db,
        """SELECT position_level AS raw, count(DISTINCT employee_id) AS n
        FROM asg WHERE is_current GROUP BY 1""",
        params,
    )
    position_rows = await _rows(
        db,
        """SELECT position_code AS key, position_name AS label, count(DISTINCT employee_id) AS n
        FROM asg WHERE is_current GROUP BY 1, 2 ORDER BY n DESC, label LIMIT 8""",
        params,
    )
    out.kpis = [
        count_kpi(
            "current_assignments",
            "Phân công đang hiệu lực",
            s["current_assignments"],
            "phân công",
            "Phân công có trạng thái hiệu lực, đã bắt đầu và chưa qua ngày kết thúc.",
            note=no_assignment_note,
            evaluated=known,
        ),
        rate_kpi(
            "assigned_rate",
            "Nhân sự đang công tác có phân công",
            s["assigned"],
            s["active"],
            "Tỷ lệ nhân sự đang công tác có ít nhất một phân công đang hiệu lực.",
            note=no_assignment_note,
            evaluated=known,
        ),
        count_kpi(
            "concurrent_employees",
            "Nhân sự kiêm nhiệm",
            s["concurrent"],
            "người",
            "Nhân sự đang công tác có từ 2 phân công đang hiệu lực trở lên.",
            note=no_assignment_note,
            evaluated=known,
        ),
        count_kpi(
            "expiring_60d",
            "Phân công hết hạn trong 60 ngày",
            s["expiring"],
            "phân công",
            "Phân công đang hiệu lực có ngày kết thúc trong 60 ngày tới.",
            note=no_assignment_note,
            evaluated=known,
        ),
    ]
    dept_items = [
        HrChartItem(
            key=str(r["key"]),
            label=str(r["label"]),
            value=r["people"],
            extra={"assignments": r["assignments"]},
        )
        for r in dept_rows
    ]
    out.charts = [
        chart(
            "people_by_department",
            "Nhân sự theo đơn vị",
            "bar",
            "người",
            "Số người có phân công đang hiệu lực tại từng đơn vị.",
            dept_items,
            note=no_assignment_note,
            evaluated=known,
        ),
        chart(
            "people_by_position_level",
            "Nhân sự theo cấp chức vụ",
            "donut",
            "người",
            "Số người theo cấp của chức vụ đang đảm nhiệm.",
            grouped(((r["raw"], r["n"]) for r in level_rows), level_label),
            note=no_assignment_note,
            evaluated=known,
        ),
        chart(
            "top_positions",
            "Chức vụ có nhiều người nhất",
            "bar",
            "người",
            "8 chức vụ có nhiều người đang đảm nhiệm nhất.",
            [
                HrChartItem(key=str(r["key"]), label=str(r["label"]), value=r["n"])
                for r in position_rows
            ],
            note=no_assignment_note,
            evaluated=known,
        ),
    ]
    if known:
        out.warnings.append(
            "Người kiêm nhiệm được đếm ở mỗi đơn vị và cấp chức vụ mình đảm nhiệm, "
            "nên tổng các cột có thể lớn hơn số người."
        )
    return out


SEMESTER_CTE = """, sem AS (
    SELECT semester_id, semester_code, academic_year FROM app.semester
    WHERE CAST(:semester_code AS text) IS NULL OR semester_code = :semester_code
    ORDER BY (start_date <= CAST(:today AS date) AND end_date >= CAST(:today AS date)) DESC,
             (start_date <= CAST(:today AS date)) DESC, start_date DESC
    LIMIT 1
), teaching AS (
    SELECT cl.lecturer_id AS employee_id, count(DISTINCT cl.class_id) AS classes
    FROM app.class_lecturer cl
    JOIN app."class" c ON c.class_id = cl.class_id
    JOIN sem ON sem.semester_id = c.semester_id
    GROUP BY 1
)"""


def class_bucket(classes: int) -> str:
    if classes <= 0:
        return CLASS_BUCKETS[0]
    if classes <= 2:
        return CLASS_BUCKETS[classes]
    return CLASS_BUCKETS[3] if classes <= 4 else CLASS_BUCKETS[4]


async def manager_lecturers(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    dataset_id: int | None,
    as_of: date,
    semester_code: str | None = None,
) -> HrDashboard:
    """Đội ngũ giảng viên: học vị, học hàm, lĩnh vực nghiên cứu, đứng lớp trong học kỳ."""
    params = {**_params(departments, dataset_id, as_of), "semester_code": semester_code}
    out = await _dashboard(
        db,
        "manager",
        "lecturers",
        params,
        {"dataset_id": dataset_id, "semester_code": semester_code},
    )
    degree_rows = await _rows(
        db,
        "SELECT academic_degree AS raw, count(*) AS n FROM emp WHERE is_active AND is_lecturer GROUP BY 1",
        params,
    )
    title_rows = await _rows(
        db,
        "SELECT academic_title AS raw, count(*) AS n FROM emp WHERE is_active AND is_lecturer GROUP BY 1",
        params,
    )
    field_rows = await _rows(
        db,
        """SELECT trim(research_field) AS label, count(*) AS n FROM emp
        WHERE is_active AND is_lecturer AND nullif(trim(research_field), '') IS NOT NULL
        GROUP BY 1 ORDER BY n DESC, label""",
        params,
    )
    teaching_head = await _one(
        db,
        SEMESTER_CTE
        + """ SELECT (SELECT semester_code FROM sem) AS semester,
            (SELECT count(*) FROM teaching) AS any_teaching""",
        params,
    )
    teaching_rows = await _rows(
        db,
        SEMESTER_CTE
        + """ SELECT coalesce(t.classes, 0) AS classes
        FROM emp e LEFT JOIN teaching t ON t.employee_id = e.employee_id
        WHERE e.is_active AND e.is_lecturer""",
        params,
    )
    degrees = grouped(
        ((r["raw"], r["n"]) for r in degree_rows),
        degree_label,
        order=("doctor_science", "doctor", "master", "bachelor", "unknown"),
    )
    titles = grouped(
        ((r["raw"], r["n"]) for r in title_rows),
        title_label,
        order=("professor", "associate_professor", "none"),
    )
    lecturers = sum(item.value for item in degrees)
    doctors = sum(item.value for item in degrees if item.key in {"doctor", "doctor_science"})
    no_degree = next((item.value for item in degrees if item.key == "unknown"), 0)
    professors = sum(item.value for item in titles if item.key != "none")
    no_field = lecturers - sum(r["n"] for r in field_rows)
    semester = teaching_head["semester"]
    teaching_known = teaching_head["any_teaching"] > 0
    if semester:
        out.meta.applied_filters["semester_code"] = semester
    teaching_note = (
        None
        if teaching_known
        else f"Chưa có dữ liệu phân công giảng dạy của học kỳ {semester}."
        if semester
        else "Không tìm thấy học kỳ để tính số lớp giảng dạy."
    )
    class_counts: dict[str, int] = {}
    for row in teaching_rows:
        bucket = class_bucket(row["classes"])
        class_counts[bucket] = class_counts.get(bucket, 0) + 1
    teaching = lecturers - class_counts.get(CLASS_BUCKETS[0], 0)
    in_semester = f" trong học kỳ {semester}" if semester else ""
    out.kpis = [
        count_kpi(
            "active_lecturers",
            "Giảng viên đang công tác",
            lecturers,
            "người",
            "Nhân sự đang công tác có hồ sơ giảng viên.",
        ),
        rate_kpi(
            "doctor_rate",
            "Giảng viên có học vị Tiến sĩ",
            doctors,
            lecturers,
            "Tỷ lệ giảng viên đang công tác có học vị Tiến sĩ hoặc Tiến sĩ khoa học.",
            note=f"{no_degree} giảng viên chưa cập nhật học vị, được tính vào mẫu số."
            if no_degree
            else None,
        ),
        rate_kpi(
            "professor_rate",
            "Giảng viên là GS / PGS",
            professors,
            lecturers,
            "Tỷ lệ giảng viên đang công tác có học hàm Giáo sư hoặc Phó giáo sư.",
        ),
        rate_kpi(
            "teaching_rate",
            "Giảng viên đang đứng lớp",
            teaching,
            lecturers,
            f"Tỷ lệ giảng viên đang công tác được phân công giảng dạy ít nhất một lớp{in_semester}.",
            note=teaching_note,
            evaluated=teaching_known,
        ),
    ]
    out.charts = [
        chart(
            "lecturers_by_degree",
            "Học vị giảng viên",
            "donut",
            "người",
            "Giảng viên đang công tác theo học vị cao nhất ghi trong hồ sơ.",
            degrees,
        ),
        chart(
            "lecturers_by_title",
            "Học hàm giảng viên",
            "bar",
            "người",
            "Giảng viên đang công tác theo học hàm.",
            titles,
        ),
        chart(
            "lecturers_by_research_field",
            "Lĩnh vực nghiên cứu",
            "bar",
            "người",
            "8 lĩnh vực nghiên cứu có nhiều giảng viên đang công tác nhất.",
            [
                HrChartItem(key=_plain(r["label"]).lower(), label=r["label"], value=r["n"])
                for r in field_rows[:8]
            ],
            note=_missing_note(**{"Chưa cập nhật lĩnh vực": no_field}),
        ),
        chart(
            "lecturers_by_class_load",
            "Số lớp giảng dạy mỗi giảng viên",
            "bar",
            "người",
            f"Số giảng viên đang công tác theo số lớp học phần được phân công{in_semester}.",
            buckets(class_counts, CLASS_BUCKETS),
            note=teaching_note,
            evaluated=teaching_known,
        ),
    ]
    return out


async def manager_lecturer_list(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    dataset_id: int | None,
    as_of: date,
    *,
    semester_code: str | None,
    search: str | None,
    limit: int,
    offset: int,
) -> HrLecturerPage:
    """Danh sách giảng viên đang công tác: học vị, học hàm, lĩnh vực, số lớp trong học kỳ."""
    params = {
        **_params(departments, dataset_id, as_of),
        "semester_code": semester_code,
        "search": f"%{search.strip()}%" if search and search.strip() else None,
        "limit": limit,
        "offset": offset,
    }
    where = """FROM emp e LEFT JOIN teaching t ON t.employee_id = e.employee_id
        WHERE e.is_active AND e.is_lecturer
          AND (CAST(:search AS text) IS NULL OR e.full_name ILIKE :search
               OR e.employee_code ILIKE :search)"""
    head = await _one(
        db,
        SEMESTER_CTE
        + f" SELECT count(*) AS total, (SELECT semester_code FROM sem) AS semester {where}",
        params,
    )
    rows = await _rows(
        db,
        SEMESTER_CTE
        + f""" SELECT e.employee_id, e.employee_code, e.full_name, e.academic_degree,
            e.academic_title, e.research_field, coalesce(t.classes, 0) AS classes {where}
        ORDER BY e.employee_code LIMIT :limit OFFSET :offset""",
        params,
    )
    return HrLecturerPage(
        semester_code=head["semester"],
        total=head["total"],
        limit=limit,
        offset=offset,
        items=[
            HrLecturerRow(
                employee_id=r["employee_id"],
                employee_code=r["employee_code"],
                full_name=r["full_name"],
                degree_label=degree_label(r["academic_degree"])[1],
                title_label=title_label(r["academic_title"])[1],
                research_field=(r["research_field"] or "").strip() or None,
                classes=r["classes"],
            )
            for r in rows
        ],
    )


# --- Staff ----------------------------------------------------------------------------------

MISSING_FLAGS = """
    array_remove(ARRAY[
        CASE WHEN nullif(trim(email), '') IS NULL THEN 'email' END,
        CASE WHEN nullif(trim(phone), '') IS NULL THEN 'phone' END,
        CASE WHEN date_of_birth IS NULL THEN 'date_of_birth' END,
        CASE WHEN nullif(trim(gender), '') IS NULL THEN 'gender' END,
        CASE WHEN hire_date IS NULL THEN 'hire_date' END,
        CASE WHEN is_lecturer AND nullif(trim(academic_degree), '') IS NULL THEN 'academic_degree' END,
        CASE WHEN is_lecturer AND nullif(trim(research_field), '') IS NULL THEN 'research_field' END
    ], NULL)"""

ALERTS_CTE = """, alerts AS (
    SELECT 'DEPARTED_ACTIVE' AS reason, 1 AS priority, a.employee_id, a.employee_code, a.full_name,
           a.status, a.assignment_id, a.department_name, a.position_name, a.start_date, a.end_date
    FROM asg a WHERE a.asg_status = 'ACTIVE' AND a.is_departed
    UNION ALL
    SELECT 'OVERDUE_ACTIVE', 2, a.employee_id, a.employee_code, a.full_name, a.status,
           a.assignment_id, a.department_name, a.position_name, a.start_date, a.end_date
    FROM asg a WHERE a.asg_status = 'ACTIVE' AND NOT a.is_departed
      AND a.end_date < CAST(:today AS date)
    UNION ALL
    SELECT 'EXPIRING_SOON', 3, a.employee_id, a.employee_code, a.full_name, a.status,
           a.assignment_id, a.department_name, a.position_name, a.start_date, a.end_date
    FROM asg a WHERE a.is_current AND NOT a.is_departed
      AND a.end_date <= CAST(:today AS date) + CAST(:horizon AS int)
      AND NOT EXISTS (SELECT 1 FROM asg n WHERE n.employee_id = a.employee_id
          AND n.assignment_id <> a.assignment_id AND n.asg_status = 'ACTIVE'
          AND n.start_date > a.start_date AND n.start_date <= a.end_date + 1
          AND (n.end_date IS NULL OR n.end_date > a.end_date))
    UNION ALL
    SELECT 'UNASSIGNED', 4, e.employee_id, e.employee_code, e.full_name, e.status,
           NULL, NULL, NULL, NULL, NULL
    FROM emp e WHERE e.is_active AND (SELECT count(*) FROM asg) > 0
      AND NOT EXISTS (SELECT 1 FROM asg a WHERE a.employee_id = e.employee_id AND a.is_current)
)"""


async def staff_overview(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    dataset_id: int | None,
    as_of: date,
) -> HrDashboard:
    """Việc cần làm của phòng: hồ sơ cần bổ sung và phân công cần rà soát."""
    params = {**_params(departments, dataset_id, as_of), "horizon": 60}
    out = await _dashboard(db, "staff", "overview", params, {"dataset_id": dataset_id})
    s = await _one(
        db,
        f"""{ALERTS_CTE}
        SELECT (SELECT count(*) FROM emp) AS total,
            (SELECT count(*) FROM emp WHERE is_active) AS active,
            (SELECT count(*) FROM asg) AS any_assignments,
            (SELECT count(*) FROM emp WHERE cardinality({MISSING_FLAGS}) > 0) AS incomplete,
            (SELECT count(*) FROM alerts WHERE reason = 'UNASSIGNED') AS unassigned,
            (SELECT count(*) FROM alerts WHERE reason = 'EXPIRING_SOON') AS expiring,
            (SELECT count(*) FROM alerts WHERE reason = 'OVERDUE_ACTIVE') AS overdue,
            (SELECT count(*) FROM alerts WHERE reason = 'DEPARTED_ACTIVE') AS departed_active""",
        params,
    )
    status_rows = await _rows(db, "SELECT status AS raw, count(*) AS n FROM emp GROUP BY 1", params)
    known = s["any_assignments"] > 0
    no_assignment_note = None if known else "Chưa có dữ liệu phân công công tác trong phạm vi."
    out.kpis = [
        count_kpi(
            "total_employees",
            "Tổng nhân sự quản lý",
            s["total"],
            "người",
            "Số hồ sơ nhân sự trong phạm vi phòng, gồm cả người đã nghỉ.",
        ),
        count_kpi(
            "active_employees",
            "Đang công tác",
            s["active"],
            "người",
            "Nhân sự có trạng thái đang công tác hoặc đang nghỉ phép.",
        ),
        count_kpi(
            "unassigned_active",
            "Đang công tác chưa có phân công",
            s["unassigned"],
            "người",
            "Nhân sự đang công tác không có phân công nào đang hiệu lực.",
            note=no_assignment_note,
            evaluated=known,
        ),
        count_kpi(
            "assignments_to_review",
            "Phân công cần rà soát",
            s["expiring"] + s["overdue"] + s["departed_active"],
            "phân công",
            "Phân công sắp hết hạn trong 60 ngày chưa có phân công tiếp nối, phân công quá hạn "
            "nhưng vẫn hiệu lực, và phân công của người đã nghỉ.",
            note=no_assignment_note,
            evaluated=known,
        ),
        count_kpi(
            "incomplete_profiles",
            "Hồ sơ cần bổ sung",
            s["incomplete"],
            "người",
            "Hồ sơ thiếu ít nhất một trong: email, số điện thoại, ngày sinh, giới tính, ngày vào "
            "làm; với giảng viên thêm học vị và lĩnh vực nghiên cứu.",
        ),
    ]
    work = [
        ("unassigned", "Chưa có phân công", s["unassigned"]),
        ("expiring", "Phân công sắp hết hạn", s["expiring"]),
        ("overdue", "Phân công quá hạn còn hiệu lực", s["overdue"]),
        ("departed_active", "Đã nghỉ còn phân công", s["departed_active"]),
    ]
    out.charts = [
        chart(
            "employees_by_status",
            "Nhân sự theo trạng thái công tác",
            "donut",
            "người",
            "Toàn bộ hồ sơ nhân sự trong phạm vi, nhóm theo trạng thái hiện tại.",
            grouped(((r["raw"], r["n"]) for r in status_rows), status_label),
        ),
        chart(
            "work_items",
            "Việc cần xử lý",
            "bar",
            "mục",
            "Số người hoặc phân công cần cập nhật, theo từng loại việc.",
            [
                *(
                    [HrChartItem(key=key, label=label, value=value) for key, label, value in work]
                    if known
                    else []
                ),
                HrChartItem(key="incomplete", label="Hồ sơ cần bổ sung", value=s["incomplete"]),
            ],
            note=no_assignment_note,
        ),
    ]
    return out


async def staff_profile_quality(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    dataset_id: int | None,
    as_of: date,
    *,
    limit: int,
    offset: int,
) -> HrProfileQuality:
    """Hồ sơ thiếu thông tin: thiếu trường nào, bao nhiêu người, danh sách cần bổ sung."""
    params = {**_params(departments, dataset_id, as_of), "limit": limit, "offset": offset}
    base = await _dashboard(db, "staff", "profile-quality", params, {"dataset_id": dataset_id})
    s = await _one(
        db,
        f"""SELECT count(*) AS total,
            count(*) FILTER (WHERE cardinality(m) > 0) AS incomplete,
            count(*) FILTER (WHERE 'email' = ANY(m)) AS email,
            count(*) FILTER (WHERE 'phone' = ANY(m)) AS phone,
            count(*) FILTER (WHERE 'date_of_birth' = ANY(m)) AS date_of_birth,
            count(*) FILTER (WHERE 'gender' = ANY(m)) AS gender,
            count(*) FILTER (WHERE 'hire_date' = ANY(m)) AS hire_date,
            count(*) FILTER (WHERE 'academic_degree' = ANY(m)) AS academic_degree,
            count(*) FILTER (WHERE 'research_field' = ANY(m)) AS research_field,
            count(*) FILTER (WHERE is_lecturer) AS lecturers,
            count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM app.employee_qualification eq
                WHERE eq.employee_id = x.employee_id)) AS without_qualification,
            (SELECT count(*) FROM app.employee_qualification eq
                JOIN emp e ON e.employee_id = eq.employee_id) AS qualification_rows
        FROM (SELECT employee_id, is_lecturer, {MISSING_FLAGS} AS m FROM emp) x""",
        params,
    )
    rows = await _rows(
        db,
        f"""SELECT employee_id, employee_code, full_name, status, is_lecturer, m
        FROM (SELECT *, {MISSING_FLAGS} AS m FROM emp) x
        WHERE cardinality(m) > 0
        ORDER BY cardinality(m) DESC, employee_code
        LIMIT :limit OFFSET :offset""",
        params,
    )
    qualifications_known = s["qualification_rows"] > 0
    out = HrProfileQuality(**base.model_dump(), limit=limit, offset=offset, total=s["incomplete"])
    out.kpis = [
        rate_kpi(
            "complete_rate",
            "Hồ sơ đầy đủ thông tin",
            s["total"] - s["incomplete"],
            s["total"],
            "Tỷ lệ hồ sơ không thiếu trường nào trong danh sách cần có.",
        ),
        count_kpi(
            "incomplete_profiles",
            "Hồ sơ cần bổ sung",
            s["incomplete"],
            "người",
            "Hồ sơ thiếu ít nhất một trong: email, số điện thoại, ngày sinh, giới tính, ngày vào "
            "làm; với giảng viên thêm học vị và lĩnh vực nghiên cứu.",
        ),
        count_kpi(
            "without_qualification",
            "Chưa có văn bằng trong hồ sơ",
            s["without_qualification"],
            "người",
            "Nhân sự chưa được ghi nhận văn bằng/chứng chỉ nào.",
            note=None if qualifications_known else "Chưa có dữ liệu văn bằng trong phạm vi.",
            evaluated=qualifications_known,
        ),
        count_kpi(
            "lecturers_missing_degree",
            "Giảng viên chưa có học vị",
            s["academic_degree"],
            "người",
            "Giảng viên chưa cập nhật học vị trong hồ sơ.",
            note=f"Trên tổng {s['lecturers']} hồ sơ giảng viên, kể cả người đã nghỉ."
            if s["lecturers"]
            else None,
        ),
    ]
    out.charts = [
        chart(
            "missing_by_field",
            "Số hồ sơ thiếu theo trường",
            "bar",
            "người",
            "Mỗi cột là số người thiếu trường đó; một người thiếu nhiều trường được đếm ở mỗi cột.",
            [
                HrChartItem(key=key, label=label, value=s[key], share_pct=pct(s[key], s["total"]))
                for key, label in PROFILE_FIELDS.items()
            ],
        )
    ]
    out.items = [
        HrProfileGap(
            employee_id=r["employee_id"],
            employee_code=r["employee_code"],
            full_name=r["full_name"],
            status_label=status_label(r["status"])[1],
            is_lecturer=r["is_lecturer"],
            missing_fields=list(r["m"]),
            missing_labels=[PROFILE_FIELDS[field] for field in r["m"]],
        )
        for r in rows
    ]
    return out


async def assignment_alerts(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    dataset_id: int | None,
    as_of: date,
    *,
    horizon_days: int,
    limit: int,
    offset: int,
    audience: str = "staff",
) -> HrAssignmentAlerts:
    """Phân công cần rà soát, xếp theo mức khẩn cấp, kèm số ngày còn lại."""
    params = {
        **_params(departments, dataset_id, as_of),
        "horizon": horizon_days,
        "limit": limit,
        "offset": offset,
    }
    filters = {"dataset_id": dataset_id, "horizon_days": horizon_days}
    base = await _dashboard(db, audience, "assignment-alerts", params, filters)
    counts = {
        r["reason"]: r["n"]
        for r in await _rows(
            db, ALERTS_CTE + " SELECT reason, count(*) AS n FROM alerts GROUP BY 1", params
        )
    }
    known = (await _one(db, "SELECT count(*) AS n FROM asg", params))["n"] > 0
    rows = await _rows(
        db,
        ALERTS_CTE
        + """ SELECT *, end_date - CAST(:today AS date) AS days_remaining FROM alerts
        ORDER BY priority, end_date NULLS LAST, employee_code, assignment_id
        LIMIT :limit OFFSET :offset""",
        params,
    )
    no_assignment_note = None if known else "Chưa có dữ liệu phân công công tác trong phạm vi."
    out = HrAssignmentAlerts(
        **base.model_dump(),
        horizon_days=horizon_days,
        limit=limit,
        offset=offset,
        total=sum(counts.values()),
    )
    descriptions = {
        "DEPARTED_ACTIVE": "Nhân sự đã nghỉ việc/nghỉ hưu nhưng phân công vẫn ở trạng thái hiệu lực.",
        "OVERDUE_ACTIVE": "Phân công đã qua ngày kết thúc nhưng vẫn ở trạng thái hiệu lực.",
        "EXPIRING_SOON": f"Phân công đang hiệu lực, hết hạn trong {horizon_days} ngày tới và "
        "chưa có phân công tiếp nối.",
        "UNASSIGNED": "Nhân sự đang công tác không có phân công nào đang hiệu lực.",
    }
    out.kpis = [
        count_kpi(
            reason.lower(),
            ALERT_LABELS[reason],
            counts.get(reason, 0),
            "người" if reason == "UNASSIGNED" else "phân công",
            descriptions[reason],
            note=no_assignment_note,
            evaluated=known,
        )
        for reason in ("DEPARTED_ACTIVE", "OVERDUE_ACTIVE", "EXPIRING_SOON", "UNASSIGNED")
    ]
    out.charts = [
        chart(
            "alerts_by_type",
            "Phân công cần rà soát theo loại",
            "bar",
            "mục",
            "Số mục cần rà soát theo từng loại, xếp theo mức khẩn cấp.",
            [
                HrChartItem(key=reason, label=label, value=counts.get(reason, 0))
                for reason, label in ALERT_LABELS.items()
            ],
            note=no_assignment_note,
            evaluated=known,
        )
    ]
    out.items = [
        HrAssignmentAlert(
            reason_code=r["reason"],
            reason_label=ALERT_LABELS[r["reason"]],
            employee_id=r["employee_id"],
            employee_code=r["employee_code"],
            full_name=r["full_name"],
            status_label=status_label(r["status"])[1],
            assignment_id=r["assignment_id"],
            department_name=r["department_name"],
            position_name=r["position_name"],
            start_date=r["start_date"],
            end_date=r["end_date"],
            days_remaining=r["days_remaining"],
        )
        for r in rows
    ]
    return out
