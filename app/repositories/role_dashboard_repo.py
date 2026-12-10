"""Scoped dashboard queries. No global people totals are inferred from Gold row counts.

All SQL fragments are server-owned constants. User input is bound, including
pagination and dates. Dataset ownership is independent of workplace membership.
"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi.encoders import jsonable_encoder
from sqlalchemy import text

from app.core.exceptions import AppException
from app.modules.dashboard.role_catalog import supported_filters
from app.modules.dashboard.role_schemas import DashboardMeta, RoleDashboardResponse
from app.shared.stats_contracts import StatChart, StatChartPoint, StatKpiCard, pct


def owned(alias, entity, key):
    """An EXISTS semi-join prevents duplication from multiple source identities."""
    return f"""EXISTS (
        SELECT 1 FROM app.gold_record_identity ri
        JOIN app.gold_job gj ON gj.job_id=ri.last_gold_job_id
        JOIN allowed_sources ds ON ds.dataset_id=gj.dataset_id
        WHERE ri.entity='{entity}' AND ri.target_key->>'{key}'=CAST({alias}.{key} AS text)
    )"""


SOURCE_CTE = """allowed_sources AS (
    SELECT dataset_id, dataset_code, dataset_name, domain FROM app.dataset
    WHERE status='ACTIVE' AND domain=ANY(CAST(:domains AS text[]))
      AND (CAST(:departments AS bigint[]) IS NULL OR owner_department_id=ANY(CAST(:departments AS bigint[])))
      AND (CAST(:dataset_id AS bigint) IS NULL OR dataset_id=:dataset_id)
)"""


async def rows(db, sql, params):
    return [dict(r) for r in (await db.execute(text(sql), params)).mappings()]


def metric(key, label, value, unit="record", *, numerator=None, denominator=None, note=None):
    if denominator is not None:
        value = pct(numerator, denominator)
        note = f"Tử số={numerator}; mẫu số={denominator}. " + (note or "")
        unit = "percent"
    return StatKpiCard(key=key, label=label, value=value, unit=unit, unit_label=unit,
                       availability_status="AVAILABLE" if value is not None else "NOT_EVALUATED", note=note,
                       numerator=numerator, denominator=denominator)


def chart(key, label, data, *, unit="record", value="count", dimension="key", title="label"):
    return StatChart(chart_id=key, title=label, chart_type="bar", counting_unit=unit,
                     unit_label=unit, data_source="scoped operational projection",
                     availability_status="AVAILABLE" if data else "NO_DATA",
                     items=[StatChartPoint(key=str(r[dimension]) if r.get(dimension) is not None else None,
                                          label=str(r.get(title) or "Chưa xác định"), value=r[value]) for r in data])


# Business records synced from Gold, each counted once however many files published it.
# (key, label, unit, table, identity entity, identity key) — all server-owned constants.
PUBLISHED_COUNTS = {
    "academic": (
        ("students", "Sinh viên", "student", "app.student", "student", "student_id"),
        ("programs", "Chương trình đào tạo", "program", "app.program", "program", "program_id"),
        ("courses", "Học phần", "course", "app.course", "course", "course_id"),
        ("classes", "Lớp học phần", "class", 'app."class"', "class", "class_id"),
        ("enrollments", "Lượt đăng ký học phần", "enrollment", "app.enrollment", "enrollment", "enrollment_id"),
    ),
    "admissions": (
        ("applicants", "Thí sinh", "applicant", "app.applicant", "applicant", "applicant_id"),
        ("applications", "Hồ sơ xét tuyển", "application", "app.admission", "admission", "admission_id"),
    ),
    "hr": (
        ("employees", "Nhân sự", "employee", "app.employee", "employee", "employee_id"),
        ("lecturers", "Giảng viên", "lecturer", "app.lecturer", "lecturer", "employee_id"),
    ),
}


async def published_counts(db, domains, dataset_id=None):
    """Counts of published business records per PUBLISHED_COUNTS key, for the given domains."""
    selects = [
        f"(SELECT count(*) FROM {table} t WHERE {owned('t', entity, key)}) AS {name}"
        for domain in domains for name, _, _, table, entity, key in PUBLISHED_COUNTS[domain]
    ]
    params = {"domains": list(domains), "departments": None, "dataset_id": dataset_id}
    return (await rows(db, "WITH " + SOURCE_CTE + " SELECT " + ",".join(selects), params))[0]


async def read(db, *, audience, domain, report, role, departments, filters):
    allowed = supported_filters(audience, domain, report)
    provided = filters.model_dump(mode="json", exclude_unset=True, exclude_none=True)
    invalid = set(provided) - allowed
    if invalid:
        raise AppException("Bộ lọc không áp dụng cho báo cáo: " + ", ".join(sorted(invalid)), code="UNSUPPORTED_DASHBOARD_FILTER", status_code=422)
    selected_domain = report if audience == "viewer" and report in {"hr", "academic", "admissions"} else domain
    params = filters.model_dump()
    params.update(domains=[selected_domain] if selected_domain != "university" else ["academic", "admissions", "hr"],
                  departments=list(departments) if departments is not None else None)
    sources = await rows(db, "WITH " + SOURCE_CTE + " SELECT * FROM allowed_sources ORDER BY dataset_id", params)
    if filters.dataset_id and not sources:
        raise AppException("Không tìm thấy dataset trong phạm vi được phép", code="DATASET_NOT_FOUND", status_code=404)
    response = RoleDashboardResponse(meta=DashboardMeta(
        role=role, domain=selected_domain, report=report,
        data_layer="PUBLISHED" if audience == "viewer" else "OPERATIONAL",
        data_state="READY" if sources else "NO_SOURCE", generated_at=datetime.now(UTC),
        applied_filters={k: v for k, v in filters.model_dump(mode="json").items() if k in allowed and v is not None},
        source_dataset_ids=[s["dataset_id"] for s in sources],
    ))
    if not sources:
        return response
    if audience == "viewer":
        return await published(db, params, response)
    response.meta.warnings.append("Số liệu nghiệp vụ hiện hành trong phạm vi nguồn; không phải snapshot lịch sử hay số liệu Gold đã chốt.")
    if domain == "academic" and filters.semester_code and filters.academic_year:
        match = await rows(db, "SELECT 1 FROM app.semester WHERE semester_code=:semester_code AND academic_year=:academic_year", params)
        if not match:
            raise AppException("Học kỳ không thuộc năm học đã chọn", code="INVALID_ACADEMIC_PERIOD", status_code=422)
    if report in {"data-readiness", "data-confidence"}:
        return await readiness(db, params, response)
    if domain == "admissions":
        return await admissions(db, params, response)
    if domain == "academic":
        return await academic(db, params, response)
    return await hr(db, params, response)


ADMISSIONS_CTE = SOURCE_CTE + ", apps AS (" + f"""
    SELECT a.*, mj.major_code, mj.major_name, p.program_code, p.program_name,
           ay.year_label, am.method_code, am.method_name,
           upper(trim(a.admission_status)) AS result_status,
           upper(trim(a.enrollment_status)) AS confirmation_status
    FROM app.admission a
    JOIN app.program p ON p.program_id=a.program_id
    JOIN app.major mj ON mj.major_id=p.major_id
    JOIN app.admission_year ay ON ay.admission_year_id=a.admission_year_id
    JOIN app.admission_method am ON am.admission_method_id=a.admission_method_id
    WHERE {owned('a', 'admission', 'admission_id')}
      AND (CAST(:year_label AS text) IS NULL OR ay.year_label=:year_label)
      AND (CAST(:major_code AS text) IS NULL OR mj.major_code=:major_code)
      AND (CAST(:method_code AS text) IS NULL OR am.method_code=:method_code)
      AND (CAST(:application_from AS date) IS NULL OR a.application_date>=:application_from)
      AND (CAST(:application_through AS date) IS NULL OR a.application_date<=:application_through)
)"""

ADMISSION_COUNTS = """
    count(*) AS applications, count(DISTINCT applicant_id) AS applicants,
    count(*) FILTER (WHERE result_status IN ('APPLIED','WAITLISTED')) AS pending,
    count(*) FILTER (WHERE result_status IN ('ACCEPTED','REJECTED')) AS decided,
    count(*) FILTER (WHERE result_status='ACCEPTED') AS accepted,
    count(*) FILTER (WHERE result_status='REJECTED') AS rejected,
    count(*) FILTER (WHERE result_status='ACCEPTED' AND confirmation_status='CONFIRMED') AS confirmed,
    count(*) FILTER (WHERE result_status='ACCEPTED' AND confirmation_status='PENDING') AS awaiting_confirmation,
    count(*) FILTER (WHERE result_status='ACCEPTED' AND nullif(confirmation_status,'') IS NULL) AS unknown_confirmation,
    count(*) FILTER (WHERE application_date IS NULL) AS missing_date
