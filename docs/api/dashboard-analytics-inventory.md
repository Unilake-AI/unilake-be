# Thống kê API dashboard và phân tích

Cập nhật: 10/12/2026. Kiểm tra trên DB local (`unilake`, Docker), gọi bằng user thật của từng vai trò, phiên DB luôn rollback.

## 1. Tổng quan

| Nhóm | Số API | Tiền tố | Đọc dữ liệu từ đâu | Tình trạng |
|---|---:|---|---|---|
| A. Dashboard theo vai trò (mới) | 35 | `/{staff\|manager}/{domain}/dashboard/*`, `/viewer/dashboard/*` | Bảng nghiệp vụ có dấu vết Gold từ dataset của phòng | Chạy đúng, số khớp thực tế |
| B. Thống kê chuyên sâu `/stats` | 34 | `/manager/{domain}/stats/*`, `/staff/stats/{domain}/*`, `/viewer/stats/*` | Bảng nghiệp vụ có dấu vết Gold (`stats_query_for`, `published_counts`); riêng `pipeline-workload` và `data-governance-health` đọc bảng vận hành | Chạy đúng |
| C. Dashboard/phân tích cũ | 22 | `/manager/dashboard`, `/manager/overview`, `/staff/dashboard`, `/viewer/overview`… | Trộn: bảng nghiệp vụ qua hàm lọc cũ `query_for`, hoặc bảng tổng hợp Gold `gold.current_metrics` | Chạy được; phần nhân sự của manager sai phạm vi (mục 7) |
| D. Vận hành pipeline & chất lượng | ~20 | `/ingestion/*`, `/pipeline/*`, `/data-quality-issues/*`, `/quarantine-records/*`… | Bảng vận hành (upload, làm sạch, lỗi, Gold job) | Không phải số liệu nghiệp vụ |

**Ba loại nguồn dữ liệu:**

- **Bảng nghiệp vụ có dấu vết Gold** (`app.student`, `app.admission`, `app.employee`…, lọc qua `app.gold_record_identity` → `app.gold_job` → `app.dataset` đang hoạt động). Mỗi bản ghi là một dòng; import lại thì cập nhật, không nhân đôi. **Đây là nguồn chuẩn cho số liệu nghiệp vụ.**
- **Bảng tổng hợp Gold** (`gold.current_metrics`): số đếm đã tính sẵn **theo từng file công bố**. Mỗi file khác tên tạo một bản công bố riêng, nên cộng các bản sẽ đếm trùng. Ví dụ trên DB local: cộng lại ra 200 sinh viên (thực tế 100) và 145 học phần (thực tế 12). Chỉ dùng để xem trạng thái công bố hoặc khám phá số liệu theo file.
- **Bảng vận hành**: `ingestion_job`, `cleaning_run`, `data_quality_issue`, `gold_scope`, `gold_sync_job`… Dùng để theo dõi pipeline.

## 2. Hợp đồng dữ liệu chung

### 2.1 `RoleDashboardResponse` (nhóm A)

```jsonc
{
  "meta": {
    "schema_version": "1.0", "metric_definition_version": "2026-12-10",
    "role": "HR_STAFF", "domain": "hr", "report": "overview",
    "data_layer": "OPERATIONAL",          // viewer: "PUBLISHED"
    "data_state": "READY",                // READY | NO_DATA | NO_SOURCE | PARTIAL | UNPUBLISHED
    "generated_at": "...", "timezone": "Asia/Ho_Chi_Minh",
    "applied_filters": {...}, "source_dataset_ids": [3,4,5],
    "warnings": ["..."],                  // cách hiểu đúng số liệu, nên hiển thị cho người dùng
    "snapshot_id": null
  },
  "kpis":   [StatKpiCard],
  "charts": [StatChart],
  "items":  [{...}],                      // bảng chi tiết/phân trang của báo cáo
  "total": 112, "limit": 25, "offset": 0, // chỉ có khi báo cáo có danh sách
  "unsupported": ["..."]                  // chỉ số chưa đủ nguồn để tính
}
```

- Mọi báo cáo nhận `dataset_id`, `limit` (1–100, mặc định 25), `offset`. Bộ lọc nghiệp vụ tùy lĩnh vực:
  - tuyển sinh: `year_label`, `major_code`, `method_code`, `application_from`, `application_through`
  - đào tạo: `academic_year`, `semester_code`, `faculty_code`, `major_code`, `year_label`
  - nhân sự: `department_code`, `position_code`, `horizon_days` (7–180, mặc định 60)
  - báo cáo xu hướng: thêm `granularity` = `day|week|month`
  - `data-readiness`, `data-confidence` và mọi báo cáo viewer chỉ nhận `dataset_id`, `limit`, `offset`.
