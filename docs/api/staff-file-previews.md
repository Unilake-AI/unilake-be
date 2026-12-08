# Xem trước tệp nhập liệu dành cho Staff

Cả hai API có tiền tố `/api/v1` và dùng Bearer token. Quyền xem nội dung giống quyền tải tệp gốc trong Staff File Explorer. Tài khoản phải thuộc phạm vi domain được phép và là người đã nạp chính job đó. Việc nhìn thấy metadata tệp của phòng ban không cấp quyền đọc nội dung. Các phản hồi thành công có `Cache-Control: private, no-store`.

## Request

| Route | Query |
| --- | --- |
| `GET /staff/files/{domain}/{job_id}/preview` | `sheet` tùy chọn (phân biệt hoa thường), `page`, `page_size`, `search` |
| `GET /staff/files/{domain}/{job_id}/normalized` | `page`, `page_size`, `search`, `status` tùy chọn |

`domain` là `hr`, `academic` hoặc `admissions`. `job_id` là mã lần nạp. `page` mặc định 1. `page_size` mặc định 25, tối đa 100. `search` tối đa 150 ký tự và tìm chuỗi con không phân biệt hoa thường. Với client dùng offset, `limit` ghi đè `page_size` và `offset` ghi đè vị trí tính từ `page`.

Các response model trong Swagger `/docs` và `/openapi.json` là `SourcePreview`, `NormalizedPreview` và `PreviewErrorResponse`.

## Tệp nguồn

- `filename`, `sheets[]` và `sheet` xác định tệp, các sheet có trong workbook và sheet đang xem. Nếu không truyền `sheet`, API chọn sheet dữ liệu đầu tiên đã ghi nhận, rồi mới đến sheet đầu tiên của workbook.
- `sheets[]` có `name`, `kind`, `visibility`, `header_row`. `DATA` là sheet được chọn khi nạp. `INSTRUCTIONS` yêu cầu metadata chỉ định rõ. `SKIPPED` là sheet không được chọn hoặc có metadata bỏ qua. `UNKNOWN` dùng khi không xác định được từ metadata.
- `columns[]` có `index` bắt đầu từ 1, `name` theo tiêu đề nguồn, và `redacted`. Sheet không có cấu hình tiêu đề có thể trả `name: null`. Có thể dùng ký tự cột Excel theo `index` để hiển thị vị trí.
- `rows[]` có `row_number`, `values[]` theo thứ tự cột nguồn và `redacted_columns[]` là vị trí bị che. Excel giữ số dòng thực tế kể cả khi có dòng trống giữa hai bản ghi. Với CSV, `row_number` là dòng vật lý bắt đầu bản ghi. Giá trị thiếu hoặc bị che là `null`; client dùng `redacted_columns` để phân biệt. Cột ngoài hợp đồng, trường riêng tư, dữ liệu tự do trên sheet không được nhập, công thức và ô lỗi bị che. Render dữ liệu dạng văn bản.
- `pagination` gồm `page`, `page_size`, `offset`, `total_rows`, `total_pages`. Tổng số đếm dòng có nội dung khớp bộ lọc trong sheet. Bộ lọc tìm kiếm chỉ dùng giá trị nhìn thấy.

## Bản ghi chuẩn hóa

- `filename`, `state`, `records_available`, `report_available`, `valid_rows`, `merged_rows`, `rows_to_fix` mô tả bằng chứng có sẵn. Số đếm có thể là `null`. `state` có thể là `AVAILABLE`, `NOT_PROCESSED`, `PROCESSING`, `FAILED`, `NO_DATA` hoặc `EVIDENCE_UNAVAILABLE`.
- `columns[]` có khóa `field` và `label` tiếng Việt từ ImportContract. `rows[]` có `status`, `source`, `values` và `issues[]`. Với Excel, `source.sheet` và `source.row_number` cho phép mở sheet và đối chiếu dòng. Nếu lineage chỉ có số thứ tự bản ghi, API trả `record_number` và để trống `row_number`.
- Bộ lọc `status` nhận `VALID` (được chấp nhận), `NORMALIZED` (có ghi nhận chuẩn hóa), `MERGED` (bị gộp, có dòng liên quan nếu báo cáo ghi nhận) và `NEEDS_CORRECTION` (bị cách ly). Dòng gộp hoặc cách ly có thể có `values: {}`. Báo cáo không cung cấp trạng thái thêm mới hoặc cập nhật bảng nghiệp vụ.
- `issues[]` có mã, mức độ, diễn giải, và tùy bằng chứng có thêm trường, nhãn, quy tắc, giá trị trước/sau và dòng liên quan. `issues` cấp response chứa ghi nhận toàn lần nạp, tối đa 100. Giá trị trước/sau chỉ ghép khi báo cáo chỉ ra cột, Silver xác nhận bản ghi và Bronze xác minh đúng dòng/cột. `verification: NOT_RECORDED` biểu thị chưa có bằng chứng xác minh riêng cho thay đổi. Các trường riêng tư bị bỏ khỏi giá trị và chi tiết.
- `pagination.total_rows` đếm các dòng hiển thị sau khi lọc, không phải tổng số bản ghi đã đồng bộ bảng nghiệp vụ. Không hiển thị bảng rỗng như kết quả thành công khi `state` là `NOT_PROCESSED` hoặc `EVIDENCE_UNAVAILABLE`. Báo cáo cách ly có thể có trước khi snapshot được công bố.
- Service chỉ đọc snapshot gắn với job và loại bỏ các dòng snapshot kế thừa từ job khác. Job cũ hoặc snapshot tái sử dụng thiếu bằng chứng định danh đúng job sẽ trả trạng thái hạn chế. Client có thể dùng `records_available` và `report_available` để bật từng phần UI.

