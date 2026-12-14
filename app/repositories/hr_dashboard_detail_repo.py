"""Phân tích sâu cho 3 màn nhân sự của HR_MANAGER: tháp tuổi, trình độ theo nhóm,
khối lượng giảng dạy, ma trận đơn vị và biến động phân công theo tháng.

Dùng chung phạm vi và nhãn với `hr_dashboard_repo`.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.hr_dashboard_repo import (
    LEVEL_NOTE,
    LEVELS,
    SEMESTER_CTE,
    _dashboard,
    _one,
    _params,
    _rows,
    chart,
    count_kpi,
    degree_label,
    employee_levels,
    gender_label,
    level_label,
    pct,
    rate_kpi,
)
from app.shared.hr_dashboard import (
    HrChartItem,
    HrDashboard,
    HrKpi,
    HrTable,
    HrTableColumn,
    HrTableRow,
    HrTeachingLoad,
    HrTeachingRow,
)

AGE_BANDS = ("Dưới 30", "30-34", "35-39", "40-44", "45-49", "50-54", "55-59", "Từ 60")
GENDERS = (("female", "Nữ"), ("male", "Nam"), ("unknown", "Chưa cập nhật"))
STAFF_TYPES = (("lecturer", "Giảng viên"), ("staff", "Nhân viên, chuyên viên"))
POSITION_LEVELS = (
    ("leadership", "Lãnh đạo"),
    ("management", "Quản lý"),
    ("academic", "Giảng dạy"),
    ("staff", "Chuyên viên, nhân viên"),
    ("unknown", "Chưa phân loại"),
)
CREDIT_BANDS = ("Chưa đứng lớp", "1-3 tín chỉ", "4-6 tín chỉ", "7-9 tín chỉ", "Từ 10 tín chỉ")
DEGREE_ORDER = {"doctor_science": 0, "doctor": 1, "master": 2, "bachelor": 3, "unknown": 4}
NOT_COUNTED_ENROLLMENTS = ["CANCELLED", "CANCELED", "DROPPED", "WITHDRAWN", "REJECTED"]


def age_band(age: int) -> str:
    if age < 30:
        return AGE_BANDS[0]
    if age >= 60:
        return AGE_BANDS[-1]
    return AGE_BANDS[1 + (age - 30) // 5]


def credit_band(credits: int) -> str:
    if credits <= 0:
        return CREDIT_BANDS[0]
    if credits >= 10:
        return CREDIT_BANDS[4]
    return CREDIT_BANDS[1 + (credits - 1) // 3]


def average(values: list[int | float]) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


def cross_table(
    table_id: str,
    title: str,
    description: str,
    row_header: str,
    unit_label: str,
    row_keys: tuple[tuple[str, str], ...],
    column_keys: tuple[tuple[str, str], ...],
    cells: dict[tuple[str, str], int],
    *,
    drop_empty_columns: tuple[str, ...] = ("unknown",),
    note: str | None = None,
    evaluated: bool = True,
    extras: dict[str, dict[str, int | float | str | None]] | None = None,
    extra_columns: tuple[tuple[str, str], ...] = (),
) -> HrTable:
    """Dựng bảng chéo; bỏ cột 'chưa phân loại' nếu cột đó trống để bảng gọn."""
    columns = [
        (key, label)
        for key, label in column_keys
        if key not in drop_empty_columns or any(cells.get((row, key)) for row, _ in row_keys)
    ]
    rows = [
        HrTableRow(
            key=row_key,
            label=row_label,
            values=[cells.get((row_key, key), 0) for key, _ in columns],
            total=sum(cells.get((row_key, key), 0) for key, _ in columns),
            extra=(extras or {}).get(row_key, {}),
        )
        for row_key, row_label in row_keys
    ]
    has_data = any(row.total for row in rows)
    return HrTable(
        table_id=table_id,
        title=title,
        description=description,
        row_header=row_header,
        unit_label=unit_label,
        availability_status="AVAILABLE"
        if evaluated and has_data
        else "NOT_EVALUATED"
        if not evaluated
        else "NO_DATA",
        columns=[HrTableColumn(key=key, label=label) for key, label in columns],
        rows=rows if evaluated else [],
        extra_columns=[HrTableColumn(key=key, label=label) for key, label in extra_columns],
        note=note,
    )


async def _levels(db: AsyncSession, params: dict) -> tuple[dict[int, str], bool]:
    """Bậc đào tạo cao nhất của nhân sự đang công tác và việc có dữ liệu văn bằng hay không."""
    rows = await _rows(
        db,
        """SELECT e.employee_id, 'q' AS source, qu.qualification_type AS raw
        FROM app.employee_qualification eq
        JOIN emp e ON e.employee_id = eq.employee_id AND e.is_active
        JOIN app.qualification qu ON qu.qualification_id = eq.qualification_id
        UNION ALL
        SELECT employee_id, 'd', academic_degree FROM emp WHERE is_active AND is_lecturer""",
        params,
    )
    levels = employee_levels(
        ((r["employee_id"], r["raw"]) for r in rows if r["source"] == "q"),
        ((r["employee_id"], r["raw"]) for r in rows if r["source"] == "d"),
    )
    return levels, any(r["source"] == "q" for r in rows)


async def _people(db: AsyncSession, params: dict) -> list[dict[str, Any]]:
    """Nhân sự đang công tác kèm tuổi tròn năm (None nếu thiếu ngày sinh)."""
    return await _rows(
        db,
        """SELECT employee_id, gender, is_lecturer,
            date_part('year', age(CAST(:today AS date), date_of_birth))::int AS age
        FROM emp WHERE is_active""",
        params,
    )


# --- Cơ cấu nhân sự -------------------------------------------------------------------------


async def workforce_age_gender(
    db: AsyncSession, departments: tuple[int, ...] | None, dataset_id: int | None, as_of: date
) -> HrDashboard:
    """Tháp tuổi: nhóm tuổi 5 năm theo giới tính và theo loại nhân sự."""
    params = _params(departments, dataset_id, as_of)
    out = await _dashboard(
        db, "manager", "workforce-age-gender", params, {"dataset_id": dataset_id}
    )
    people = await _people(db, params)
    by_gender: dict[tuple[str, str], int] = defaultdict(int)
    by_type: dict[tuple[str, str], int] = defaultdict(int)
    ages: dict[str, list[int]] = defaultdict(list)
    no_dob = 0
    for person in people:
        kind = "lecturer" if person["is_lecturer"] else "staff"
        gender = gender_label(person["gender"])[0]
        if person["age"] is None:
            no_dob += 1
            continue
        band = age_band(person["age"])
        by_gender[(band, gender if gender in {"female", "male"} else "unknown")] += 1
        by_type[(band, kind)] += 1
        ages["all"].append(person["age"])
        ages[kind].append(person["age"])
        ages[gender].append(person["age"])
    known = len(ages["all"])
    young = sum(1 for age in ages["all"] if age < 35)
    near_retirement = sum(1 for age in ages["all"] if age >= 55)
    bands = tuple((band, band) for band in AGE_BANDS)
    note = f"Không tính {no_dob} người chưa có ngày sinh." if no_dob else None
    out.kpis = [
        count_kpi(
            "average_age",
            "Tuổi trung bình",
            average(ages["all"]),
            "tuổi",
            "Tuổi trung bình của nhân sự đang công tác có ngày sinh.",
            note=note,
            evaluated=bool(known),
        ),
        count_kpi(
            "average_age_lecturers",
            "Tuổi trung bình giảng viên",
            average(ages["lecturer"]),
            "tuổi",
            "Tuổi trung bình của giảng viên đang công tác có ngày sinh.",
            evaluated=bool(ages["lecturer"]),
        ),
        count_kpi(
            "average_age_staff",
            "Tuổi trung bình nhân viên",
            average(ages["staff"]),
            "tuổi",
            "Tuổi trung bình của nhân viên, chuyên viên (không phải giảng viên) đang công tác.",
            evaluated=bool(ages["staff"]),
        ),
        rate_kpi(
            "under_35_rate",
            "Nhân sự dưới 35 tuổi",
            young,
            known,
            "Tỷ lệ nhân sự đang công tác dưới 35 tuổi trên số người có ngày sinh.",
        ),
        rate_kpi(
            "over_55_rate",
            "Nhân sự từ 55 tuổi",
            near_retirement,
            known,
            "Tỷ lệ nhân sự đang công tác từ 55 tuổi trở lên — nhóm sẽ nghỉ hưu trong vài năm tới.",
        ),
    ]
    out.tables = [
        cross_table(
            "age_by_gender",
            "Tháp tuổi theo giới tính",
            "Số nhân sự đang công tác theo nhóm tuổi 5 năm và giới tính.",
            "Nhóm tuổi",
            "người",
            bands,
            GENDERS,
            by_gender,
            note=note,
        ),
        cross_table(
            "age_by_staff_type",
            "Nhóm tuổi theo loại nhân sự",
            "Số giảng viên và nhân viên, chuyên viên đang công tác theo nhóm tuổi.",
            "Nhóm tuổi",
            "người",
            bands,
            STAFF_TYPES,
            by_type,
            note=note,
        ),
    ]
    out.charts = [
        chart(
            "average_age_by_gender",
            "Tuổi trung bình theo giới tính",
            "bar",
            "tuổi",
            "Tuổi trung bình của nhân sự đang công tác theo giới tính.",
            [
                HrChartItem(key=key, label=label, value=average(ages[key]) or 0)
                for key, label in GENDERS[:2]
                if ages[key]
            ],
        )
    ]
    return out


async def workforce_qualification_mix(
    db: AsyncSession, departments: tuple[int, ...] | None, dataset_id: int | None, as_of: date
) -> HrDashboard:
    """Trình độ cao nhất theo loại nhân sự và theo giới tính."""
    params = _params(departments, dataset_id, as_of)
    out = await _dashboard(
        db, "manager", "workforce-qualification-mix", params, {"dataset_id": dataset_id}
    )
    people = await _people(db, params)
    levels, known = await _levels(db, params)
    by_type: dict[tuple[str, str], int] = defaultdict(int)
    by_gender: dict[tuple[str, str], int] = defaultdict(int)
    lecturers = lecturers_master = doctors = female_doctors = master_plus = 0
    for person in people:
        level = levels.get(person["employee_id"], "none")
        kind = "lecturer" if person["is_lecturer"] else "staff"
        gender = gender_label(person["gender"])[0]
        by_type[(level, kind)] += 1
        by_gender[(level, gender if gender in {"female", "male"} else "unknown")] += 1
        if level in {"doctor", "master"}:
            master_plus += 1
        if level == "doctor":
            doctors += 1
            female_doctors += gender == "female"
        if kind == "lecturer":
            lecturers += 1
            lecturers_master += level in {"doctor", "master"}
    note = None if known else "Chưa có dữ liệu văn bằng trong phạm vi."
    out.kpis = [
        rate_kpi(
            "doctor_share",
            "Nhân sự có trình độ Tiến sĩ",
            doctors,
            len(people),
            "Tỷ lệ nhân sự đang công tác có bậc cao nhất là Tiến sĩ.",
            note=note,
            evaluated=known,
        ),
        rate_kpi(
            "master_plus_share",
            "Nhân sự từ Thạc sĩ trở lên",
            master_plus,
            len(people),
            "Tỷ lệ nhân sự đang công tác có bậc cao nhất là Thạc sĩ hoặc Tiến sĩ.",
            note=note,
            evaluated=known,
        ),
        rate_kpi(
            "lecturer_master_plus",
            "Giảng viên đạt chuẩn trình độ",
            lecturers_master,
            lecturers,
            "Tỷ lệ giảng viên đang công tác có bằng Thạc sĩ trở lên — trình độ tối thiểu của "
            "giảng viên giảng dạy trình độ đại học theo Luật Giáo dục đại học.",
            note=f"{lecturers - lecturers_master} giảng viên chưa đạt Thạc sĩ."
            if known and lecturers > lecturers_master
            else note,
            evaluated=known,
        ),
        rate_kpi(
            "female_doctor_share",
            "Nữ trong số Tiến sĩ",
            female_doctors,
            doctors,
            "Tỷ lệ nữ trong số nhân sự đang công tác có trình độ Tiến sĩ.",
            note=note,
            evaluated=known,
        ),
    ]
    level_rows = tuple(LEVELS)
    level_note = LEVEL_NOTE if known else note
    out.tables = [
        cross_table(
            "level_by_staff_type",
            "Trình độ theo loại nhân sự",
            "Bậc đào tạo cao nhất của nhân sự đang công tác, tách giảng viên và nhân viên.",
            "Trình độ cao nhất",
            "người",
            level_rows,
            STAFF_TYPES,
            by_type,
            note=level_note,
            evaluated=known,
        ),
        cross_table(
            "level_by_gender",
            "Trình độ theo giới tính",
            "Bậc đào tạo cao nhất của nhân sự đang công tác theo giới tính.",
            "Trình độ cao nhất",
            "người",
            level_rows,
            GENDERS,
            by_gender,
            note=level_note,
            evaluated=known,
        ),
    ]
    return out


# --- Đội ngũ giảng viên ----------------------------------------------------------------------

LOAD_CTE = """, load AS (
    SELECT cl.lecturer_id AS employee_id, count(*) AS classes,
           sum(co.credit_hours)::int AS credits, sum(coalesce(en.students, 0))::int AS students
    FROM (SELECT DISTINCT lecturer_id, class_id FROM app.class_lecturer) cl
    JOIN app."class" c ON c.class_id = cl.class_id
    JOIN sem ON sem.semester_id = c.semester_id
    JOIN app.course co ON co.course_id = c.course_id
    LEFT JOIN (
        SELECT class_id, count(*) AS students FROM app.enrollment
        WHERE NOT upper(trim(enrollment_status)) = ANY(CAST(:not_counted AS text[]))
        GROUP BY 1
    ) en ON en.class_id = c.class_id
    GROUP BY 1
)"""


async def lecturer_teaching_load(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    dataset_id: int | None,
    as_of: date,
    *,
    semester_code: str | None,
    limit: int,
    offset: int,
) -> HrTeachingLoad:
    """Khối lượng giảng dạy của từng giảng viên trong học kỳ: lớp, tín chỉ, sinh viên."""
    params = {
        **_params(departments, dataset_id, as_of),
        "semester_code": semester_code,
        "not_counted": NOT_COUNTED_ENROLLMENTS,
    }
    base = await _dashboard(
        db,
        "manager",
        "lecturers-teaching-load",
        params,
        {"dataset_id": dataset_id, "semester_code": semester_code},
    )
    head = await _one(
        db,
        SEMESTER_CTE
        + LOAD_CTE
        + """ SELECT (SELECT semester_code FROM sem) AS semester,
            (SELECT count(*) FROM load) AS any_load""",
        params,
    )
    rows = await _rows(
        db,
        SEMESTER_CTE
        + LOAD_CTE
        + """ SELECT e.employee_id, e.employee_code, e.full_name, e.academic_degree,
            coalesce(l.classes, 0) AS classes, coalesce(l.credits, 0) AS credits,
            coalesce(l.students, 0) AS students
        FROM emp e LEFT JOIN load l ON l.employee_id = e.employee_id
        WHERE e.is_active AND e.is_lecturer
        ORDER BY credits DESC, students DESC, e.employee_code""",
        params,
    )
    semester = head["semester"]
    known = head["any_load"] > 0
    if semester:
        base.meta.applied_filters["semester_code"] = semester
    in_semester = f" trong học kỳ {semester}" if semester else ""
    note = (
        None
        if known
        else f"Chưa có dữ liệu phân công giảng dạy của học kỳ {semester}."
        if semester
        else "Không tìm thấy học kỳ để tính khối lượng giảng dạy."
    )
    out = HrTeachingLoad(
        **base.model_dump(),
        semester_code=semester,
        limit=limit,
        offset=offset,
        total=len(rows),
    )
    teaching = [r for r in rows if r["classes"]]
    credits = [r["credits"] for r in teaching]
    bands: dict[str, int] = defaultdict(int)
    by_degree: dict[str, list[int]] = defaultdict(list)
    degree_names: dict[str, str] = {}
    for r in rows:
        bands[credit_band(r["credits"])] += 1
        key, label = degree_label(r["academic_degree"])
        degree_names[key] = label
        if r["classes"]:
            by_degree[key].append(r["credits"])
    out.kpis = [
        rate_kpi(
            "teaching_lecturers",
            "Giảng viên đứng lớp",
            len(teaching),
            len(rows),
            f"Giảng viên đang công tác được phân công ít nhất một lớp{in_semester}.",
            note=note,
            evaluated=known,
        ),
        count_kpi(
            "average_credits",
            "Tín chỉ trung bình mỗi người",
            average(credits),
            "tín chỉ",
            f"Tổng tín chỉ các lớp được phân công{in_semester}, chia cho số giảng viên đứng lớp.",
            note=note,
            evaluated=known and bool(credits),
        ),
        count_kpi(
            "max_credits",
            "Tín chỉ cao nhất một người",
            max(credits) if credits else None,
            "tín chỉ",
            f"Tổng tín chỉ lớn nhất của một giảng viên{in_semester}.",
            note=note,
            evaluated=known and bool(credits),
        ),
        count_kpi(
            "students_taught",
            "Lượt sinh viên được giảng dạy",
            sum(r["students"] for r in teaching),
            "lượt",
            "Tổng số lượt đăng ký (không tính đã hủy/rút) của các lớp do giảng viên phụ trách; "
            "một sinh viên học nhiều lớp được tính nhiều lượt.",
            note=note,
            evaluated=known,
        ),
    ]
    out.charts = [
        chart(
            "lecturers_by_credit_load",
            "Phân bố khối lượng giảng dạy",
            "bar",
            "người",
            f"Số giảng viên đang công tác theo tổng tín chỉ được phân công{in_semester}.",
            [HrChartItem(key=band, label=band, value=bands.get(band, 0)) for band in CREDIT_BANDS],
            note=note,
            evaluated=known,
        ),
        chart(
            "average_credits_by_degree",
            "Tín chỉ trung bình theo học vị",
            "bar",
            "tín chỉ",
            f"Tín chỉ trung bình của giảng viên đứng lớp{in_semester}, theo học vị.",
            [
                HrChartItem(
                    key=key,
                    label=degree_names[key],
                    value=average(values) or 0,
                    extra={"lecturers": len(values)},
                )
                for key, values in sorted(
                    by_degree.items(), key=lambda item: DEGREE_ORDER.get(item[0], 9)
                )
            ],
            note=note,
            evaluated=known,
        ),
    ]
    out.warnings.append(
        "Lớp có nhiều giảng viên cùng phụ trách được tính đủ tín chỉ cho mỗi người."
    )
    out.items = [
        HrTeachingRow(
            employee_id=r["employee_id"],
            employee_code=r["employee_code"],
            full_name=r["full_name"],
            degree_label=degree_label(r["academic_degree"])[1],
            classes=r["classes"],
            credits=r["credits"],
            students=r["students"],
        )
        for r in rows[offset : offset + limit]
    ]
    return out


# --- Phân bổ nhân sự -------------------------------------------------------------------------


async def organization_matrix(
    db: AsyncSession, departments: tuple[int, ...] | None, dataset_id: int | None, as_of: date
) -> HrDashboard:
    """Ma trận đơn vị theo cấp chức vụ, kèm tỷ lệ nữ, tuổi trung bình, tỷ lệ Tiến sĩ mỗi đơn vị."""
    params = _params(departments, dataset_id, as_of)
    out = await _dashboard(db, "manager", "organization-matrix", params, {"dataset_id": dataset_id})
    rows = await _rows(
        db,
        """SELECT DISTINCT a.department_code, a.department_name, a.position_level, a.employee_id
        FROM asg a WHERE a.is_current AND a.is_active""",
        params,
    )
    people = {p["employee_id"]: p for p in await _people(db, params)}
    levels, known_levels = await _levels(db, params)
    units: dict[str, str] = {}
    unit_people: dict[str, set[int]] = defaultdict(set)
    cells: dict[tuple[str, str], set[int]] = defaultdict(set)
    leaders: set[int] = set()
    for r in rows:
        unit = str(r["department_code"])
        units[unit] = str(r["department_name"])
        level = level_label(r["position_level"])[0]
        unit_people[unit].add(r["employee_id"])
        cells[(unit, level)].add(r["employee_id"])
        if level in {"leadership", "management"}:
            leaders.add(r["employee_id"])
    extras: dict[str, dict[str, int | float | str | None]] = {}
    for unit, members in unit_people.items():
        genders = [gender_label(people[m]["gender"])[0] for m in members if m in people]
        known_gender = [g for g in genders if g in {"female", "male"}]
        ages = [people[m]["age"] for m in members if m in people and people[m]["age"] is not None]
        extras[unit] = {
            "female_pct": pct(known_gender.count("female"), len(known_gender)),
            "average_age": average(ages),
            "doctor_pct": pct(sum(levels.get(m) == "doctor" for m in members), len(members))
            if known_levels
            else None,
        }
    ordered = tuple(sorted(units.items(), key=lambda item: (-len(unit_people[item[0]]), item[1])))
    leader_genders = [gender_label(people[m]["gender"])[0] for m in leaders if m in people]
    leader_known = [g for g in leader_genders if g in {"female", "male"}]
    leader_ages = [
        people[m]["age"] for m in leaders if m in people and people[m]["age"] is not None
    ]
    assigned = len(set().union(*unit_people.values())) if unit_people else 0
    known = bool(rows)
    no_assignment = None if known else "Chưa có dữ liệu phân công công tác trong phạm vi."
    out.kpis = [
        count_kpi(
            "units",
            "Đơn vị có nhân sự",
            len(units),
            "đơn vị",
            "Số đơn vị có ít nhất một người có phân công đang hiệu lực.",
            note=no_assignment,
            evaluated=known,
        ),
        count_kpi(
            "assigned_people",
            "Người có phân công",
            assigned,
            "người",
            "Số nhân sự đang công tác có phân công đang hiệu lực, mỗi người tính một lần.",
            note=no_assignment,
            evaluated=known,
        ),
        rate_kpi(
            "female_leaders",
            "Nữ giữ chức lãnh đạo, quản lý",
            leader_known.count("female"),
            len(leader_known),
            "Tỷ lệ nữ trong số người đang giữ chức vụ cấp lãnh đạo hoặc quản lý (có giới tính).",
            note=no_assignment,
            evaluated=known,
        ),
        count_kpi(
            "average_leader_age",
            "Tuổi trung bình lãnh đạo, quản lý",
            average(leader_ages),
            "tuổi",
            "Tuổi trung bình của người đang giữ chức vụ cấp lãnh đạo hoặc quản lý.",
            note=no_assignment,
            evaluated=known and bool(leader_ages),
        ),
    ]
    out.tables = [
        cross_table(
            "unit_by_position_level",
            "Đơn vị theo cấp chức vụ",
            "Số người có phân công đang hiệu lực ở từng đơn vị, theo cấp chức vụ đảm nhiệm. "
            "Cột Tổng đếm mỗi người một lần trong đơn vị.",
            "Đơn vị",
            "người",
            ordered,
            POSITION_LEVELS,
            {key: len(members) for key, members in cells.items()},
            note=no_assignment,
            evaluated=known,
            extras=extras,
            extra_columns=(
                ("female_pct", "Tỷ lệ nữ (%)"),
                ("average_age", "Tuổi TB"),
                ("doctor_pct", "Tiến sĩ (%)"),
            ),
        )
    ]
    # Tổng mỗi hàng là số người duy nhất của đơn vị, không phải tổng các ô (người kiêm nhiều cấp).
    for row in out.tables[0].rows:
        row.total = len(unit_people[row.key])
    out.warnings.append(
        "Người giữ nhiều cấp chức vụ trong cùng đơn vị được đếm ở mỗi cấp; cột Tổng đếm một lần."
    )
    return out


def _month_keys(as_of: date, months: int, *, forward: bool) -> list[date]:
    start = date(as_of.year, as_of.month, 1)
    keys = []
    for step in range(months):
        offset = step if forward else -(months - 1 - step)
        index = start.year * 12 + start.month - 1 + offset
        keys.append(date(index // 12, index % 12 + 1, 1))
    return keys


def _month_label(month: date) -> str:
    return f"{month.month:02d}/{month.year}"


async def organization_timeline(
    db: AsyncSession,
    departments: tuple[int, ...] | None,
    dataset_id: int | None,
    as_of: date,
    *,
    months: int,
) -> HrDashboard:
    """Phân công bắt đầu / kết thúc theo tháng đã qua và lịch hết hạn các tháng tới."""
    params = _params(departments, dataset_id, as_of)
    past = _month_keys(as_of, months, forward=False)
    upcoming = _month_keys(as_of, months, forward=True)
    out = await _dashboard(
        db,
        "manager",
        "organization-timeline",
        params,
        {"dataset_id": dataset_id, "months": months},
    )
    rows = await _rows(
        db,
        """SELECT 'start' AS kind, date_trunc('month', start_date)::date AS month, count(*) AS n
        FROM asg WHERE start_date BETWEEN CAST(:first AS date) AND CAST(:today AS date) GROUP BY 2
        UNION ALL
        SELECT 'end', date_trunc('month', end_date)::date, count(*)
        FROM asg WHERE end_date BETWEEN CAST(:first AS date) AND CAST(:today AS date) GROUP BY 2
        UNION ALL
        SELECT 'expire', date_trunc('month', end_date)::date, count(*)
        FROM asg WHERE asg_status = 'ACTIVE' AND end_date > CAST(:today AS date)
          AND end_date < CAST(:until AS date) GROUP BY 2""",
        {
            **params,
            "first": past[0],
            "until": date(
                (upcoming[-1].year * 12 + upcoming[-1].month) // 12,
                (upcoming[-1].year * 12 + upcoming[-1].month) % 12 + 1,
                1,
            ),
        },
    )
    known = (await _one(db, "SELECT count(*) AS n FROM asg", params))["n"] > 0
    counts: dict[tuple[str, date], int] = {(r["kind"], r["month"]): r["n"] for r in rows}
    started = sum(counts.get(("start", m), 0) for m in past)
    ended = sum(counts.get(("end", m), 0) for m in past)
    expiring = sum(counts.get(("expire", m), 0) for m in upcoming)
    no_assignment = None if known else "Chưa có dữ liệu phân công công tác trong phạm vi."
    period = f"{months} tháng qua"
    out.kpis = [
        count_kpi(
            "started",
            f"Phân công mới ({period})",
            started,
            "phân công",
            f"Số phân công có ngày bắt đầu trong {period}, tính cả tháng hiện tại.",
            note=no_assignment,
            evaluated=known,
        ),
        count_kpi(
            "ended",
            f"Phân công kết thúc ({period})",
            ended,
            "phân công",
            f"Số phân công có ngày kết thúc trong {period}, đến hôm nay.",
            note=no_assignment,
            evaluated=known,
        ),
        HrKpi(
            key="net_change",
            label="Chênh lệch mới - kết thúc",
            value=started - ended if known else None,
            unit_label="phân công",
            availability_status="AVAILABLE" if known else "NOT_EVALUATED",
            description="Phân công mới trừ phân công kết thúc trong cùng kỳ; số dương là tăng.",
            note=no_assignment,
        ),
        count_kpi(
            "expiring",
            f"Sắp hết hạn ({months} tháng tới)",
            expiring,
            "phân công",
            f"Phân công còn hiệu lực có ngày kết thúc trong {months} tháng tới.",
            note=no_assignment,
            evaluated=known,
        ),
    ]
    out.tables = [
        cross_table(
            "assignments_by_month",
            "Biến động phân công theo tháng",
            "Số phân công bắt đầu và kết thúc trong từng tháng.",
            "Tháng",
            "phân công",
            tuple((m.isoformat()[:7], _month_label(m)) for m in past),
            (("start", "Bắt đầu"), ("end", "Kết thúc")),
            {
                (m.isoformat()[:7], kind): counts.get((kind, m), 0)
                for m in past
                for kind in ("start", "end")
            },
            note=no_assignment,
            evaluated=known,
        )
    ]
    out.tables[0].show_total = False
    out.charts = [
        chart(
            "expiring_by_month",
            "Lịch hết hạn phân công",
            "bar",
            "phân công",
            f"Số phân công còn hiệu lực sẽ hết hạn trong từng tháng của {months} tháng tới.",
            [
                HrChartItem(
                    key=m.isoformat()[:7],
                    label=_month_label(m),
                    value=counts.get(("expire", m), 0),
                )
                for m in upcoming
            ],
            note=no_assignment,
            evaluated=known,
        )
    ]
    return out
