"""Kiểm tra độ đầy đủ và độ khớp giữa các bộ dữ liệu Đào tạo và Tuyển sinh.

Trang "Chất lượng dữ liệu" chỉ biết từng dòng có đúng định dạng hay không. Ở đây kiểm tra
những điều mà từng dòng riêng lẻ không thấy được: dữ liệu có đủ để dựng các số liệu tổng hợp
không, và các bộ dữ liệu có khớp với nhau không. Chỉ đọc, không sửa dữ liệu.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.modules.manager.analytics_schemas import DataCheckItem, DataChecksResponse

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess
    from app.modules.manager.metric_registry import DomainName

SAMPLE_LIMIT = 5
_VALID_ENROLLMENT = (
    "upper(e.enrollment_status) NOT IN ('CANCELLED', 'CANCELED', 'DROPPED', 'WITHDRAWN')"
)
_ACTIVE_STUDENT = "upper(s.student_status) IN ('ACTIVE', 'STUDYING', 'ENROLLED')"

_IMPACT_FACULTY = "Số liệu theo khoa ở Tổng quan và Tổ chức giảng dạy"
_IMPACT_AI = "Câu trả lời của trợ lý AI"


@dataclass(frozen=True)
class DataCheck:
    check_id: str
    category: Literal["completeness", "consistency"]
    title: str
    problem_label: str
    unit: str
    # Mỗi câu SQL trả về: total, affected, samples (mảng mã của các đối tượng có vấn đề).
    sql: str
    impact: tuple[str, ...]
    fix_hint: str
    fix_dataset: str | None = None  # bộ dữ liệu cần nạp lại để sửa (tên như trong danh mục bộ)


def _check_sql(source: str, bad: str, code: str) -> str:
    return f"""
    SELECT count(*) AS total,
           count(*) FILTER (WHERE {bad}) AS affected,
           (array_agg({code} ORDER BY {code}) FILTER (WHERE {bad}))[1:{SAMPLE_LIMIT}] AS samples
    {source}
    """


ACADEMIC_CHECKS: tuple[DataCheck, ...] = (
    # --- Đủ ---------------------------------------------------------------------------------
    DataCheck(
        "course_without_curriculum",
        "completeness",
        "Học phần đã được gắn vào chương trình đào tạo chưa?",
        "học phần chưa gắn chương trình đào tạo",
        "học phần",
        _check_sql(
            "FROM app.course c",
            "NOT EXISTS (SELECT 1 FROM app.curriculum_course cc WHERE cc.course_id = c.course_id)",
            "c.course_code",
        ),
        (_IMPACT_FACULTY, "Tỷ lệ đạt theo khoa", _IMPACT_AI),
        "Nhập bộ Khung chương trình có danh sách học phần của từng chương trình.",
        "Khung chương trình",
    ),
    DataCheck(
        "curriculum_without_course",
        "completeness",
        "Khung chương trình đã có học phần chưa?",
        "khung chương trình chưa có học phần nào",
        "khung chương trình",
        _check_sql(
            "FROM app.curriculum cu",
            "NOT EXISTS (SELECT 1 FROM app.curriculum_course cc"
            " WHERE cc.curriculum_id = cu.curriculum_id)",
            "cu.curriculum_code || ' · ' || cu.version",
        ),
        ("Trang Chương trình đào tạo", _IMPACT_FACULTY),
        "Bổ sung danh sách học phần cho từng khung chương trình.",
        "Khung chương trình",
    ),
    DataCheck(
        "major_without_faculty",
        "completeness",
        "Ngành đào tạo đã thuộc khoa nào chưa?",
        "ngành chưa gắn khoa",
        "ngành",
        _check_sql("FROM app.major mj", "mj.faculty_id IS NULL", "mj.major_code"),
        ("Quy mô đào tạo theo khoa", _IMPACT_FACULTY),
        "Cập nhật khoa quản lý cho ngành trong bộ Ngành đào tạo.",
        "Ngành đào tạo",
    ),
    DataCheck(
        "student_without_cohort",
        "completeness",
        "Sinh viên đang học đã được xếp lớp sinh hoạt chưa?",
        "sinh viên đang học chưa xếp lớp sinh hoạt",
        "sinh viên",
        _check_sql(
            "FROM app.student s LEFT JOIN app.cohort_class k"
            " ON k.cohort_class_id = s.cohort_class_id WHERE " + _ACTIVE_STUDENT,
            "k.cohort_class_id IS NULL",
            "s.student_code",
        ),
        ("Thống kê theo lớp sinh hoạt", "Theo dõi cố vấn học tập"),
        "Cập nhật lớp sinh hoạt cho sinh viên trong bộ Sinh viên.",
        "Sinh viên",
    ),
    DataCheck(
        "cohort_without_advisor",
        "completeness",
        "Lớp sinh hoạt đã có cố vấn học tập chưa?",
        "lớp sinh hoạt chưa có cố vấn học tập",
        "lớp sinh hoạt",
        _check_sql(
            "FROM app.cohort_class k WHERE k.status <> 'RETIRED'",
            "k.advisor_lecturer_id IS NULL",
            "k.cohort_code",
        ),
        ("Theo dõi cố vấn học tập",),
        "Phân công cố vấn học tập trong bộ Lớp sinh hoạt.",
        "Lớp sinh hoạt",
    ),
    DataCheck(
        "student_missing_profile",
        "completeness",
        "Hồ sơ sinh viên có đủ ngày sinh và giới tính không?",
        "sinh viên thiếu ngày sinh hoặc giới tính",
        "sinh viên",
        _check_sql(
            "FROM app.student s WHERE " + _ACTIVE_STUDENT,
            "s.date_of_birth IS NULL OR s.gender IS NULL",
            "s.student_code",
        ),
        ("Thống kê sinh viên theo giới tính, độ tuổi",),
        "Bổ sung ngày sinh, giới tính trong bộ Sinh viên.",
        "Sinh viên",
    ),
    DataCheck(
        "class_without_capacity",
        "completeness",
        "Lớp học phần đã khai báo sức chứa chưa?",
        "lớp học phần chưa có sức chứa",
        "lớp",
        _check_sql("FROM app.class k", "COALESCE(k.max_capacity, 0) <= 0", "k.class_code"),
        ("Tỷ lệ lấp đầy lớp học phần",),
        "Nhập sức chứa cho lớp trong bộ Lớp học phần.",
        "Lớp học phần",
    ),
    DataCheck(
        "class_without_lecturer",
        "completeness",
        "Lớp học phần đã phân công giảng viên chưa?",
        "lớp học phần chưa phân công giảng viên",
        "lớp",
        _check_sql(
            "FROM app.class k WHERE upper(k.class_status) NOT IN ('CANCELLED', 'CANCELED')",
            "NOT EXISTS (SELECT 1 FROM app.class_lecturer cl WHERE cl.class_id = k.class_id)",
            "k.class_code",
        ),
        ("Phân bổ giảng viên", "So sánh kết quả theo lớp và giảng viên"),
        "Nhập bộ Phân công giảng dạy cho các lớp còn thiếu.",
        "Phân công giảng dạy",
    ),
    DataCheck(
        "enrollment_without_grade",
        "completeness",
        "Học kỳ đã kết thúc, lượt đăng ký nào còn chưa có điểm?",
        "lượt đăng ký của học kỳ đã kết thúc chưa có điểm",
        "lượt đăng ký",
        _check_sql(
            "FROM app.enrollment e JOIN app.class k ON k.class_id = e.class_id"
            " JOIN app.semester se ON se.semester_id = k.semester_id"
            " WHERE se.end_date < CURRENT_DATE AND " + _VALID_ENROLLMENT,
            "NOT EXISTS (SELECT 1 FROM app.enrollment_grade g"
            " WHERE g.enrollment_id = e.enrollment_id AND g.total_score IS NOT NULL)",
            "k.class_code",
        ),
        ("Tỷ lệ đạt và tiến độ nhập điểm", _IMPACT_AI),
        "Nhắc giảng viên nhập điểm, rồi nhập bộ Kết quả học tập.",
        "Kết quả học tập",
    ),
    # --- Khớp -------------------------------------------------------------------------------
    DataCheck(
        "class_over_capacity",
        "consistency",
        "Lớp nào có số đăng ký vượt sức chứa?",
        "lớp học phần có số đăng ký vượt sức chứa",
        "lớp",
        _check_sql(
            "FROM (SELECT k.class_code, k.max_capacity,"
            " (SELECT count(*) FROM app.enrollment e WHERE e.class_id = k.class_id AND "
            + _VALID_ENROLLMENT
            + ") AS n FROM app.class k WHERE k.max_capacity > 0) x",
            "x.n > x.max_capacity",
            "x.class_code",
        ),
        ("Tỷ lệ lấp đầy lớp học phần",),
        "Kiểm tra lại sức chứa hoặc danh sách đăng ký của lớp.",
        "Lớp học phần",
    ),
    DataCheck(
        "inactive_student_enrolled",
        "consistency",
        "Sinh viên không còn đang học có đăng ký học phần kỳ này không?",
        "lượt đăng ký của sinh viên không còn đang học",
        "lượt đăng ký",
        _check_sql(
            "FROM app.enrollment e JOIN app.student s ON s.student_id = e.student_id"
            " JOIN app.class k ON k.class_id = e.class_id"
            " JOIN app.semester se ON se.semester_id = k.semester_id"
            " WHERE se.end_date >= CURRENT_DATE AND " + _VALID_ENROLLMENT,
            "NOT (" + _ACTIVE_STUDENT + ")",
            "s.student_code",
        ),
        ("Lượt đăng ký và sĩ số lớp", "Tỷ lệ lấp đầy lớp học phần"),
        "Đối chiếu trạng thái sinh viên với danh sách đăng ký học phần.",
        "Đăng ký học phần",
    ),
    DataCheck(
        "student_program_mismatch",
        "consistency",
        "Sinh viên có học đúng chương trình của lớp sinh hoạt không?",
        "sinh viên khác chương trình với lớp sinh hoạt",
        "sinh viên",
        _check_sql(
            "FROM app.student s JOIN app.cohort_class k ON k.cohort_class_id = s.cohort_class_id",
            "s.program_id <> k.program_id",
            "s.student_code",
        ),
        ("Quy mô theo ngành và lớp sinh hoạt",),
        "Kiểm tra lại chương trình của sinh viên hoặc lớp sinh hoạt.",
        "Sinh viên",
    ),
    DataCheck(
        "grade_out_of_range",
        "consistency",
        "Có điểm nào nằm ngoài thang điểm không?",
        "bản ghi điểm ngoài thang (thang 10, hoặc hệ 4)",
        "bản ghi điểm",
        _check_sql(
            "FROM app.enrollment_grade g JOIN app.enrollment e ON e.enrollment_id = g.enrollment_id"
            " JOIN app.student s ON s.student_id = e.student_id"
            " JOIN app.class k ON k.class_id = e.class_id",
            "g.midterm_score NOT BETWEEN 0 AND 10 OR g.final_score NOT BETWEEN 0 AND 10"
            " OR g.total_score NOT BETWEEN 0 AND 10 OR g.grade_value NOT BETWEEN 0 AND 4",
            "s.student_code || ' · ' || k.class_code",
        ),
        ("Tỷ lệ đạt và điểm trung bình", _IMPACT_AI),
        "Sửa điểm trong bộ Kết quả học tập.",
        "Kết quả học tập",
    ),
    DataCheck(
        "grade_on_cancelled_enrollment",
        "consistency",
        "Lượt đăng ký đã hủy có còn điểm không?",
        "lượt đăng ký đã hủy nhưng vẫn có điểm",
        "lượt đăng ký",
        _check_sql(
            "FROM app.enrollment_grade g JOIN app.enrollment e ON e.enrollment_id = g.enrollment_id"
            " JOIN app.student s ON s.student_id = e.student_id"
            " JOIN app.class k ON k.class_id = e.class_id WHERE g.total_score IS NOT NULL",
            "NOT (" + _VALID_ENROLLMENT + ")",
            "s.student_code || ' · ' || k.class_code",
        ),
        ("Tỷ lệ đạt", _IMPACT_AI),
        "Xóa điểm của lượt đã hủy hoặc khôi phục trạng thái đăng ký.",
        "Kết quả học tập",
    ),
)


ACADEMIC_CHECKS = (
    *ACADEMIC_CHECKS,
    DataCheck(
        "enrollment_outside_curriculum",
        "consistency",
        "Sinh viên có đăng ký học phần nằm ngoài khung chương trình của mình không?",
        "lượt đăng ký học phần không có trong khung chương trình của sinh viên",
        "lượt đăng ký",
        _check_sql(
            "FROM app.enrollment e JOIN app.student s ON s.student_id = e.student_id"
            " JOIN app.class k ON k.class_id = e.class_id"
            " WHERE "
            + _VALID_ENROLLMENT
            # Chương trình chưa có khung thì đã báo ở phép "khung chưa có học phần".
            + " AND EXISTS (SELECT 1 FROM app.curriculum cu JOIN app.curriculum_course cc"
            " ON cc.curriculum_id = cu.curriculum_id WHERE cu.program_id = s.program_id)",
            "NOT EXISTS (SELECT 1 FROM app.curriculum cu JOIN app.curriculum_course cc"
            " ON cc.curriculum_id = cu.curriculum_id"
            " WHERE cu.program_id = s.program_id AND cc.course_id = k.course_id)",
            "s.student_code || ' · ' || k.class_code",
        ),
        ("Tiến độ học tập theo chương trình", "Tỷ lệ đạt theo khoa"),
        "Kiểm tra lại khung chương trình (có thiếu học phần không) hoặc đăng ký của sinh viên.",
        "Khung chương trình",
    ),
)


_ADMISSION = (
    "FROM app.admission a JOIN app.applicant ap ON ap.applicant_id = a.applicant_id"
    " LEFT JOIN app.program pr ON pr.program_id = a.program_id"
)
# Mẫu hiển thị: tên thí sinh · mã chương trình.
_ADMISSION_CODE = "ap.full_name || ' · ' || COALESCE(pr.program_code, '—')"
_DECIDED = "upper(a.admission_status) IN ('ACCEPTED', 'REJECTED')"
_PENDING = "upper(a.admission_status) IN ('APPLIED', 'WAITLISTED')"
_PENDING_DAYS = 60
_IMPACT_RESULTS = "Trang Kết quả xét tuyển"
_IMPACT_ENROLLMENT = "Trang Phân tích nhập học"
_HOSO = "Hồ sơ đăng ký xét tuyển"

ADMISSIONS_CHECKS: tuple[DataCheck, ...] = (
    # --- Đủ ---------------------------------------------------------------------------------
    DataCheck(
        "decided_without_score",
        "completeness",
        "Hồ sơ đã có kết quả xét tuyển có đủ điểm không?",
        "hồ sơ đã có kết quả nhưng thiếu điểm xét tuyển",
        "hồ sơ",
        _check_sql(f"{_ADMISSION} WHERE {_DECIDED}", "a.admission_score IS NULL", _ADMISSION_CODE),
        ("Phân bố điểm và điểm trúng tuyển thấp nhất", _IMPACT_RESULTS),
        "Bổ sung cột điểm xét tuyển cho các hồ sơ này rồi nhập lại.",
        _HOSO,
    ),
    DataCheck(
        "applicant_without_province",
        "completeness",
        "Thí sinh đã có tỉnh/thành phố chưa?",
        "thí sinh chưa có tỉnh/thành phố",
        "thí sinh",
        _check_sql(
            "FROM app.applicant ap WHERE EXISTS"
            " (SELECT 1 FROM app.admission a WHERE a.applicant_id = ap.applicant_id)",
            "NULLIF(trim(ap.province), '') IS NULL",
            "ap.full_name",
        ),
        ("Biểu đồ thí sinh theo tỉnh ở Phân tích tuyển sinh",),
        "Thêm cột tỉnh/thành phố vào file hồ sơ rồi nhập lại.",
        _HOSO,
    ),
    DataCheck(
        "admission_without_preference",
        "completeness",
        "Hồ sơ đã ghi thứ tự nguyện vọng chưa?",
        "hồ sơ chưa có thứ tự nguyện vọng",
        "hồ sơ",
        _check_sql(_ADMISSION, "a.preference_rank IS NULL", _ADMISSION_CODE),
        ("Tỷ lệ chọn làm nguyện vọng 1",),
        "Bổ sung cột nguyện vọng cho các hồ sơ này.",
        _HOSO,
    ),
    DataCheck(
        "applicant_missing_profile",
        "completeness",
        "Thí sinh có đủ ngày sinh và giới tính không?",
        "thí sinh thiếu ngày sinh hoặc giới tính",
        "thí sinh",
        _check_sql(
            "FROM app.applicant ap WHERE EXISTS"
            " (SELECT 1 FROM app.admission a WHERE a.applicant_id = ap.applicant_id)",
            "ap.date_of_birth IS NULL OR ap.gender IS NULL",
            "ap.full_name",
        ),
        ("Thống kê thí sinh theo giới tính, độ tuổi", _IMPACT_AI),
        "Bổ sung ngày sinh, giới tính trong file hồ sơ.",
        _HOSO,
    ),
    DataCheck(
        "confirmed_without_date",
        "completeness",
        "Thí sinh đã xác nhận nhập học có ngày xác nhận không?",
        "thí sinh đã xác nhận nhập học nhưng thiếu ngày xác nhận",
        "thí sinh",
        _check_sql(
            f"{_ADMISSION} WHERE upper(a.enrollment_status) = 'CONFIRMED'",
            "a.enrollment_date IS NULL",
            _ADMISSION_CODE,
        ),
        ("Tiến độ xác nhận nhập học theo ngày", _IMPACT_ENROLLMENT),
        "Bổ sung ngày xác nhận nhập học rồi nhập lại kết quả nhập học.",
        _HOSO,
    ),
    DataCheck(
        "pending_too_long",
        "completeness",
        f"Hồ sơ nào chờ kết quả quá {_PENDING_DAYS} ngày?",
        f"hồ sơ chờ kết quả quá {_PENDING_DAYS} ngày",
        "hồ sơ",
        _check_sql(
            f"{_ADMISSION} WHERE {_PENDING}",
            f"a.application_date < CURRENT_DATE - {_PENDING_DAYS}",
            _ADMISSION_CODE,
        ),
        (_IMPACT_RESULTS, "Tỷ lệ trúng tuyển (hồ sơ chờ không được tính)"),
        "Cập nhật kết quả xét tuyển cho các hồ sơ này, hoặc đánh dấu hủy nếu thí sinh rút.",
        _HOSO,
    ),
    # --- Khớp -------------------------------------------------------------------------------
    DataCheck(
        "enrollment_without_admission",
        "consistency",
        "Có thí sinh chưa trúng tuyển mà đã có trạng thái nhập học không?",
        "hồ sơ chưa trúng tuyển nhưng có trạng thái hoặc ngày nhập học",
        "hồ sơ",
        _check_sql(
            f"{_ADMISSION} WHERE upper(a.admission_status) <> 'ACCEPTED'",
            "(a.enrollment_status IS NOT NULL AND upper(a.enrollment_status) <> 'PENDING')"
            " OR a.enrollment_date IS NOT NULL",
            _ADMISSION_CODE,
        ),
        (_IMPACT_ENROLLMENT, "Tỷ lệ xác nhận nhập học"),
        "Kiểm tra lại kết quả xét tuyển hoặc trạng thái nhập học của các hồ sơ này.",
        _HOSO,
    ),
    DataCheck(
        "duplicate_first_choice",
        "consistency",
        "Thí sinh có nhiều hơn một nguyện vọng 1 trong cùng năm không?",
        "thí sinh có nhiều nguyện vọng 1 trong cùng năm",
        "thí sinh",
        _check_sql(
            "FROM (SELECT ap.full_name, a.admission_year_id, count(*) FILTER"
            " (WHERE a.preference_rank = 1) AS first_choices"
            " FROM app.admission a JOIN app.applicant ap ON ap.applicant_id = a.applicant_id"
            " GROUP BY ap.applicant_id, ap.full_name, a.admission_year_id) x",
            "x.first_choices > 1",
            "x.full_name",
        ),
        ("Tỷ lệ chọn làm nguyện vọng 1",),
        "Sửa thứ tự nguyện vọng để mỗi thí sinh chỉ có một nguyện vọng 1 mỗi năm.",
        _HOSO,
    ),
    DataCheck(
        "score_out_of_range",
        "consistency",
        "Có điểm xét tuyển nào nằm ngoài thang điểm của phương thức không?",
        "hồ sơ có điểm ngoài thang điểm của phương thức",
        "hồ sơ",
        _check_sql(
            f"{_ADMISSION} LEFT JOIN app.admission_method m"
            " ON m.admission_method_id = a.admission_method_id"
            " WHERE a.admission_score IS NOT NULL",
            "a.admission_score < 0 OR a.admission_score > COALESCE(m.max_score, 30)",
            _ADMISSION_CODE,
        ),
        ("Phân bố điểm và điểm trúng tuyển thấp nhất",),
        "Sửa điểm xét tuyển hoặc thang điểm của phương thức.",
        _HOSO,
    ),
    DataCheck(
        "enrollment_before_application",
        "consistency",
        "Có ngày xác nhận nhập học nào trước ngày nộp hồ sơ không?",
        "hồ sơ có ngày xác nhận nhập học trước ngày nộp",
        "hồ sơ",
        _check_sql(
            f"{_ADMISSION} WHERE a.enrollment_date IS NOT NULL AND a.application_date IS NOT NULL",
            "a.enrollment_date < a.application_date",
            _ADMISSION_CODE,
        ),
        ("Tiến độ xác nhận nhập học theo ngày",),
        "Kiểm tra lại ngày nộp hồ sơ hoặc ngày xác nhận nhập học.",
        _HOSO,
    ),
)

CHECKS_BY_DOMAIN: dict[str, tuple[DataCheck, ...]] = {
    "academic": ACADEMIC_CHECKS,
    "admissions": ADMISSIONS_CHECKS,
}


async def _run(db: AsyncSession, check: DataCheck) -> DataCheckItem:
    try:
        async with db.begin_nested():
            row = (await db.execute(text(check.sql))).mappings().one()
        total, affected, samples = int(row["total"]), int(row["affected"]), row["samples"] or []
    except SQLAlchemyError:
        # Một phép kiểm tra lỗi không làm hỏng cả trang; hiển thị "chưa kiểm tra được".
        total, affected, samples = None, None, []
    return DataCheckItem(
        check_id=check.check_id,
        category=check.category,
        title=check.title,
        problem_label=check.problem_label,
        unit=check.unit,
        affected=affected,
        total=total,
        samples=[str(s) for s in samples],
        impact=list(check.impact),
        fix_hint=check.fix_hint,
        fix_dataset=check.fix_dataset,
    )


async def run_checks(db: AsyncSession, domain: str) -> list[DataCheckItem]:
    """Chạy các phép kiểm tra đủ & khớp của một mảng, không kiểm tra quyền (người gọi tự kiểm)."""
    checks = CHECKS_BY_DOMAIN.get(domain, ())
    return [await _run(db, c) for c in checks]


async def run_data_checks(
    db: AsyncSession, access: ManagerAccess, domain: DomainName
) -> DataChecksResponse:
    access.require_scope(domain)
    checks = CHECKS_BY_DOMAIN.get(domain, ())
    items = [await _run(db, c) for c in checks]
    return DataChecksResponse(
        domain=domain,
        supported=bool(checks),
        checked_at=datetime.now(UTC),
        items=items,
    )
