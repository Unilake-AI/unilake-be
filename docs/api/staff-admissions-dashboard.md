# Dashboard Tuyển sinh dành cho Staff

## API contract

`GET /api/v1/staff/dashboard?domain=admissions`

Gửi Bearer token của tài khoản có phạm vi Tuyển sinh. API kiểm tra vai trò đang hiệu lực, phòng ban và nguồn. Khi có nhiều nguồn, dùng `dataset_id` do `sources[]` cung cấp. Các số liệu tuân theo nguồn và phạm vi được phép của Dashboard Staff.

| Contract | Trước | Sau |
| --- | --- | --- |
| Route | `GET /staff/dashboard?domain=admissions` | Giữ route và quyền |
| Bộ lọc | `dataset_id`, `year_label`, `major_code`, `method_code`, `admission_status` | Giữ nguyên, thêm `granularity=day\|week\|month` cho Tuyển sinh, mặc định `month` |
| Phản hồi | `domain`, `dataset_id`, `sources`, `filters`, `metrics`, `charts`, `checks` | Giữ các trường hiện có, thêm `admissions_analytics` cho domain Tuyển sinh và `unit_kind` trên chỉ số Tuyển sinh |
| Biểu đồ | Hồ sơ theo ngành, phương thức và tiến độ | Giữ label, kiểu point và drill-down, thêm biểu đồ xu hướng theo ngày đăng ký |

Request ví dụ:

```text
GET /api/v1/staff/dashboard?domain=admissions&dataset_id=1&year_label=2026&major_code=CNTT&method_code=HB&granularity=week
```

Swagger dùng response model `StaffDashboard`. Các giá trị granularity ngoài tập cho phép trả HTTP 422. Domain hoặc nguồn ngoài quyền tiếp tục dùng HTTP 404.

## Response schema bổ sung

| Đường dẫn | Kiểu và ý nghĩa |
| --- | --- |
| `admissions_analytics.state` | `AVAILABLE`, `NO_SOURCE` hoặc `NO_DATA`. Bộ lọc hợp lệ không có bản ghi khớp trên nguồn đã có dữ liệu trả `AVAILABLE` với số lượng 0. |
| `admissions_analytics.unit` | `application`, đơn vị mặc định của các nhóm. |
| `admissions_analytics.application_count` | Số hồ sơ xét tuyển nằm trong cùng bộ lọc với KPI `applications`. |
| `admissions_analytics.confirmed_applicant_count` | Số `applicant_id` duy nhất có ít nhất một hồ sơ trúng tuyển đã xác nhận trong cùng phạm vi. `confirmed_applicant_unit` là `applicant`. |
| `admissions_analytics.by_major[]` | `major_code`, `major_name`, `application_count`, `finalized_count`, `admitted_count`, `rejected_count`, `pending_result_count`, `confirmed_count`. |
| `admissions_analytics.by_method[]` | `method_code` có thể là `null`, `method_name`, `application_count`, `share_pct`. Nhóm mã trống/không xác định có nhãn **Chưa xác định phương thức** và được tính trong mẫu số. |
| `admissions_analytics.unknown_method_count` | Số hồ sơ thuộc nhóm chưa xác định phương thức. |
| `admissions_analytics.registration_trend` | `granularity`, `missing_application_date_count`, `points[]`. Mỗi point có `period_start`, `period_end` dạng ISO date và `application_count`. Hai đầu khoảng đều được tính. Tuần bắt đầu thứ Hai. |
| `metrics[].unit_kind` | `applicant` cho thí sinh và `application` cho hồ sơ. Chuỗi đơn vị tiếng Việt trong `metrics[].unit` giữ nguyên. |

Khi tổng bằng 0, `by_method` trả mảng rỗng và tỷ trọng không áp dụng. Các tỷ trọng được làm tròn hai chữ số thập phân. Tổng tỷ trọng hiển thị có thể chênh 0,01 điểm phần trăm do làm tròn từng nhóm.