- OpenAPI liệt kê mọi bộ lọc cho mọi báo cáo, nhưng truyền bộ lọc không áp dụng sẽ bị **422 `UNSUPPORTED_DASHBOARD_FILTER`**.
- Lỗi: 403 `DASHBOARD_SCOPE_REQUIRED` (sai vai trò/phòng), 404 `DATASET_NOT_FOUND` (dataset ngoài phạm vi), 422 `INVALID_ACADEMIC_PERIOD` (học kỳ không thuộc năm học), 503 `DASHBOARD_UNAVAILABLE`.
- Header `Cache-Control: no-store`. Truy vấn chạy trong giao dịch REPEATABLE READ, READ ONLY, timeout 8 giây.

### 2.2 `StatsEnvelope` (nhóm B)

```jsonc
{
  "role_scope": "ACADEMIC_MANAGER", "domain": "academic",
  "data_freshness": "...", "availability_status": "AVAILABLE",
  "kpis": [StatKpiCard], "charts": [StatChart],
  "unsupported": [{"feature_key": "...", "label": "...", "reason": "..."}],
  "note": "..."
  // + trường riêng từng API, xem bảng mục 4
}
```

### 2.3 Thẻ KPI và biểu đồ (dùng chung A và B)

```jsonc
StatKpiCard = { "key", "label", "value", "unit", "unit_label",
                "availability_status",          // AVAILABLE | NO_DATA | NOT_EVALUATED | UNSUPPORTED_API | UNPUBLISHED
                "numerator", "denominator",     // có với tỷ lệ %
                "delta_value", "delta_pct", "note" }
StatChart   = { "chart_id", "title", "chart_type",   // bar | line | donut | stacked_bar | funnel | histogram | table
                "counting_unit", "unit_label", "data_source", "availability_status",
                "items": [{ "key", "label", "value", "extra": {...} }],
                "series": [{ "series_key", "label", "unit", "points": [...] }], "note" }
```

Quy ước hiển thị:

- `value: null` kèm `NOT_EVALUATED` nghĩa là **chưa đủ dữ liệu để kết luận**, hiển thị "—" hoặc "Chưa đánh giá", **không hiển thị 0**. Ví dụ: tỷ lệ trúng tuyển khi chưa có hồ sơ nào có kết quả.
- `value: 0` kèm `NO_DATA` nghĩa là đã đếm và không có bản ghi nào.
- Tỷ lệ % luôn kèm `numerator`/`denominator` để hiển thị "x/y".

## 3. Nhóm A: 35 dashboard theo vai trò

Một vai trò chỉ gọi được báo cáo của mình; vai trò khác nhận 403. Phạm vi là các dataset do phòng sở hữu: PTS (tuyển sinh), PDT (đào tạo), PNS (nhân sự). Viewer xem toàn trường.

### Tuyển sinh: `ADMISSIONS_STAFF` → `/staff/admissions/dashboard/*`, `ADMISSIONS_MANAGER` → `/manager/admissions/dashboard/*`

KPI chung của mọi báo cáo tuyển sinh: hồ sơ, thí sinh duy nhất, chưa có kết quả cuối, trúng tuyển, đã xác nhận, đang chờ xác nhận, chưa rõ trạng thái xác nhận, tỷ lệ trúng tuyển, tỷ lệ xác nhận.

| Staff | Manager | Ý nghĩa | Trả thêm |
|---|---|---|---|
| `overview` | `overview` | Tổng quan cohort đang lọc | Biểu đồ phễu Hồ sơ → Có kết quả → Trúng tuyển → Xác nhận |
| – | `conversion` | Chuyển đổi hồ sơ | Biểu đồ phễu như trên |
| `result-breakdown` | `program-performance` | Kết quả theo chương trình | `items` mỗi chương trình (hồ sơ, trúng tuyển, tỷ lệ), biểu đồ cột, phân trang |
| `registration-trend` | `intake-trend` | Hồ sơ theo thời gian đăng ký | `items` theo mốc ngày/tuần/tháng, biểu đồ đường, KPI hồ sơ thiếu ngày đăng ký |
| `work-queue` | `bottlenecks` | Hồ sơ đang tồn: chờ kết quả, chờ xác nhận, chưa rõ | `items` (mã hồ sơ, chương trình, `reason_code`, `age_days`), biểu đồ tuổi hồ sơ 0-7 / 8-30 / 31+ |
| `data-readiness` | – | Tình trạng dữ liệu từng dataset | `items` theo dataset: lần làm sạch mới nhất, dòng đạt/cách ly, issue mở, scope đã đồng bộ |

