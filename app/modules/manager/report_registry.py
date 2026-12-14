"""Business vocabulary and allow-listed columns of the reporting center."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Report:
    title: str
    source: str
    columns: tuple[str, ...]
    labels: tuple[str, ...]
    date_label: str
    view: str = ""

    def descriptor(self, code: str, domain: str):
        return {
            "code": code,
            "domain": domain,
            "title": self.title,
            "category": "Nghiệp vụ"
            if self.source in {"records", "counts", "group", "admissions"}
            else "Số liệu đã tổng hợp"
            if self.source == "published"
            else "Giám sát và chất lượng",
            "date_label": self.date_label,
            "supports_search": self.source != "counts",
            "chart": self.source in {"group", "published"},
            "formats": ["pdf", "xlsx"],
        }


def spec(
    title: str, source: str, columns: str, labels: str, date_label="Ngày cập nhật bản ghi", view=""
):
    return Report(title, source, tuple(columns.split()), tuple(labels.split("|")), date_label, view)


def grouped(title: str, label: str, view: str):
    return spec(title, "group", "name count", label + "|Số bản ghi", view=view)


def overview(title: str, view: str):
    return spec(title, "counts", "name count", "Chỉ số|Số lượng", view=view)


def admissions(title: str, view: str):
    return spec(
        title,
        "admissions",
        "full_name program_name year_label method_name preference_rank application_date admission_status enrollment_status",
        "Họ và tên|Chương trình|Năm tuyển sinh|Phương thức|Nguyện vọng|Ngày đăng ký|Kết quả xét tuyển|Xác nhận nhập học",
        view=view,
    )


REGISTRY = {
    "hr": {
        "overview": overview("Tổng quan nhân sự", "hr"),
        "employees": spec(
            "Danh sách nhân viên",
            "records",
            "employee_code full_name hire_date employee_status",
            "Mã nhân viên|Họ và tên|Ngày vào làm|Tình trạng làm việc",
            view="employees",
        ),
        "positions": grouped("Cơ cấu chức vụ theo phân công", "Chức vụ", "positions"),
        "qualifications": grouped("Trình độ chuyên môn", "Trình độ", "qualifications"),
        "assignment-status": grouped("Tình trạng phân công công tác", "Tình trạng", "assignments"),
        "assignments": spec(
            "Phân công công tác",
            "records",
            "full_name position_name start_date end_date assignment_status",
            "Nhân viên|Chức vụ|Bắt đầu|Kết thúc|Tình trạng",
            view="assignments",
        ),
    },
    "academic": {
        "overview": overview("Tổng quan đào tạo", "academic"),
        "students-by-faculty": grouped("Sinh viên theo khoa", "Khoa", "students-by-faculty"),
        "students-by-major": grouped("Sinh viên theo ngành", "Ngành đào tạo", "students-by-major"),
        "students": spec(
            "Danh sách sinh viên",
            "records",
            "student_code full_name student_status",
            "Mã sinh viên|Họ và tên|Tình trạng học tập",
            view="students",
        ),
        "programs": spec(
            "Chương trình đào tạo",
            "records",
            "program_code program_name degree_level duration_years status",
            "Mã chương trình|Tên chương trình|Bậc học|Số năm|Tình trạng",
            view="programs",
        ),
        "courses": spec(
            "Học phần",
            "records",
            "course_code course_name credit_hours status",
            "Mã học phần|Tên học phần|Tín chỉ|Tình trạng",
            view="courses",
        ),
        "classes": spec(
            "Lớp học phần",
            "records",
            "class_code room max_capacity class_status",
            "Mã lớp|Phòng học|Sĩ số tối đa|Tình trạng",
            view="classes",
        ),
        "teaching": spec(
            "Phân công giảng dạy",
            "records",
            "class_code full_name teaching_role assigned_from assigned_to",
            "Mã lớp|Giảng viên|Vai trò|Bắt đầu|Kết thúc",
            view="teaching",
        ),
        "enrollments": spec(
            "Đăng ký học phần",
            "records",
            "student_code class_code enrollment_date enrollment_status",
            "Mã sinh viên|Mã lớp|Ngày đăng ký|Tình trạng",
            view="enrollments",
        ),
        "grades": spec(
            "Kết quả học tập",
            "records",
            "student_code class_code midterm_score final_score total_score letter_grade",
            "Mã sinh viên|Mã lớp|Giữa kỳ|Cuối kỳ|Tổng kết|Điểm chữ",
            view="grades",
        ),
    },
    "admissions": {
        "overview": overview("Tổng quan tuyển sinh", "admissions"),
        "applicants": spec(
            "Danh sách thí sinh",
            "records",
            "full_name high_school_name province",
            "Họ và tên|Trường phổ thông|Tỉnh, thành phố",
            view="applicants",
        ),
        "applications": admissions("Hồ sơ xét tuyển", "applications"),
        "result-counts": grouped("Số hồ sơ theo kết quả xét tuyển", "Kết quả", "results"),
        "results": admissions("Kết quả xét tuyển", "results"),
        "enrollment-counts": grouped(
            "Số hồ sơ theo tình trạng nhập học", "Tình trạng", "enrollment"
        ),
        "enrollment": admissions("Xác nhận nhập học", "enrollment"),
        "majors": grouped("Tuyển sinh theo ngành", "Ngành", "majors"),
        "methods": grouped("Tuyển sinh theo phương thức", "Phương thức", "methods"),
        "years": grouped("Tuyển sinh theo năm", "Năm tuyển sinh", "years"),
    },
}

COMMON = {
    "uploads": spec(
        "Tình hình nạp dữ liệu",
        "files",
        "dataset filename uploaded_at rows status",
        "Bộ dữ liệu|Tên tệp|Ngày nạp|Dòng nguồn|Tiếp nhận tệp",
        "Ngày nạp",
    ),
    "processing": spec(
        "Kết quả xử lý dữ liệu",
        "files",
        "dataset filename uploaded_at review_status summary_status update_status processing_status",
        "Bộ dữ liệu|Tên tệp|Ngày nạp|Kiểm tra và làm sạch|Tổng hợp|Cập nhật vào hệ thống|Kết quả",
        "Ngày nạp",
    ),
    "quality": spec(
        "Chất lượng dữ liệu",
        "files",
        "dataset filename uploaded_at rows valid_rows merged_rows rows_to_fix",
        "Bộ dữ liệu|Tên tệp|Ngày nạp|Dòng nguồn|Dòng hợp lệ|Dòng trùng được gộp|Dòng cần sửa",
        "Ngày nạp",
    ),
    "corrections": spec(
        "Tiến độ yêu cầu sửa lỗi",
        "issues",
        "title dataset assignee_name status updated_at",
        "Yêu cầu|Bộ dữ liệu|Người phụ trách|Tiến độ|Cập nhật",
        "Ngày cập nhật yêu cầu",
    ),
    "activity": spec(
        "Hoạt động nạp dữ liệu của nhân viên",
        "files",
        "uploader dataset filename uploaded_at rows processing_status",
        "Người nạp|Bộ dữ liệu|Tên tệp|Ngày nạp|Dòng nguồn|Kết quả",
        "Ngày nạp",
    ),
    "approvals": spec(
        "Lịch sử phê duyệt quy tắc kiểm tra",
        "approvals",
        "dataset version status date",
        "Bộ dữ liệu|Phiên bản|Quyết định|Thời điểm",
        "Ngày ra quyết định",
    ),
}

STATUS = {
    "ACTIVE": "Đang hoạt động",
    "INACTIVE": "Ngừng hoạt động",
    "OPEN": "Đang mở",
    "APPLIED": "Đã đăng ký",
    "WAITLISTED": "Danh sách chờ",
    "ACCEPTED": "Trúng tuyển",
    "REJECTED": "Từ chối",
    "CONFIRMED": "Đã xác nhận",
    "DECLINED": "Đã từ chối",
    "WITHDRAWN": "Đã rút",
    "ENROLLED": "Đang học",
    "GRADUATED": "Đã tốt nghiệp",
    "RESIGNED": "Đã nghỉ việc",
    "BACHELOR": "Đại học",
    "MASTER": "Thạc sĩ",
    "PRIMARY_LECTURER": "Giảng viên chính",
    "ASSISTANT_LECTURER": "Giảng viên hỗ trợ",
    "QUEUED": "Đang chờ",
    "RUNNING": "Đang xử lý",
    "PROCESSING": "Đang xử lý",
    "RETRY_WAIT": "Chờ thử lại",
    "FAILED": "Thất bại",
    "BLOCKED": "Chưa đủ điều kiện",
    "PENDING": "Đang chờ",
    "NO_DATA": "Không có dữ liệu để cập nhật",
    "AWAITING_REVIEW": "Chờ kiểm tra",
    "RECEIVED": "Đã tiếp nhận tệp",
    "COMPLETED": "Đã cập nhật vào hệ thống",
    "SYNCED": "Cập nhật thành công",
    "SUCCESS": "Thành công",
    "SUCCEEDED": "Thành công",
    "PUBLISHED": "Kiểm tra thành công",
    "PUBLISHED_WITH_QUARANTINE": "Kiểm tra xong, có dữ liệu cần sửa",
    "QUARANTINED": "Có dữ liệu cần sửa",
    "NEEDS_FIX": "Có dữ liệu cần sửa",
    "NOT_STARTED": "Chưa bắt đầu",
    "SKIPPED": "Không thực hiện",
    "SUPERSEDED": "Đã có lần xử lý thay thế",
    "ASSIGNED": "Đang xử lý",
    "PENDING_VERIFICATION": "Chờ xác minh",
    "VERIFIED": "Đã xác minh",
    "APPROVED": "Đã phê duyệt",
    "REVOKED": "Đã thu hồi",
}


@dataclass(frozen=True)
class PublishedTopic:
    entity: str
    metric: str
    description: str
    dimension: str | None = None


def published(title, label, code, unit="Số bản ghi"):
    return spec(
        title,
        "published",
        "name count dataset source updated_at",
        f"{label}|{unit}|Bộ dữ liệu|Lần nạp|Ngày cập nhật",
        "Ngày cập nhật báo cáo",
        code,
    )


PUBLISHED = {
    "hr": {
        "work-status": (
            published("Tình trạng công tác theo nguồn", "Tình trạng", "work-status"),
            PublishedTopic(
                "import_hr_employee_v1",
                "record_count_by_employee_status",
                "Đếm dòng hồ sơ theo tình trạng công tác trong từng lần tổng hợp.",
                "employee_status",
            ),
        ),
        "academic-degree": (
            published("Học vị của giảng viên theo nguồn", "Học vị", "academic-degree"),
            PublishedTopic(
                "import_hr_employee_v1",
                "record_count_by_academic_degree",
                "Đếm dòng hồ sơ nhân sự theo học vị ghi trong từng nguồn.",
                "academic_degree",
            ),
        ),
    },
    "academic": {
        "student-source": (
            published("Quy mô hồ sơ sinh viên theo nguồn", "Nội dung", "student-source"),
            PublishedTopic(
                "import_academic_student_v1",
                "record_count",
                "Đếm dòng hồ sơ sinh viên trong từng nguồn.",
            ),
        ),
        "program-level": (
            published("Chương trình theo bậc đào tạo", "Bậc đào tạo", "program-level"),
            PublishedTopic(
                "import_academic_program_v1",
                "record_count_by_degree_level",
                "Đếm chương trình theo bậc đào tạo trong từng nguồn.",
                "degree_level",
            ),
        ),
        "course-source": (
            published("Học phần theo nguồn", "Nội dung", "course-source"),
            PublishedTopic(
                "import_academic_course_v1", "record_count", "Đếm dòng học phần trong từng nguồn."
            ),
        ),
    },
    "admissions": {
        "application-status": (
            published("Tình trạng hồ sơ xét tuyển theo nguồn", "Tình trạng", "application-status"),
            PublishedTopic(
                "import_admissions_registration_v1",
                "record_count_by_admission_status",
                "Đếm dòng hồ sơ theo tình trạng xét tuyển trong từng nguồn.",
                "admission_status",
            ),
        ),
        "application-year": (
            published("Hồ sơ theo năm tuyển sinh và nguồn", "Năm tuyển sinh", "application-year"),
            PublishedTopic(
                "import_admissions_registration_v1",
                "record_count_by_year_label",
                "Đếm hồ sơ theo năm tuyển sinh trong từng nguồn.",
                "year_label",
            ),
        ),
    },
}

DEGREES = {
    "BACHELOR": "Đại học",
    "MASTER": "Thạc sĩ",
    "DOCTOR": "Tiến sĩ",
    "DOCTORATE": "Tiến sĩ",
    "PH.D.": "Tiến sĩ",
    "PHD": "Tiến sĩ",
    "M.SC.": "Thạc sĩ",
    "M.SC": "Thạc sĩ",
    "MSC": "Thạc sĩ",
}