"""


async def admissions(db, p, out):
    prefix = "WITH " + ADMISSIONS_CTE
    summary = (await rows(db, prefix + " SELECT " + ADMISSION_COUNTS + " FROM apps", p))[0]
    report = out.meta.report
    out.kpis = [metric(k, label, summary[k], unit) for k, label, unit in (
        ("applications", "Hồ sơ", "application"), ("applicants", "Thí sinh duy nhất", "applicant"),
        ("pending", "Chưa có kết quả cuối", "application"), ("accepted", "Trúng tuyển", "application"),
        ("confirmed", "Đã xác nhận nhập học", "application"),
        ("awaiting_confirmation", "Đang chờ xác nhận", "application"),
        ("unknown_confirmation", "Chưa xác định trạng thái xác nhận", "application"),
    )]
    out.kpis += [metric("acceptance_rate", "Tỷ lệ trúng tuyển", None, numerator=summary["accepted"], denominator=summary["decided"]),
                 metric("confirmation_rate", "Tỷ lệ xác nhận", None, numerator=summary["confirmed"], denominator=summary["accepted"])]
    if not summary["applications"]:
        out.meta.data_state = "NO_DATA"
    if report in {"overview", "conversion"}:
        stages = [("applications", "Hồ sơ"), ("decided", "Có kết quả cuối"), ("accepted", "Trúng tuyển"), ("confirmed", "Xác nhận")]
        c = chart("conversion", "Chuyển đổi hồ sơ trong cohort được chọn", [{"key": k, "label": label, "count": summary[k]} for k, label in stages], unit="application")
        c.chart_type = "funnel"
        out.charts = [c]
    elif report in {"result-breakdown", "program-performance"}:
        grouped = await rows(db, prefix + " SELECT program_code AS key, program_name AS label, " + ADMISSION_COUNTS + " FROM apps GROUP BY program_code,program_name ORDER BY applications DESC,program_code LIMIT :limit OFFSET :offset", p)
        for r in grouped:
            r["acceptance_rate"] = pct(r["accepted"], r["decided"])
            r["confirmation_rate"] = pct(r["confirmed"], r["accepted"])
        out.items = jsonable_encoder(grouped)
        out.total = (await rows(db, prefix + " SELECT count(DISTINCT program_code) AS n FROM apps", p))[0]["n"]
        out.charts = [chart("applications_by_program", "Hồ sơ theo chương trình — trang hiện tại", grouped, unit="application", value="applications")]
        out.unsupported = ["Chỉ tiêu tuyển sinh: chưa có nguồn chỉ tiêu chính thức."]
    elif report in {"registration-trend", "intake-trend"}:
        # Bounds are driven by business dates. No truncation to the oldest 30 buckets.
        trend = await rows(db, prefix + """, bounds AS (
            SELECT date_trunc(:granularity, coalesce(CAST(:application_from AS date),min(application_date))) AS lo,
                   date_trunc(:granularity, coalesce(CAST(:application_through AS date),max(application_date))) AS hi FROM apps
        ), buckets AS (
            SELECT generate_series(lo,hi,CASE :granularity WHEN 'day' THEN interval '1 day'
                 WHEN 'week' THEN interval '1 week' ELSE interval '1 month' END)::date AS period FROM bounds
        ), counts AS (
            SELECT date_trunc(:granularity,application_date)::date AS period,count(*) AS count
            FROM apps WHERE application_date IS NOT NULL GROUP BY 1
        ) SELECT b.period AS key,b.period::text AS label,coalesce(c.count,0) AS count,
                 count(*) OVER () AS total_buckets
          FROM buckets b LEFT JOIN counts c USING(period) ORDER BY b.period LIMIT :limit OFFSET :offset""", p)
        out.items = jsonable_encoder(trend)
        out.total = trend[0]["total_buckets"] if trend else 0
        if not trend and p["offset"]:
            out.meta.warnings.append("Trang thời gian rỗng; tổng bucket chưa xác định trên trang này.")
            out.total = None
        out.charts = [chart("registration_trend", "Hồ sơ theo ngày đăng ký — trang hiện tại", trend, unit="application")]
        out.charts[0].chart_type = "line"
        out.kpis.append(metric("missing_application_date", "Hồ sơ thiếu ngày đăng ký", summary["missing_date"], "application"))
        out.unsupported = ["So sánh mùa tuyển sinh và thời gian xác nhận: cần mốc mùa và lịch sử nghiệp vụ đủ độ phủ."]
    elif report in {"work-queue", "bottlenecks"}:
        queue = prefix + """, queue AS (
            SELECT admission_id, program_code, method_code, result_status, confirmation_status,
                   application_date,
                   CASE WHEN application_date <= (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                        THEN (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date-application_date END AS age_days,
                   CASE WHEN result_status IN ('APPLIED','WAITLISTED') THEN 'PENDING_RESULT'
                        WHEN confirmation_status='PENDING' THEN 'PENDING_CONFIRMATION'
                        ELSE 'UNKNOWN_CONFIRMATION' END AS reason_code
            FROM apps WHERE result_status IN ('APPLIED','WAITLISTED') OR
              (result_status='ACCEPTED' AND (confirmation_status='PENDING' OR nullif(confirmation_status,'') IS NULL))
        )"""
        out.items = jsonable_encoder(await rows(db, queue + " SELECT *, 'APPLICATION_DATE' AS age_basis FROM queue ORDER BY age_days DESC NULLS LAST,admission_id LIMIT :limit OFFSET :offset", p))
        out.total = (await rows(db, queue + " SELECT count(*) AS n FROM queue", p))[0]["n"]
        ages = await rows(db, queue + """ SELECT CASE WHEN age_days IS NULL THEN 'UNKNOWN'
            WHEN age_days<=7 THEN '0-7' WHEN age_days<=30 THEN '8-30' ELSE '31+' END AS key,
            count(*) AS count FROM queue GROUP BY 1 ORDER BY 1""", p)
        out.charts = [chart("application_age", "Tuổi hồ sơ tính từ ngày đăng ký", ages, unit="application", title="key")]
        out.unsupported = ["Quá hạn/SLA, thời gian chờ kể từ trúng tuyển, giao việc và median/P90 xử lý: chưa đủ nguồn xác minh."]
        out.meta.warnings.append("age_days là tuổi hồ sơ, không phải thời gian chờ xác nhận; không suy ra quá hạn.")
    if out.total is not None or out.items:
        out.limit, out.offset = p["limit"], p["offset"]
    return out


ACADEMIC_CTE = SOURCE_CTE + ", students AS (" + f"""
    SELECT s.*,mj.major_code,mj.major_name,f.faculty_code,f.faculty_name,ay.year_label
    FROM app.student s JOIN app.program p ON p.program_id=s.program_id
    JOIN app.major mj ON mj.major_id=p.major_id LEFT JOIN app.faculty f ON f.faculty_id=mj.faculty_id
    JOIN app.admission_year ay ON ay.admission_year_id=s.admission_year_id
    WHERE {owned('s','student','student_id')}
      AND (CAST(:faculty_code AS text) IS NULL OR f.faculty_code=:faculty_code)
      AND (CAST(:major_code AS text) IS NULL OR mj.major_code=:major_code)
      AND (CAST(:year_label AS text) IS NULL OR ay.year_label=:year_label)
), classes AS (
    SELECT c.*,sem.semester_code,sem.academic_year,co.course_code,co.course_name,
      EXISTS(SELECT 1 FROM app.class_lecturer cl WHERE cl.class_id=c.class_id
        AND (cl.assigned_from IS NULL OR cl.assigned_from<=sem.end_date)
        AND (cl.assigned_to IS NULL OR cl.assigned_to>=sem.start_date)) AS has_lecturer
    FROM app.class c JOIN app.semester sem ON sem.semester_id=c.semester_id
    JOIN app.course co ON co.course_id=c.course_id
    WHERE {owned('c','class','class_id')}
      AND upper(trim(c.class_status)) NOT IN ('CANCELLED','CANCELED')
      AND (CAST(:academic_year AS text) IS NULL OR sem.academic_year=:academic_year)
      AND (CAST(:semester_code AS text) IS NULL OR sem.semester_code=:semester_code)
      AND ((CAST(:faculty_code AS text) IS NULL AND CAST(:major_code AS text) IS NULL) OR EXISTS (
          SELECT 1 FROM app.curriculum_course cc JOIN app.curriculum cu ON cu.curriculum_id=cc.curriculum_id
          JOIN app.program pr ON pr.program_id=cu.program_id JOIN app.major mj ON mj.major_id=pr.major_id
          LEFT JOIN app.faculty f ON f.faculty_id=mj.faculty_id WHERE cc.course_id=c.course_id
          AND (CAST(:faculty_code AS text) IS NULL OR f.faculty_code=:faculty_code)
          AND (CAST(:major_code AS text) IS NULL OR mj.major_code=:major_code)))
), registrations AS (
    SELECT e.*,c.course_id,c.class_code,sem.semester_code,sem.start_date,
           mj.major_code,mj.major_name,f.faculty_code,f.faculty_name,g.total_score,
           CASE WHEN g.total_score IS NULL THEN 'PENDING'
                WHEN upper(trim(g.letter_grade)) IN ('F','FAIL') THEN 'FAILED'
                WHEN upper(trim(g.letter_grade)) IN ('A','A+','A-','B','B+','B-','C','C+','C-','D','D+','D-','PASS','P') THEN 'PASSED'
                ELSE 'UNCLASSIFIED' END AS outcome
    FROM app.enrollment e JOIN app.class c ON c.class_id=e.class_id
    JOIN app.semester sem ON sem.semester_id=c.semester_id
    JOIN app.student s ON s.student_id=e.student_id JOIN app.program pr ON pr.program_id=s.program_id
    JOIN app.major mj ON mj.major_id=pr.major_id LEFT JOIN app.faculty f ON f.faculty_id=mj.faculty_id
    JOIN app.admission_year ay ON ay.admission_year_id=s.admission_year_id
    LEFT JOIN app.enrollment_grade g ON g.enrollment_id=e.enrollment_id
    WHERE {owned('e','enrollment','enrollment_id')}
      AND upper(trim(e.enrollment_status)) IN ('REGISTERED','ENROLLED','ACTIVE','COMPLETED')
      AND upper(trim(c.class_status)) NOT IN ('CANCELLED','CANCELED')
      AND (CAST(:academic_year AS text) IS NULL OR sem.academic_year=:academic_year)
      AND (CAST(:semester_code AS text) IS NULL OR sem.semester_code=:semester_code)
      AND (CAST(:faculty_code AS text) IS NULL OR f.faculty_code=:faculty_code)
      AND (CAST(:major_code AS text) IS NULL OR mj.major_code=:major_code)
      AND (CAST(:year_label AS text) IS NULL OR ay.year_label=:year_label)
)"""

GRADE_COUNTS = """count(*) AS registrations,
 count(*) FILTER (WHERE outcome<>'PENDING') AS graded,
 count(*) FILTER (WHERE outcome='PENDING') AS pending,
 count(*) FILTER (WHERE outcome='PASSED') AS passed,
 count(*) FILTER (WHERE outcome='FAILED') AS failed,
 count(*) FILTER (WHERE outcome='UNCLASSIFIED') AS unclassified"""


async def academic(db, p, out):
    prefix = "WITH " + ACADEMIC_CTE
    report = out.meta.report
    out.meta.warnings += ["Hồ sơ sinh viên là trạng thái hiện tại; bộ lọc kỳ chỉ áp dụng lượt đăng ký/lớp.",
                          "Khoa lớp học phần lọc theo chương trình có học phần; lớp dùng chung có thể thuộc nhiều khoa, không cộng các khoa thành tổng lớp.",
                          "Kết quả đạt/không đạt chỉ phân loại điểm chữ nhận diện được; điểm số đơn thuần chưa có quy chế chính thức được để UNCLASSIFIED."]
    grades = (await rows(db, prefix + " SELECT " + GRADE_COUNTS + ",count(DISTINCT student_id) AS enrolled_students FROM registrations", p))[0]
    students = (await rows(db, prefix + """ SELECT count(*) AS total,
        count(*) FILTER (WHERE upper(trim(student_status)) IN ('ACTIVE','STUDYING','ENROLLED')) AS active,
        count(*) FILTER (WHERE nullif(trim(full_name),'') IS NULL OR date_of_birth IS NULL OR nullif(trim(gender),'') IS NULL) AS incomplete
        FROM students""", p))[0]
    out.kpis = [metric("current_students", "Hồ sơ sinh viên hiện tại", students["total"], "student"),
                metric("active_students", "Sinh viên đang học hiện tại", students["active"], "student"),
                metric("enrolled_students", "Sinh viên đăng ký trong kỳ", grades["enrolled_students"], "student"),
                metric("ungraded", "Lượt chưa có điểm", grades["pending"], "enrollment"),
                metric("unclassified_graded", "Có điểm nhưng chưa phân loại", grades["unclassified"], "enrollment"),
                metric("grade_completion_rate", "Tiến độ cập nhật điểm", None, numerator=grades["graded"], denominator=grades["registrations"]),
                metric("pass_rate", "Tỷ lệ đạt trên kết quả phân loại được", None, numerator=grades["passed"], denominator=grades["passed"]+grades["failed"])]
    if report in {"overview", "learning-outcomes", "grade-completion"}:
        dimension = "class_code" if report == "grade-completion" else "major_code"
        label = "class_code" if dimension == "class_code" else "major_name"
        data = await rows(db, prefix + f" SELECT {dimension} AS key,{label} AS label," + GRADE_COUNTS + f" FROM registrations GROUP BY {dimension},{label} ORDER BY pending DESC,{dimension} LIMIT :limit OFFSET :offset", p)
        for r in data:
            r["pass_rate"] = pct(r["passed"], r["passed"]+r["failed"])
            r["grade_completion_rate"] = pct(r["graded"], r["registrations"])
        out.items = jsonable_encoder(data)
        out.total = (await rows(db, prefix + f" SELECT count(DISTINCT {dimension}) AS n FROM registrations", p))[0]["n"]
        out.charts = [chart("pending_grades", "Lượt chưa có điểm — trang hiện tại", data, unit="enrollment", value="pending")]
        out.unsupported = ["Deadline nhập điểm, GPA và cảnh báo học vụ chính thức chưa đủ nguồn/quy chế."]
    elif report == "student-scale":
        data = await rows(db, prefix + " SELECT faculty_code AS key,faculty_name AS label,count(*) AS count FROM students GROUP BY faculty_code,faculty_name ORDER BY count DESC,faculty_code NULLS LAST LIMIT :limit OFFSET :offset", p)
        out.items = jsonable_encoder(data)
        out.total = (await rows(db, prefix + " SELECT count(*) AS n FROM (SELECT DISTINCT faculty_code FROM students) f", p))[0]["n"]
        out.charts = [chart("current_students_by_faculty", "Cơ cấu hồ sơ hiện tại — trang hiện tại", data, unit="student")]
        trend = await rows(db, prefix + " SELECT semester_code AS key,semester_code AS label,count(DISTINCT student_id) AS count,min(start_date) AS starts FROM registrations GROUP BY semester_code ORDER BY starts,semester_code LIMIT :limit OFFSET :offset", p)
        out.charts.append(chart("enrollment_trend", "Sinh viên đăng ký theo học kỳ — trang hiện tại", trend, unit="student"))
        out.charts[-1].chart_type = "line"
        out.unsupported = ["Quy mô sinh viên đang học lịch sử và retention theo kỳ cần lịch sử trạng thái."]
    elif report == "student-profile-checks":
        predicate = "nullif(trim(full_name),'') IS NULL OR date_of_birth IS NULL OR nullif(trim(gender),'') IS NULL"
        data = await rows(db, prefix + " SELECT student_id,student_code,major_code,year_label,(nullif(trim(full_name),'') IS NULL) AS missing_name,(date_of_birth IS NULL) AS missing_birth_date,(nullif(trim(gender),'') IS NULL) AS missing_gender FROM students WHERE " + predicate + " ORDER BY student_id LIMIT :limit OFFSET :offset", p)
        out.items = jsonable_encoder(data)
        out.total = students["incomplete"]
        out.kpis = [metric("incomplete_students", "Hồ sơ thiếu tên/ngày sinh/giới tính", out.total, "student")]
        out.meta.warnings.append("Kiểm tra độ đầy đủ các trường hiển thị; không kết luận vi phạm mọi import contract.")
    else:
        # Count registrations for these classes independently of major/learner filters.
        # Capacity is a whole-class property and must not shrink under a student filter.
        cte = prefix + """, section_counts AS (
          SELECT c.*, (SELECT count(*) FROM app.enrollment e WHERE e.class_id=c.class_id
            AND upper(trim(e.enrollment_status)) IN ('REGISTERED','ENROLLED','ACTIVE','COMPLETED')) AS enrolled
          FROM classes c
        )"""
        totals = (await rows(db, cte + " SELECT count(*) AS total,count(*) FILTER (WHERE NOT has_lecturer) AS unassigned,count(*) FILTER (WHERE max_capacity>0 AND enrolled>max_capacity) AS over_capacity FROM section_counts", p))[0]
        predicate = "NOT has_lecturer OR (max_capacity>0 AND enrolled>max_capacity)" if report in {"section-readiness", "attention-items"} else "true"
        data = await rows(db, cte + " SELECT class_id,class_code,course_code,semester_code,has_lecturer,enrolled,max_capacity,(NOT has_lecturer) AS missing_lecturer,(max_capacity>0 AND enrolled>max_capacity) AS over_capacity FROM section_counts WHERE " + predicate + " ORDER BY has_lecturer,class_id LIMIT :limit OFFSET :offset", p)
        out.items = jsonable_encoder(data)
        out.total = (await rows(db, cte + " SELECT count(*) AS n FROM section_counts WHERE " + predicate, p))[0]["n"]
        out.kpis = [metric("classes", "Lớp trong kỳ", totals["total"], "class"),metric("unassigned", "Lớp chưa phân công", totals["unassigned"], "class"),metric("over_capacity", "Lớp vượt sức chứa", totals["over_capacity"], "class"),metric("assignment_rate", "Tỷ lệ lớp có phân công", None, numerator=totals["total"]-totals["unassigned"], denominator=totals["total"])]
        out.unsupported = ["Giờ giảng thực tế, sĩ số tối thiểu và quá hạn phân công cần nguồn/quy tắc bổ sung."]
        out.meta.warnings.append("Sĩ số sức chứa tính toàn lớp; không suy từ số đăng ký riêng ngành. Phân công được xét giao khoảng học kỳ, chưa khẳng định phủ mọi buổi dạy.")
    out.limit,out.offset = p["limit"],p["offset"]
    if not students["total"] and not grades["registrations"] and not out.items:
        out.meta.data_state = "NO_DATA"
    return out


CURRENT_ASSIGNMENT = "upper(trim(a.assignment_status))='ACTIVE' AND a.start_date<=(now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date AND (a.end_date IS NULL OR a.end_date>=(now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date)"
HR_CTE = SOURCE_CTE + ", employees AS (" + f"""
    SELECT e.* FROM app.employee e WHERE {owned('e','employee','employee_id')}
      AND ((CAST(:department_code AS text) IS NULL AND CAST(:position_code AS text) IS NULL) OR EXISTS (
        SELECT 1 FROM app.assignment a JOIN app.department d ON d.department_id=a.department_id
        JOIN app.position po ON po.position_id=a.position_id WHERE a.employee_id=e.employee_id
        AND {CURRENT_ASSIGNMENT}
        AND (CAST(:department_code AS text) IS NULL OR d.department_code=:department_code)
        AND (CAST(:position_code AS text) IS NULL OR po.position_code=:position_code)))
), assignments AS (
    SELECT a.*,e.employee_code,e.employee_status,d.department_code,d.department_name,
           po.position_code,({CURRENT_ASSIGNMENT}) AS is_current
    FROM app.assignment a JOIN employees e ON e.employee_id=a.employee_id
    JOIN app.department d ON d.department_id=a.department_id JOIN app.position po ON po.position_id=a.position_id
    WHERE (CAST(:department_code AS text) IS NULL OR d.department_code=:department_code)
      AND (CAST(:position_code AS text) IS NULL OR po.position_code=:position_code)
)"""


async def hr(db, p, out):
    prefix = "WITH " + HR_CTE
    report = out.meta.report
    summary = (await rows(db, prefix + """ SELECT count(*) AS employees,
        count(*) FILTER (WHERE upper(trim(e.employee_status))='ACTIVE') AS active,
        count(*) FILTER (WHERE EXISTS(SELECT 1 FROM app.lecturer l WHERE l.employee_id=e.employee_id)) AS lecturers,
        count(*) FILTER (WHERE upper(trim(e.employee_status))='ACTIVE' AND NOT EXISTS(SELECT 1 FROM assignments a WHERE a.employee_id=e.employee_id AND is_current)) AS unassigned,
        count(*) FILTER (WHERE nullif(trim(email),'') IS NULL OR nullif(trim(phone),'') IS NULL OR date_of_birth IS NULL) AS incomplete,
        count(*) FILTER (WHERE nullif(trim(email),'') IS NULL) AS missing_email,
        count(*) FILTER (WHERE nullif(trim(phone),'') IS NULL) AS missing_phone,
        count(*) FILTER (WHERE date_of_birth IS NULL) AS missing_birth_date,
        count(*) FILTER (WHERE EXISTS(SELECT 1 FROM app.assignment a WHERE a.employee_id=e.employee_id)) AS with_any_assignment,
        count(*) FILTER (WHERE EXISTS(SELECT 1 FROM app.employee_qualification eq WHERE eq.employee_id=e.employee_id)) AS qualified
        FROM employees e""", p))[0]
    # Without any assignment record in scope, "not assigned" cannot be told apart from
    # "assignment data not imported": the KPI is not evaluated instead of reading as 100%.
    assignments_known = summary["with_any_assignment"] > 0
    missing_by_field = (f"Thiếu email: {summary['missing_email']}; điện thoại: {summary['missing_phone']}; "
                        f"ngày sinh: {summary['missing_birth_date']}.")
    out.kpis = [metric(k,label,summary[k],"employee") for k,label in (
        ("employees","Nhân sự trong phạm vi nguồn"),("active","Đang công tác"),("lecturers","Có hồ sơ giảng viên"))]
    out.kpis.append(metric("unassigned", "Đang công tác chưa có phân công hiện hành",
                           summary["unassigned"] if assignments_known else None, "employee",
                           note=None if assignments_known else "Chưa có dữ liệu phân công của nhân sự trong phạm vi; không suy ra là chưa phân công."))
    out.kpis.append(metric("incomplete", "Thiếu email/điện thoại/ngày sinh", summary["incomplete"], "employee", note=missing_by_field))
    if not summary["employees"]:
        out.meta.data_state = "NO_DATA"
    if report in {"overview","workforce-distribution"}:
        data = await rows(db, prefix + " SELECT department_code AS key,department_name AS label,count(DISTINCT employee_id) AS count FROM assignments WHERE is_current GROUP BY department_code,department_name ORDER BY count DESC,department_code LIMIT :limit OFFSET :offset", p)
        out.items = jsonable_encoder(data)
        out.charts = [chart("workforce_by_assignment", "Nhân sự theo đơn vị có phân công — trang hiện tại", data, unit="employee")]
        if not assignments_known:
            out.charts[0].availability_status = "NOT_EVALUATED"
            out.charts[0].note = "Chưa có dữ liệu phân công công tác của nhân sự trong phạm vi."
        out.meta.warnings.append("ALL_ASSIGNMENTS: người kiêm nhiệm thuộc nhiều đơn vị; không cộng các nhóm thành tổng người duy nhất.")
        out.unsupported = ["Tỷ lệ nghỉ việc theo kỳ và headcount lịch sử cần ngày nghỉ/lịch sử trạng thái."]
    elif report == "profile-completeness":
        out.items = jsonable_encoder(await rows(db, prefix + " SELECT employee_id,employee_code,(nullif(trim(email),'') IS NULL) AS missing_email,(nullif(trim(phone),'') IS NULL) AS missing_phone,(date_of_birth IS NULL) AS missing_birth_date FROM employees WHERE nullif(trim(email),'') IS NULL OR nullif(trim(phone),'') IS NULL OR date_of_birth IS NULL ORDER BY employee_id LIMIT :limit OFFSET :offset", p))
        out.total = summary["incomplete"]
        by_field = [{"key": k, "label": label, "count": summary[k]} for k, label in (
            ("missing_email", "Thiếu email"), ("missing_phone", "Thiếu điện thoại"), ("missing_birth_date", "Thiếu ngày sinh"))]
        out.charts = [chart("missing_by_field", "Nhân sự thiếu thông tin theo trường", by_field, unit="employee")]
        out.meta.warnings.append("Đây là độ phủ thông tin liên hệ/ngày sinh; không mặc định các trường này là bắt buộc với mọi hợp đồng dữ liệu.")
    elif report in {"qualification-coverage","lecturer-profile"}:
        if report == "qualification-coverage":
            data = await rows(db, prefix + " SELECT coalesce(q.qualification_type,'UNKNOWN') AS key,coalesce(q.qualification_type,'Chưa phân loại') AS label,count(DISTINCT e.employee_id) AS count FROM employees e JOIN app.employee_qualification eq ON eq.employee_id=e.employee_id JOIN app.qualification q ON q.qualification_id=eq.qualification_id GROUP BY q.qualification_type ORDER BY count DESC,key LIMIT :limit OFFSET :offset", p)
            out.kpis = [metric("with_qualification", "Đã ghi nhận văn bằng", summary["qualified"], "employee"),metric("without_qualification", "Chưa ghi nhận văn bằng", summary["employees"]-summary["qualified"], "employee"),metric("qualification_coverage", "Độ phủ văn bằng", None,numerator=summary["qualified"],denominator=summary["employees"])]
            if not summary["qualified"]:
                # No qualification record at all: a 0% coverage would read as a finding.
                note = "Chưa có dữ liệu văn bằng nhân sự trong phạm vi; chưa đánh giá độ phủ."
                for card in out.kpis[1:]:
                    card.value, card.availability_status, card.note = None, "NOT_EVALUATED", note
            out.meta.warnings.append("Một người có nhiều loại văn bằng; chưa ghi nhận không có nghĩa không có bằng. Không suy ra trình độ cao nhất.")
        else:
            data = await rows(db, prefix + " SELECT coalesce(nullif(trim(l.academic_degree),''),'UNKNOWN') AS key,coalesce(nullif(trim(l.academic_degree),''),'Chưa khai báo') AS label,count(*) AS count FROM employees e JOIN app.lecturer l ON l.employee_id=e.employee_id GROUP BY 1,2 ORDER BY count DESC,key LIMIT :limit OFFSET :offset", p)
            out.meta.warnings.append("Học vị theo giá trị hồ sơ; chưa gộp các biến thể nếu thiếu danh mục mapping chính thức.")
        out.items = jsonable_encoder(data)
        out.charts = [chart(report, "Cơ cấu thông tin đã ghi nhận — trang hiện tại", data, unit="employee")]
    else:
        attention = prefix + """, attention AS (
            SELECT *,end_date-(now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date AS days_remaining,
              CASE WHEN upper(trim(employee_status)) IN ('RESIGNED','RETIRED') THEN 'DEPARTED_ACTIVE_ASSIGNMENT'
                   WHEN end_date<(now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date THEN 'EXPIRED_ACTIVE_ASSIGNMENT'
                   ELSE 'ENDING_ASSIGNMENT' END AS reason_code,
              EXISTS (SELECT 1 FROM app.assignment next WHERE next.employee_id=assignments.employee_id
                AND next.assignment_id<>assignments.assignment_id AND upper(trim(next.assignment_status))='ACTIVE'
                AND next.start_date>assignments.end_date AND next.start_date<=assignments.end_date+1) AS has_successor
            FROM assignments WHERE upper(trim(assignment_status))='ACTIVE' AND (
              upper(trim(employee_status)) IN ('RESIGNED','RETIRED') OR
              end_date<=(now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date+CAST(:horizon_days AS integer))
        )"""
        out.items = jsonable_encoder(await rows(db, attention + " SELECT assignment_id,employee_code,department_code,position_code,start_date,end_date,days_remaining,reason_code,has_successor FROM attention ORDER BY end_date NULLS LAST,assignment_id LIMIT :limit OFFSET :offset", p))
        count = (await rows(db, attention + " SELECT count(*) AS assignments,count(DISTINCT employee_id) AS employees FROM attention", p))[0]
        out.total = count["assignments"]
        out.kpis = [metric("affected_assignments", "Phân công cần rà soát", count["assignments"], "assignment"),metric("affected_employees", "Nhân sự liên quan duy nhất", count["employees"], "employee")]
        out.meta.warnings.append("Ngày hết hạn phân công bao gồm ngày đó; không phải ngày nghỉ việc/hết hợp đồng. has_successor chỉ cho biết đã ghi nhận phân công liền ngày kế tiếp.")
    out.limit,out.offset = p["limit"],p["offset"]
    return out


async def readiness(db, p, out):
    prefix = "WITH " + SOURCE_CTE + """, latest AS (
        SELECT DISTINCT ON (cr.ingestion_job_id,cr.entity) cr.*
        FROM app.cleaning_run cr JOIN allowed_sources ds USING(dataset_id)
        ORDER BY cr.ingestion_job_id,cr.entity,cr.started_at DESC,cr.run_id DESC
    ), counts AS (
        SELECT dataset_id,count(*) AS evaluated_jobs,sum(records_passed) AS passed_occurrences,
               sum(records_quarantined) AS quarantined_occurrences,max(finished_at) AS evaluated_at
        FROM latest GROUP BY dataset_id
    )"""
    out.items = jsonable_encoder(await rows(db, prefix + """ SELECT ds.dataset_id,ds.dataset_code,ds.dataset_name,
        c.evaluated_jobs,c.passed_occurrences,c.quarantined_occurrences,c.evaluated_at,
        (SELECT count(*) FROM app.data_quality_issue i WHERE i.dataset_id=ds.dataset_id AND i.domain=ds.domain AND i.status IN ('ASSIGNED','PENDING_VERIFICATION')) AS open_issues,
        (SELECT count(*) FROM app.gold_sync_job sj JOIN app.gold_job gj ON gj.job_id=sj.gold_job_id
         JOIN app.gold_scope gs ON gs.scope=gj.scope AND gs.active_job_id=gj.job_id
         WHERE gj.dataset_id=ds.dataset_id AND sj.status='SYNCED') AS current_synced_scopes
        FROM allowed_sources ds LEFT JOIN counts c USING(dataset_id)
        ORDER BY ds.dataset_id LIMIT :limit OFFSET :offset""", p))
    out.total = len(out.meta.source_dataset_ids)
    out.limit,out.offset = p["limit"],p["offset"]
    out.meta.warnings.append("Dòng làm sạch là số lần xuất hiện trên lần chạy mới nhất từng job/entity, không phải số người/hồ sơ lỗi duy nhất; không tính tỷ lệ chất lượng gộp.")
    out.unsupported = ["Độ tin cậy tổng hợp toàn phòng không được tính bằng cách cộng tỷ lệ khác mẫu số."]
    if not any(r.get("evaluated_jobs") for r in out.items):
        out.meta.data_state = "UNPUBLISHED"
    return out


async def published(db, p, out):
    """Published measurements remain scoped; no cross-source DISTINCT-by-addition."""
    prefix = "WITH " + SOURCE_CTE
    status = await rows(db, prefix + """ SELECT ds.dataset_id,ds.domain,ds.dataset_name,
       count(DISTINCT gs.scope) AS expected_scopes,
       count(DISTINCT cm.scope) AS current_scopes,
       min(cm.finished_at) AS oldest_publication_at,max(cm.finished_at) AS latest_publication_at
       FROM allowed_sources ds LEFT JOIN app.gold_scope gs ON gs.dataset_id=ds.dataset_id
       LEFT JOIN gold.current_metrics cm ON cm.scope=gs.scope AND cm.dataset_id=ds.dataset_id
       GROUP BY ds.dataset_id,ds.domain,ds.dataset_name ORDER BY ds.dataset_id""", p)
    expected = sum(r["expected_scopes"] for r in status)
    current = sum(r["current_scopes"] for r in status)
    out.meta.data_state = "READY" if expected and current == expected and all(r["expected_scopes"] for r in status) else "PARTIAL" if current else "UNPUBLISHED"
    # Headline figures count synced business records (each once), not per-file Gold
    # record_count, which repeats a record for every file that published it.
    counts = await published_counts(db, p["domains"], p["dataset_id"])
    out.kpis = [metric(name, label + " đã công bố", counts[name], unit,
                       note="Đếm bản ghi nghiệp vụ có dấu vết Gold từ dataset đang hoạt động; mỗi bản ghi một lần.")
                for domain in p["domains"] for name, label, unit, *_ in PUBLISHED_COUNTS[domain]]
    out.kpis += [metric("datasets", "Dataset trong phạm vi", len(status), "dataset"),metric("current_scopes", "Scope đã công bố hiện hành", current, "scope"),metric("expected_scopes", "Scope đã đăng ký", expected, "scope")]
    if out.meta.report == "data-availability":
        out.items = jsonable_encoder(status[p["offset"]:p["offset"]+p["limit"]])
        out.total = len(status)
    else:
        data = await rows(db, prefix + """ SELECT m.dataset_id,m.domain,m.scope,m.gold_snapshot_id,
            m.entity,m.metric,m.value,m.finished_at,m.recipe_version
            FROM gold.current_metrics m JOIN allowed_sources ds ON ds.dataset_id=m.dataset_id AND ds.domain=m.domain
            WHERE m.dimensions='{}'::jsonb
            ORDER BY m.domain,m.dataset_id,m.scope,m.entity,m.metric LIMIT :limit OFFSET :offset""", p)
        out.items = jsonable_encoder(data)
        out.total = (await rows(db, prefix + " SELECT count(*) AS n FROM gold.current_metrics m JOIN allowed_sources ds ON ds.dataset_id=m.dataset_id AND ds.domain=m.domain WHERE m.dimensions='{}'::jsonb", p))[0]["n"]
        out.unsupported = ["Tổng người duy nhất toàn trường (gộp sinh viên, thí sinh, nhân sự) chưa có khóa định danh chung giữa các lĩnh vực."]
        out.kpis.append(metric("unique_people", "Số người duy nhất toàn phạm vi", None,"person",note="Không cộng sinh viên, thí sinh và nhân sự thành số người."))
    out.meta.warnings.append("Số tổng đếm bản ghi nghiệp vụ đã đồng bộ từ Gold. Danh sách bên dưới là số liệu theo từng file công bố: không cộng các dòng, vì cùng một bản ghi xuất hiện ở mọi file đã công bố nó. READY chỉ theo các scope đã đăng ký.")
    out.limit,out.offset = p["limit"],p["offset"]
    return out