### Định nghĩa kết quả

- `finalized_count` = `ACCEPTED` hoặc `REJECTED`.
- `admitted_count` = `ACCEPTED`.
- `rejected_count` = `REJECTED`.
- `pending_result_count` = `APPLIED` hoặc `WAITLISTED`.
- `confirmed_count` = hồ sơ `ACCEPTED` có `enrollment_status=CONFIRMED`. Đây là một phần của chỉ số trúng tuyển và thuộc chiều nhập học.
- Xu hướng chỉ dùng `app.admission.application_date`. Hồ sơ thiếu ngày được đếm ở `missing_application_date_count` và không đi vào chuỗi thời gian.

## SQL và phạm vi

Repository dùng lại projection và bộ lọc của danh sách hồ sơ Staff. Truy vấn loại trùng theo bản ghi có khóa `admission_id`. Mối quan hệ tới ngành, phương thức và năm là nhiều-một. Đối chiếu lineage dùng `EXISTS` theo namespace và quyền sở hữu phòng ban, nên nhiều ánh xạ nguồn không nhân bản dòng.

PostgreSQL tính các chiều ngành, phương thức, thời gian và tổng chung trong một truy vấn `GROUPING SETS`. Số hồ sơ dùng `COUNT(*)` trên tập đã loại trùng, trạng thái dùng `COUNT(*) FILTER`, và số thí sinh xác nhận dùng `COUNT(DISTINCT applicant_id)` có điều kiện. KPI hồ sơ và breakdown lấy cùng kết quả SQL. Tỷ trọng phương thức lấy số của nhóm chia tổng hồ sơ của chính truy vấn.

## Tích hợp Frontend

1. Gửi một request Dashboard kèm các bộ lọc hiện hành. Khi nhận `admissions_analytics`, dùng trực tiếp các nhóm do Backend trả về, kể cả khi mảng rỗng.
2. Dùng `by_major` cho số lượng và kết quả theo ngành. Hiển thị `confirmed_count` như một chỉ số riêng, vì nó đã nằm trong `admitted_count`.
3. Dùng `share_pct` cho nhãn tỷ trọng. Hiển thị nhóm chưa xác định khi có bản ghi với `method_code: null`.
4. Dùng `registration_trend.points` và hiển thị số hồ sơ thiếu ngày ở chú thích riêng. Với drill-down của biểu đồ tương thích cũ, chuyển nguyên `application_from` và `application_through` cho API danh sách ứng dụng.
5. Các KPI và biểu đồ cũ vẫn hoạt động với `metrics[]` và `charts[]`. Repo Frontend và bộ sinh type của Frontend không thay đổi trong đợt này.

## Backend Gap

Đã giải quyết các mục 8.1, 8.2 và 8.3 của `STAFF_BACKEND_GAP.md`. Phần bộ lọc trong 8.5 đã đồng bộ các chiều hiện có gồm năm, ngành, phương thức và trạng thái hồ sơ. Chỉ tiêu, đợt tuyển sinh, tỷ lệ hoàn thành chỉ tiêu và hoàn tất nhập học vẫn cần nguồn hoặc quy tắc nghiệp vụ được xác nhận. Không có migration.

## Kết quả kiểm thử

- Bộ regression Backend mặc định có 1.941 test đạt và 172 test bỏ qua theo cấu hình môi trường.
- Bộ tích hợp PostgreSQL cho thống kê Tuyển sinh có 6 test đạt. Các ca 0, 20, 100, 101 và 1.200 hồ sơ đối chiếu KPI với tổng theo ngành, phương thức và thời gian. Ở ca 1.200 hồ sơ, API danh sách vẫn phân trang 100 dòng.
- Bộ Staff Workspace trên Docker QA có 4 test đạt với xác thực QA. OpenAPI của container đang chạy công bố `granularity` và schema `admissions_analytics`. Ruff và `git diff --check` đều đạt.