## Lỗi

| HTTP | Mã hoặc ý nghĩa |
| --- | --- |
| 401, 403 | Phiên không hợp lệ hoặc tài khoản không hoạt động |
| 404 | `STAFF_RECORD_NOT_FOUND` cho job không tồn tại hoặc ngoài quyền. `STAFF_ARTIFACT_NOT_FOUND` cho phiên bản tệp không có. `STAFF_SHEET_NOT_FOUND` cho sheet không tồn tại. |
| 409 | `STAFF_FILE_VERSION_MISMATCH` khi checksum, phiên bản hoặc chứng cứ ràng buộc không khớp. |
| 413 | `STAFF_PREVIEW_LIMIT` khi vượt giới hạn xem trước. Preview nguồn hỗ trợ đến 16 MiB nén, 64 MiB giải nén, 64 sheet, 50.000 dòng và 128 cột theo các giới hạn đọc. |
| 415 | `STAFF_PREVIEW_FORMAT` cho định dạng nguồn ngoài XLSX, XLSM, CSV. |
| 422 | Lỗi validate query của FastAPI hoặc `STAFF_PREVIEW_PARSE_ERROR` cho tệp không đọc được. |
| 503 | `STAFF_PREVIEW_BUSY`, `STAFF_PREVIEW_UNAVAILABLE` hoặc `STAFF_FILE_UNAVAILABLE`. Có thể hiện nút thử lại. |

Ví dụ request tương thích với File Explorer:

```text
GET /api/v1/staff/files/academic/268/preview?sheet=H%E1%BB%8Dc%20ph%E1%BA%A7n&page=1&page_size=25
GET /api/v1/staff/files/academic/268/normalized?status=NEEDS_CORRECTION&page=1&page_size=25
```

Khi người dùng đổi sheet, bộ lọc trạng thái hoặc từ khóa, đặt lại trang về 1. Giữ tab nguồn và tab chuẩn hóa có trạng thái tải/lỗi độc lập. Scope của job, xác thực artifact và phân trang đều do Backend thực thi.

## Kết quả kiểm thử

| Kiểm tra | Kết quả |
| --- | --- |
| Kiểm thử tập trung | 8 ca cho preview, gồm workbook một và nhiều sheet, CSV nhiều dòng, tiếng Việt, thứ tự cột, giới hạn quyền hiển thị trường, thiếu phiên bản, checksum sai, gộp trùng và xử lý chưa hoàn thành. |
| Docker QA | 6 ca Staff đạt, gồm 2 ca tích hợp preview trên PostgreSQL/MinIO thật và 4 ca hồi quy Staff Workspace. Hai sheet dữ liệu có thứ tự cột khác nhau, sheet hướng dẫn nằm ngoài nhóm được chọn. Nội dung tải xuống khớp byte với tệp đã nạp. |
| Đối chiếu snapshot QA | Job 268 trả 40 dòng nguồn, 38 bản ghi được chấp nhận và 2 bản ghi cách ly ở dòng Excel 31 và 36. Một thay đổi kiểm tra được là `Đang hoạt động` → `ACTIVE` ở cùng dòng và cột. |
| Phân quyền | Người nạp được phép xem. HR Staff không xem được job Đào tạo. Viewer và Data Admin không sở hữu job cũng bị từ chối. |
| Backend Regression | 1.925 ca đạt. 166 ca opt-in được bỏ qua trong lần chạy mặc định. |
| Swagger và lint | Kiểm tra hai route trong OpenAPI Docker QA và chạy Ruff cho `app` và `tests`. |

Chạy kiểm thử tập trung bằng `pytest -q tests/test_staff_file_previews.py`. Kiểm thử tích hợp dùng `STAFF_WORKSPACE_QA_API` và `GOVERNANCE_QA_PASSWORD` của Docker QA. Đặt thêm `STAFF_PREVIEW_QA_NORMALIZED_JOB` trỏ tới fixture Học phần đã công bố một phần và `STAFF_PREVIEW_QA_UPLOAD_DATASET` nếu dataset nạp khác 12.

## Nhật ký chẩn đoán

Lỗi thực thi của hai API preview được ghi JSON Lines vào `audit/log/staff-file-preview.<pid>.jsonl`. Có thể chọn thư mục khác bằng `STAFF_PREVIEW_AUDIT_DIR`. Mỗi tiến trình có một tệp đang ghi, xoay vòng ở 2 MiB với tối đa 3 bản trước đó. Docker đang bind mount repository có thể đọc log từ thư mục trên máy chủ. Nếu triển khai container có filesystem tạm, dùng volume lưu trữ hoặc trình thu gom Docker log để giữ log qua lần tạo lại container.

Dùng `X-Request-ID` hoặc `error.request_id` từ phản hồi để tìm sự cố. Log có thời gian, tác vụ, domain, mã lần nạp, mã tài khoản, HTTP status, mã lỗi, loại nguyên nhân và vị trí hàm trong mã. Token, tên tệp, tên sheet, tham số tìm kiếm, giá trị ô, câu SQL và đường dẫn MinIO không được ghi. Lỗi xác thực/validate xảy ra trước khi chạy endpoint không vào tệp chẩn đoán này.