### Đào tạo: `ACADEMIC_STAFF` → `/staff/academic/dashboard/*`, `ACADEMIC_MANAGER` → `/manager/academic/dashboard/*`

KPI chung: hồ sơ sinh viên hiện tại, sinh viên đang học, sinh viên đăng ký trong kỳ, lượt chưa có điểm, có điểm nhưng chưa phân loại, tiến độ cập nhật điểm %, tỷ lệ đạt %.

| Staff | Manager | Ý nghĩa | Trả thêm |
|---|---|---|---|
| `overview` | `overview` | Tổng quan học vụ | `items` theo ngành (đăng ký, có điểm, đạt, trượt, tỷ lệ), biểu đồ lượt chưa có điểm |
| `grade-completion` | `learning-outcomes` | Tiến độ điểm (staff theo lớp) / kết quả học tập (manager theo ngành) | `items` + biểu đồ như trên |
| `student-profile-checks` | – | Sinh viên thiếu họ tên, ngày sinh hoặc giới tính | `items` cờ thiếu từng trường; KPI số hồ sơ thiếu |
| – | `student-scale` | Quy mô sinh viên | Biểu đồ sinh viên theo khoa, biểu đồ đường số đăng ký theo học kỳ |
| `section-readiness` | `attention-items` | Lớp cần xử lý: chưa có giảng viên, vượt sức chứa | `items` lớp (sĩ số, sức chứa, cờ); KPI lớp, chưa phân công, vượt sức chứa, tỷ lệ phân công |
| – | `teaching-allocation` | Toàn bộ lớp và tình trạng phân công | Như trên nhưng liệt kê mọi lớp |
| `data-readiness` | – | Như tuyển sinh | Như tuyển sinh |

### Nhân sự: `HR_STAFF` → `/staff/hr/dashboard/*`, `HR_MANAGER` → `/manager/hr/dashboard/*`

KPI chung: nhân sự trong phạm vi, đang công tác, có hồ sơ giảng viên, đang công tác chưa có phân công hiện hành (`NOT_EVALUATED` nếu chưa có dữ liệu phân công), thiếu email/điện thoại/ngày sinh (`note` ghi số thiếu theo từng trường).

| Staff | Manager | Ý nghĩa | Trả thêm |
|---|---|---|---|
| `overview` | `overview` | Tổng quan nhân sự | `items` + biểu đồ nhân sự theo đơn vị có phân công hiện hành |
| – | `workforce-distribution` | Phân bố nhân sự theo đơn vị | Như trên |
| `profile-completeness` | – | Nhân sự thiếu thông tin liên hệ/ngày sinh | `items` cờ thiếu; biểu đồ số thiếu theo từng trường |
| `qualification-coverage` | – | Độ phủ văn bằng | KPI có/chưa có văn bằng, độ phủ % (`NOT_EVALUATED` khi chưa có dữ liệu văn bằng); biểu đồ theo loại văn bằng |
| – | `lecturer-profile` | Cơ cấu học vị giảng viên | Biểu đồ + `items` theo học vị |
| `assignment-attention` | `assignment-horizon` | Phân công sắp hết hạn trong `horizon_days`, đã hết hạn, hoặc người đã nghỉ còn phân công | `items` (`reason_code`, `days_remaining`, `has_successor`); KPI số phân công và số người liên quan |
| `data-readiness` | `data-confidence` | Như tuyển sinh | Như tuyển sinh |

### Viewer (Ban Giám hiệu): `VIEWER` → `/viewer/dashboard/*`

| Báo cáo | Ý nghĩa | Trả về |
|---|---|---|
| `overview` | Toàn trường | KPI số tổng đã công bố (sinh viên, chương trình, học phần, lớp, đăng ký, thí sinh, hồ sơ, nhân sự, giảng viên) + số dataset/scope; `items` là số liệu Gold theo từng file (**không cộng các dòng**) |
| `academic`, `admissions`, `hr` | Từng lĩnh vực | Như trên, chỉ trong lĩnh vực đó |
| `data-availability` | Mức công bố | `items` mỗi dataset: số scope đăng ký/đã công bố, thời điểm công bố cũ nhất/mới nhất; `data_state` READY/PARTIAL/UNPUBLISHED |

