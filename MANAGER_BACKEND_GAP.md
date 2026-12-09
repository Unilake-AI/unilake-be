# MANAGER BACKEND GAP & ANALYTICS FOUNDATION

Cập nhật sau khi triển khai **Department Manager Analytics Foundation** trên Backend (`Unilake-BE`).

## 1. Danh sách API

### 1.1 API đã tái sử dụng (giữ nguyên hợp đồng)
- `GET /api/v1/manager/context`: Ngữ cảnh role, lĩnh vực và phòng ban phụ trách.
- `GET /api/v1/manager/overview`: Tổng quan nguồn Gold và phiếu chất lượng.
- `GET /api/v1/manager/analytics`: Truy vấn chỉ số Gold hiện hành.
- `GET /api/v1/manager/business-statistics/{domain}/{report}`: Thống kê nhóm nghiệp vụ.
- `GET /api/v1/manager/reports/{domain}` & `GET /api/v1/manager/reports/{domain}/{code}`: Report Center (preview, PDF, XLSX).
- `GET /api/v1/manager/issues`, `GET /api/v1/manager/issues/stats`, `GET /api/v1/manager/issues/{issue_id}`: Giám sát phiếu chất lượng dữ liệu.
- `GET /api/v1/manager/catalog`, `/catalog/{dataset_id}`, `/catalog/{dataset_id}/lineage`, `/catalog/{dataset_id}/summary`.
- `GET /api/v1/manager/analysis-options`, `/publication-trend`, `/query-history`, `/ai-capabilities`.

### 1.2 API mới triển khai
| Endpoint | Mục đích | Quyền yêu cầu |
| --- | --- | --- |
| `GET /api/v1/manager/metrics/registry` | Trả về Metric Definition Registry (lọc theo `domain` trong phạm vi được cấp quyền) | `ACADEMIC_MANAGER`, `ADMISSIONS_MANAGER`, `HR_MANAGER` |
| `GET /api/v1/manager/dashboard` | Phân tích nghiệp vụ theo từng phòng ban (`academic`, `admissions`, `hr`), tái sử dụng logic tổng hợp của Staff (`staff_business_repo`, `staff_admissions_analytics`) | Role Manager tương ứng domain + phòng ban `ACTIVE` |
| `GET /api/v1/manager/quality/datasets` | Tổng hợp chất lượng theo từng dataset, phân biệt `VERIFIED` với `GOLD_UPDATED`, không gộp tỷ lệ chéo dataset | Role Manager tương ứng domain + phòng ban `ACTIVE` |
| `GET /api/v1/manager/ingestion` | Giám sát hoạt động nhập liệu chỉ đọc trong phòng ban, tái sử dụng `staff_file_repo.PIPELINE`, không lộ thông tin xác thực lưu trữ | Role Manager tương ứng domain + phòng ban `ACTIVE` |
| `GET /api/v1/manager/academic/teaching/courses` | Lượt đăng ký theo học phần (`course_code`, `course_name`, `section_count`, `enrollment_count`, `unique_students`), chỉ tính đăng ký hợp lệ | `ACADEMIC_MANAGER` + phòng ban `ACTIVE` |
| `GET /api/v1/manager/academic/teaching/lecturers` | Phân bổ giảng viên (`assigned_lecturers_count`, `classes_count`, `assigned_enrollments_count`) | `ACADEMIC_MANAGER` + phòng ban `ACTIVE` |
| `GET /api/v1/manager/academic/teaching/sections` | Danh sách lớp học phần chỉ đọc & drill-down (`class_code`, `course_name`, `faculty_name`, `lecturer_name`, `enrolled_count`, `max_capacity`, `semester_label`, `class_status`), hỗ trợ tìm kiếm, lọc (`unassigned_only=true`), sắp xếp và phân trang server-side | `ACADEMIC_MANAGER` + phòng ban `ACTIVE` |

## 2. Quy tắc phân quyền (Authorization Foundation)
- Mọi endpoint `/api/v1/manager/*` sử dụng `current_manager` (`ManagerAccess`), kiểm tra giao giữa JWT roles và `active_roles` trong DB, đối chiếu với `active_departments`.
- Không mở rộng quyền Staff để Manager gọi trực tiếp `/api/v1/staff/*`.
- Chặn truy cập chéo lĩnh vực (`403 MANAGER_SCOPE_REQUIRED`) và chặn khi phòng ban không khớp hoặc không hoạt động.
- Không cấp quyền upload, sửa dữ liệu nguồn, giao việc hoặc chạy pipeline mặc định cho Manager.
- Duyệt mapping revision chỉ được phép khi có governance grant hợp lệ qua module `governance`.

## 3. Metric Definition Registry & Availability Status
Định nghĩa tập trung tại `app/modules/manager/metric_registry.py`:
- Mỗi chỉ số có: `metric_key`, `business_label`, `business_definition`, `counting_unit`, `unit_label`, `data_source`, `aggregation_formula`, `supported_filters`, `required_permissions`, `availability_status`, `data_freshness`.
- Phân biệt rõ trạng thái:
  - `AVAILABLE`: Có dữ liệu (bao gồm giá trị `0` thực tế khi tập cha tồn tại).
  - `NO_DATA`: Không có bản ghi nào trong phạm vi lọc.
  - `NOT_EVALUATED`: Mẫu số bằng `0` (ví dụ `pass_rate` khi `graded_enrollments = 0`, `acceptance_rate` khi `decided_count = 0`, `confirmation_rate` khi `admitted_count = 0`).
  - `UNSUPPORTED_API`: Nghiệp vụ chưa hỗ trợ (`gpa`, `admission_quota`).
  - `UNPUBLISHED`: Chưa có nguồn dữ liệu đang hoạt động / chưa xuất bản.

### Chỉ số theo phòng ban
- **Academic (`academic`)**:
  - **Metrics (`metrics[]`)**: `unique_students`, `active_students` (phân biệt với `enrolled_students_in_period`), `total_programs` (đếm `DISTINCT program_id`, không đếm phiên bản `curriculum`, chỉ lọc theo khoa/ngành), `total_classes`, `unassigned_sections`, `lecturer_assignment_rate` (`assigned_sections / sections_requiring_lecturer × 100`, 1 lớp nhiều giảng viên chỉ tính 1), `assigned_lecturers_count`, `total_enrollments`, `graded_enrollments`, `ungraded_enrollments` (không tính là không đạt), `passed_enrollments`, `failed_enrollments`, `pass_rate`, `grade_completion_rate`, `incomplete_student_profiles` (đếm sinh viên duy nhất thiếu trường bắt buộc theo `academic_student` Import Contract trên `app.student`, tách biệt bản ghi cách ly).
  - **Charts (`charts[]`)**: `students_by_faculty`, `students_by_major`, `students_by_cohort`, `classes_by_semester`, `sections_by_faculty`, `enrollments_by_faculty`, `avg_class_size_by_faculty`, `enrollments_by_course`, `classes_by_lecturer`, `class_size_distribution`, `student_enrollment_trend` (tối đa 6 học kỳ gần nhất, không mock lịch sử), `pass_rate_by_major`, `faculty_performance`.
  - **Typed Sections trên `ManagerDashboardResponse`**: `student_enrollment_trend`, `lecturer_assignment`, `pass_rate_by_major`, `incomplete_student_profiles`, `faculty_performance` (tính trực tiếp từ lượt đăng ký toàn khoa, không trung bình cộng các ngành; chỉ có `previous_pass_rate` & `change_pp` khi có học kỳ liền trước thực tế).
- **Admissions (`admissions`)**: Tái sử dụng `staff_admissions_analytics.aggregate`. Gồm `unique_applicants` (phân biệt với hồ sơ và không đếm `CONFIRMED` thành thí sinh), `total_applications`, `pending_count`, `decided_count`, `admitted_count`, `rejected_count`, `confirmed_count`, `acceptance_rate` (`admitted / decided`), `confirmation_rate` (`confirmed / admitted`). Biểu đồ (`chart_id`): `breakdown_by_major`, `breakdown_by_method`, `registration_trend`.
- **HR (`hr`)**: `unique_employees` (không cộng `Lecturer` vì `Lecturer` là bảng mở rộng 1:1 của `Employee`), `active_employees`, `total_lecturers`, `total_departments`, `active_assignments`, `total_qualifications`. Biểu đồ (`chart_id`): `employees_by_department`, `assignments_by_department`, `lecturers_by_academic_title`, `lecturers_by_academic_degree`, `lecturers_by_faculty`.

## 4. Hướng dẫn tích hợp cho Frontend
1. Gọi `GET /api/v1/manager/context` để lấy `default_domain`, `domains`, `departments`.
2. Gọi `GET /api/v1/manager/dashboard?domain=<domain>&...` để render KPI cards và biểu đồ:
   - Dùng `metric_key` và `chart_id` làm identifier ổn định (không dùng chuỗi tiếng Việt).
   - Kiểm tra `availability_status` trước khi format `value`: chỉ hiển thị số khi `AVAILABLE`; hiển thị trạng thái phù hợp cho `NO_DATA`, `NOT_EVALUATED`, `UNPUBLISHED`, `UNSUPPORTED_API`.
3. Gọi `GET /api/v1/manager/quality/datasets` kết hợp `/api/v1/manager/issues` cho màn hình giám sát chất lượng; hiển thị rõ `verified_issues` tách biệt với `gold_updated` / `gold_sync_status`.
4. Gọi `GET /api/v1/manager/ingestion` cho màn hình giám sát nhập liệu chỉ đọc của phòng ban.

## 5. Kết quả kiểm thử
- Suite: `tests/test_academic_manager_dashboard_contracts.py`, `tests/test_manager_analytics_foundation.py`, `tests/test_manager_api.py`, `tests/test_manager_v1.py`, `tests/test_manager_report_center.py`.
- Kết quả: **83 passed, 3 skipped** (3 test live PostgreSQL/QA API bỏ qua khi không có DB fixture cục bộ).

## 6. Nghiệp vụ còn thiếu nguồn dữ liệu / Ngoài phạm vi (Out of Scope)
- **Academic**: GPA, tín chỉ tích lũy (chưa có quy chế tính chính thức).
- **Admissions**: Chỉ tiêu tuyển sinh (`admission_quota`), đợt tuyển sinh, trạng thái hoàn tất nhập học tách biệt với `CONFIRMED`.
- **HR**: Xếp hạng trình độ cao nhất (chưa có bảng quy tắc xếp hạng), lịch sử biến động nhân sự, Payroll, Attendance, Leave Management.
- **Khác**: AI executor, Predictive Analytics, Manager CRUD, quản lý công việc tổng quát.