## 4. Nhóm B: 34 API `/stats`

KPI ghi theo `key` (giá trị đo trên DB local ngày 10/12/2026 để tham khảo). Trường "Trả thêm" là danh sách riêng ngoài `kpis`/`charts`.

### Manager

| API | Ý nghĩa | KPI chính | Biểu đồ | Trả thêm |
|---|---|---|---|---|
| `/manager/academic/stats/overview` | Tổng quan đào tạo | `unique_students` 100, `active_students`, `total_programs` 28, `total_classes` 24, `lecturer_assignment_rate`, `pass_rate`, `grade_completion_rate`, `graduated_students`, `suspended_or_dropped_students` | SV theo bậc, xu hướng đăng ký, tỷ lệ đạt theo khoa | – |
| `…/academic/stats/students-retention` | Duy trì sinh viên theo khóa | `cohort_retention_rate`, `suspended_students`, `dropped_students`, `cohort_class_coverage_rate`, `students_with_failed_grades` | Cơ cấu duy trì theo khóa | `cohorts`, `by_faculty` |
| `…/academic/stats/teaching-capacity` | Năng lực giảng dạy | `lecturer_assignment_rate`, `unassigned_classes`, `capacity_utilization_rate` 33.33, `missing_room_classes` 24, `low_or_over_capacity_classes` | Lớp theo trạng thái, mức lấp đầy, tải tín chỉ giảng viên | `top_lecturers` |
| `…/academic/stats/exams-grades` | Điểm và kết quả | `total_enrollments` 300, `grade_completion_rate`, `pass_rate`, `avg_course_score_10` 8.0, `avg_course_grade_4`, `failed_enrollments` | Phân bố điểm chữ, histogram điểm, tiến độ điểm theo khoa | `high_fail_courses` |
| `…/academic/stats/curriculum-health` | Khung chương trình | `total_programs`, `programs_with_active_curriculum_rate`, `active_curricula_versions`, `curriculum_course_offering_coverage` | Học phần theo loại | `programs` |
| `/manager/admissions/stats/funnel` | Phễu tuyển sinh | `unique_applicants` 20, `total_applications` 20, `acceptance_rate`, `confirmation_rate`, `student_conversion_rate` | Phễu, so sánh theo năm | `funnel`, `by_year` |
| `…/admissions/stats/preferences-and-majors` | Nguyện vọng và ngành | `nv1_share_pct`, `nv1_confirmation_rate`, `active_majors_count` | Chuyển đổi theo thứ tự nguyện vọng, xếp hạng ngành | `by_preference`, `by_major` |
| `…/admissions/stats/score-distribution` | Phân bố điểm xét tuyển | `methods_evaluated`, `scored_applications`, `score_coverage_rate` | Histogram điểm chuẩn hóa | `methods` |
| `…/admissions/stats/geography-demographics` | Địa lý, giới tính | `provinces_covered`, `top_province_applicants` | Thí sinh theo tỉnh, theo giới tính | `top_provinces`, `top_high_schools` |
| `…/admissions/stats/timeline-and-quality` | Đính chính và chất lượng | `corrections_requested`, `corrections_applied`, `open_quality_issues`, `verified_quality_issues` | Dòng thời gian kép | – |
| `/manager/hr/stats/workforce-overview` | Tổng quan lực lượng | `unique_employees` 112, `active_employees` 92, `total_lecturers` 37, `departed_employees` 20, `resigned_profile_share` | Giới tính, nhóm tuổi, thâm niên, tuyển dụng theo năm | – |
| `…/hr/stats/organization-and-assignments` | Tổ chức và phân công | `active_assignments`, `assigned_unique_employees`, `multi_assignment_employees`, `expiring_assignments_60d` | Nhân sự theo đơn vị, theo cấp chức vụ | – |
| `…/hr/stats/lecturers-and-qualifications` | Giảng viên, văn bằng | `total_lecturers`, `phd_rate` 72.97, `prof_assoc_rate`, `total_qualifications` | Học vị, loại văn bằng | `by_department` |
| `…/hr/stats/teaching-engagement` | Tham gia giảng dạy | `lecturers_in_units`, `teaching_engagement_rate`, `advisor_lecturers` | Theo đơn vị | `by_department` |
| `…/hr/stats/data-governance` | Chất lượng hồ sơ nhân sự | `hr_profile_completeness_rate`, `hr_open_issues`, `hr_verified_issues` | Trường thiếu trong hồ sơ | `datasets` |

### Staff

| API | Ý nghĩa | KPI chính | Biểu đồ | Trả thêm |
|---|---|---|---|---|
| `/staff/stats/academic/overview` | Việc cần làm phòng đào tạo | `total_students`, `total_classes`, `missing_grade_due`, `classes_missing_lecturer`, `classes_missing_room` 24, `students_without_cohort` 100 | Backlog việc, SV theo khoa | – |
| `…/academic/class-operations` | Vận hành lớp | `classes_missing_lecturer`, `classes_low_enrollment`, `classes_over_capacity` | Tốc độ đăng ký | `classes_needing_attention` |
| `…/academic/grade-entry-progress` | Tiến độ nhập điểm | `classes_fully_graded`, `classes_partial_or_ungraded`, `missing_midterm_count`, `missing_final_count`, `grade_completion_rate` | Nhóm lớp theo tiến độ | `classes_needing_grades` |
| `…/academic/student-data-readiness` | Dữ liệu sinh viên | `students_missing_cohort`, `cohorts_missing_advisor`, `students_missing_dob` | Trường thiếu | `cohorts_without_advisor` |
| `/staff/stats/admissions/overview` | Việc cần làm phòng tuyển sinh | `total_applications`, `pending_review_applications`, `pending_confirmation_applications`, `missing_score_applications`, `open_corrections` | Hồ sơ theo trạng thái, xu hướng nộp | – |
| `…/admissions/pending-backlog` | Hồ sơ tồn | `pending_review_total`, `pending_confirmation_total`, `aging_over_30d` | Tuổi hồ sơ chờ | `backlog_items` |
| `…/admissions/applicant-data-quality` | Chất lượng hồ sơ thí sinh | `total_applicants`, `applicant_profile_completeness_rate`, `out_of_range_scores` | Trường thiếu | – |
| `…/admissions/corrections-and-audit` | Đính chính và nhật ký | `total_corrections`, `requested_corrections`, `applied_corrections`, `audit_events_count` | Đính chính theo thao tác | `recent_corrections` |
| `/staff/stats/hr/overview` | Việc cần làm phòng nhân sự | `total_employees`, `active_employees`, `active_without_assignment`, `expiring_assignments`, `incomplete_hr_profiles` | Theo trạng thái, backlog việc | – |
| `…/hr/assignment-monitoring` | Giám sát phân công (`expiring_within_days`) | `total_assignments`, `expiring_soon_assignments`, `overdue_active_assignments`, `departed_active_assignments` | Bất thường phân công | `action_items` |
| `…/hr/profile-completeness` | Độ đầy đủ hồ sơ | `employees_without_qualification`, `lecturers_missing_degree`, `lecturers_missing_research_field`, `email_coverage_rate` | Trường thiếu | – |
| `/staff/stats/{domain}/pipeline-workload` (×3) | Khối lượng upload và lỗi của phòng (`days`) | `recent_upload_jobs`, `upload_success_rate`, `my_assigned_issues`, `department_open_issues`, `avg_issue_resolution_hours` | Upload theo trạng thái, mã lỗi cách ly hàng đầu | `top_error_codes` |

Staff tuyển sinh: nếu không truyền `dataset_id`, hệ thống tự chọn nguồn tuyển sinh đầu tiên của phòng.

### Viewer

| API | Ý nghĩa | KPI chính | Biểu đồ | Trả thêm |
|---|---|---|---|---|
| `/viewer/stats/executive-overview` | Tổng quan điều hành | `gold_students_total` 100, `gold_applicants_total` 20, `gold_employees_total` 112, `ready_domains`, `open_quality_issues` | % nguồn đã công bố theo lĩnh vực | `pillars` (mỗi lĩnh vực: mức sẵn sàng, số nổi bật) |
| `/viewer/stats/academic-summary` | Đào tạo toàn trường | `gold_students`, `gold_programs`, `gold_classes`, `gold_enrollments` | SV theo trạng thái, bậc, khoa, khóa; lớp theo trạng thái | – |
| `/viewer/stats/admissions-summary` | Tuyển sinh toàn trường | `gold_distinct_applicants`, `gold_registrations` | Hồ sơ theo năm, phương thức, trạng thái; thí sinh theo tỉnh | – |
| `/viewer/stats/hr-summary` | Nhân sự toàn trường | `gold_employees`, `gold_lecturers`, `gold_assignments` | Theo trạng thái, học vị, học hàm, phân công theo đơn vị | – |
| `/viewer/stats/data-governance-health` | Sức khỏe dữ liệu | `university_cleaning_pass_rate`, `university_quarantined_records`, `university_open_issues`, `university_verified_issues` | Issue theo lĩnh vực | `domains` |

Tiền tố `gold_` được giữ để tương thích frontend. Giá trị đếm bản ghi nghiệp vụ đã đồng bộ từ Gold, không phải `record_count` theo file.

## 5. Nhóm C: Dashboard/phân tích cũ

| API | Ý nghĩa | Trả về | Nguồn | Nhận xét |
|---|---|---|---|---|
| `GET /manager/dashboard?domain=` | Dashboard manager đời đầu | `metrics[]` (`metric_key`, `business_label`, `value`, `availability_status`…), `charts[]`, `filters[]`; một số khối riêng đào tạo (`lecturer_assignment`, `incomplete_student_profiles`…) | Bảng nghiệp vụ, hàm cũ `query_for` | Nhân sự lọc theo **nơi làm việc** của nhân viên nên HR manager chỉ thấy 2 nhân sự. Đã sửa lỗi 503 (nhân sự) và lỗi ra 0 (tuyển sinh) |
| `GET /manager/overview` | Trạng thái dữ liệu của phòng | `datasets`, `sources` (current/failed…), `kpis` (danh sách số liệu Gold), `issues`, `hr_headcounts` | Gold + bảng nghiệp vụ (cũ) | `hr_headcounts` báo 114 nhân sự, 2 phân công, 1 phòng: sai phạm vi |
| `GET /manager/analytics` | Khám phá số liệu Gold | `items[]` (dataset, scope, entity, metric, dimensions, value), phân trang | `gold.current_metrics` | Số theo từng file; không cộng |
| `GET /manager/business-statistics/{domain}/{report}` | Đếm theo một cột (`workforce`, `students`, `results`…) | `items[]` nhóm → số, `total` | Bảng nghiệp vụ, hàm cũ | Với `dataset_id` chỉ đếm bản ghi do dataset đó import |
| `GET /manager/academic/teaching/{courses\|lecturers\|sections}` | Danh sách học phần, giảng viên, lớp và phân công | `items[]` phân trang (lớp: sĩ số, sức chứa, giảng viên…) | Bảng nghiệp vụ, hàm cũ | Dạng danh sách tra cứu, không phải KPI |
| `GET /manager/quality/datasets` | Chất lượng theo dataset | `items[]` (bản ghi đạt/lỗi/cách ly, issue, trạng thái công bố) | Bảng vận hành | – |
| `GET /manager/issues/stats` | Đếm phiếu lỗi | `total`, `assigned`, `pending_verification`, `verified` | Bảng vận hành | – |
| `GET /manager/metrics/registry` | Danh mục định nghĩa chỉ số | `[]` định nghĩa (nhãn, công thức, đơn vị, bộ lọc) | Hằng số trong code | Metadata |
| `GET /manager/reports/{domain}` / `/{code}` | Trung tâm báo cáo, xem trước hoặc xuất PDF/Excel | Danh mục báo cáo; báo cáo dạng bảng | Gold + bảng nghiệp vụ | Xuất PDF cần thư viện `reportlab` (đang thiếu trong môi trường test) |
| `GET /manager/catalog/{dataset_id}/summary` | Tóm tắt một dataset | Lần upload mới nhất, tiến độ pipeline, chất lượng, báo cáo liên quan | Bảng vận hành | – |
| `GET /manager/query-history` | Lịch sử hỏi đáp AI | `items[]` phân trang | Bảng hệ thống | – |
| `GET /staff/dashboard` | Dashboard staff đời đầu | `metrics[]` (`key`, `value`, `state`, `drilldown`…), `charts[]`, `filters[]`, `checks[]` | Bảng nghiệp vụ, hàm cũ | Trùng nội dung với `/staff/stats/*` và `/staff/*/dashboard/*` |
| `GET /viewer/overview`, `/viewer/domains/{domain}/overview` | Mức công bố từng lĩnh vực | `summary`, `domains[]` (trạng thái, số nguồn, `highlight_metric`) | Gold catalog | `highlight_metric` chỉ có khi lĩnh vực có đúng 1 file |
| `GET /viewer/domains/{domain}/analytics` | Khám phá số liệu Gold | Như `/manager/analytics` | `gold.current_metrics` | Số theo từng file |
| `GET /viewer/quality/overview`, `/viewer/quality/issues` | Chất lượng dữ liệu toàn trường | Số phiếu lỗi, mức công bố, độ mới; danh sách phiếu | Bảng vận hành | – |

## 6. Nhóm D: Vận hành pipeline và chất lượng (tham khảo)

`/datasets/stats`, `/ingestion/jobs/stats`, `/ingestion/jobs/metrics`, `/ingestion/imports/quality-review/{dataset_id}`, `/data-quality-issues[/stats|/assignees|/departments|/{id}…]`, `/quarantine-records/summary`, `/cleaning-runs/{run_id}/report`, `/pipeline/gold/metrics`, `/pipeline/gold/jobs/{job_id}/report`, `/pipeline/auto/overview`, `/pipeline/profiles/approval-overview`, `/pipeline/cleaning/ingestion-jobs/{id}/quality-profile`, `/governance/reports[/{code}]`, `/users/summary`.

Các API này theo dõi upload, làm sạch, cách ly, Gold job và phiếu lỗi; không trả số liệu nghiệp vụ. `/pipeline/auto/overview` cần truy cập kho file MinIO.

## 7. Trùng lặp, vấn đề còn lại và khuyến nghị

**Trùng nội dung.** Cùng một màn hình hiện có 2–3 API:

| Màn hình | API mới (khuyên dùng) | API trùng |
|---|---|---|
| Tổng quan phòng đào tạo (staff) | `/staff/academic/dashboard/overview` | `/staff/stats/academic/overview`, `/staff/dashboard` |
| Tổng quan nhân sự (manager) | `/manager/hr/dashboard/overview` | `/manager/hr/stats/workforce-overview`, `/manager/dashboard?domain=hr`, `hr_headcounts` trong `/manager/overview` |
| Phễu tuyển sinh (manager) | `/manager/admissions/dashboard/conversion` | `/manager/admissions/stats/funnel`, `/manager/dashboard?domain=admissions` |
| Tổng quan toàn trường (viewer) | `/viewer/dashboard/overview` | `/viewer/stats/executive-overview` |

Nhóm A trả về gọn và kèm cảnh báo cách đọc số. Nhóm B sâu hơn (độ tuổi, thâm niên, điểm, nguyện vọng…). Nhóm C nên bỏ dần sau khi frontend xác nhận không còn dùng.

**Chỉ số khi nguồn chưa có dữ liệu (đã sửa ở cả nhóm A và B).** Áp dụng chung quy ước mục 2.3:

- Chưa có bản ghi phân công nào trong phạm vi: "chưa phân công" trả `null` kèm `NOT_EVALUATED`, không trả 100%. Áp dụng cho `staff/stats/hr/overview.active_without_assignment` và KPI `unassigned` của nhóm A. Phân công hiện hành được xét ở **mọi đơn vị**, không chỉ phòng của người xem.
- Chưa có bản ghi văn bằng nào: `employees_without_qualification` và độ phủ văn bằng trả `NOT_EVALUATED`.
- Chỉ số gộp "thiếu email/điện thoại/ngày sinh" luôn có `note` tách theo trường (ví dụ "Thiếu email: 0; điện thoại: 0; ngày sinh: 112."): `incomplete_hr_profiles`, `hr_profile_completeness_rate`, KPI `incomplete` của nhóm A.
- `top_province_applicants` bỏ qua nhóm "Chưa cập nhật"; nếu không thí sinh nào có tỉnh thì trả `NOT_EVALUATED`. `provinces_covered.note` ghi số thí sinh chưa cập nhật tỉnh.

**Số liệu phản ánh dữ liệu mẫu**, không phải lỗi API: 1 năm tuyển sinh, 1 học kỳ, mọi điểm là B; chưa import kết quả xét tuyển, kết quả nhập học, phân công, văn bằng nhân sự; lớp chưa có phòng; sinh viên chưa gán lớp sinh hoạt.
