# UniLake AI · Governance retest

**06/12/2026 · Docker QA riêng · 50 ca · 45 PASS · 5 N/A**

Kết quả dùng API thật, PostgreSQL, MinIO, regression tự động và Chrome cho hai luồng giao diện đã sửa. Workbook đầu vào giữ nguyên. Tab **Retest 06-12** trong bản kết quả ghi kết quả mới theo từng ca. Tab **Bug Report** lưu nguyên nhân và trạng thái sửa.

## Phase 1 · Silver Profile và Quarantine

- Bronze Job **#1**, Dataset **#12**, Data Source **#1** lưu đủ 40 dòng. ImportContract được ghim là `academic_course`. Cơ chế đăng ký Silver Profile dùng thông tin nguồn, dataset, tên tệp và cấu trúc cột. Profile công bố còn có revision và bằng chứng phê duyệt riêng. Lần nạp Bronze-only cố ý không xếp hàng Silver.
- Nguyên nhân trực tiếp của GOV-002 là guard `IMPORT_BRONZE_ONLY` trong hàm lấy ngữ cảnh dùng chung. Cả gợi ý cấu hình lẫn đường công bố dùng guard này, nên giao diện dừng trước khi mở tệp Bronze. Thiếu profile công bố và việc bị chặn đọc để chẩn đoán là hai điều kiện độc lập.
- **Kiểm tra Bronze** giờ đọc đúng MinIO object version, kiểm SHA-256 và số dòng, dựng lại ImportContract và Mapping Revision đã ghim, chạy kiểm tra giá trị và tra tham chiếu. Lỗi giá trị cách ly theo locator. Lỗi cấu trúc, hợp đồng và tham chiếu được trả về dạng chặn. PostgreSQL lưu lượt chạy và hồ sơ cách ly cùng giao dịch. Lượt chẩn đoán có publication `SKIPPED`. Luồng Silver thông thường tiếp tục áp dụng guard, profile và policy publication.
- Job #1 có **38 dòng qua kiểm tra, 2 dòng cách ly**, ở sheet **Học phần**, dòng **31 và 36**, với lỗi `IMPORT_VALUE_INVALID` tại tín chỉ. Cleaning Run **c2275fff-0921-4c14-82d8-2c925d072d21**, Bronze version **c3d6481b-b7a0-411f-aa22-92f7770ed334**. Hai bản ghi đọc được lại từ đúng bản MinIO.
- Jobs **#17–#20** ghi lần lượt **6/40, 10/120, 11/120, 4/40** dòng cách ly. Nghiệp vụ hiện tại dùng quyết định cho phép công bố một phần, số dòng sạch và kiểm tra khóa/an toàn công bố. Không có ngưỡng số dòng hoặc tỷ lệ tương ứng trong policy triển khai. GOV-006 đến GOV-009 là **N/A** theo điều kiện của kế hoạch gốc.

## Phase 2 · Dynamic Mapping

- GOV-UI-01 phát sinh khi discovery yêu cầu đủ anchor để nhận diện sheet. `Mã HP QA` chưa có alias hợp lệ và cả hai cột mã trong fixture cạnh tranh cùng một anchor. Phụ đề `Mã khoa` khiến hợp đồng Khoa còn nhận được tín hiệu. Khi lọc theo đích Học phần, sheet bị xếp không tương thích và Staff mất đường vào màn hình ánh xạ.
- Discovery xét các cột nghiệp vụ trong phạm vi bộ dữ liệu đã chọn. Sheet có bằng chứng phù hợp nhưng thiếu hoặc xung đột ánh xạ được giữ ở `manual` với lý do `needs_mapping`. Staff thấy trường cần xử lý và các cột cạnh tranh, sau đó xác nhận rõ cột nguồn. Preflight dùng các bước kiểm tra cấu trúc, kiểu, giá trị và tham chiếu hiện có.
- Fixture alias nguyên gốc được chạy trên Dataset QA **#50**, revision 0. API trả `IMPORT_COLUMN_REQUIRED` trước khi xác nhận và `MAPPED` sau khi chọn **Mã HP QA**. Đề xuất tiêu đề **#3** được Data Admin duyệt thành Mapping Revision **1**. Lần kiểm tra tiếp theo tự áp alias đã duyệt. Jobs #2 và #3 giữ revision 0, Job #11 giữ revision 1 trong PostgreSQL.
- Fixture cạnh tranh qua Chrome hiển thị **Mã học phần** và **Mã HP**. Analyze trả HTTP **422** khi chưa xác nhận và **200** sau khi chọn cột. Cơ chế dùng chung cho Academic, HR và Admissions.

## Phase 3 · Data Correction

- Điểm nghẽn trước đó là Job #1 chưa có hồ sơ dòng lỗi để khởi tạo yêu cầu. Có thêm một lỗ hổng nghiệp vụ ở nhánh công bố từng phần. API kiểm trạng thái của lượt Cleaning và tập ID client xác nhận, nhưng chưa chặn theo kết quả đối chiếu từng dòng.
- Khóa ánh xạ nghiệp vụ của lượt chẩn đoán được ghim để đối chiếu bằng cột nguồn. API xác minh khi `PUBLISHED_WITH_QUARANTINE` kiểm đủ kết quả đối chiếu trước khi đổi trạng thái. Regression yêu cầu HTTP **409** nếu còn dòng chưa giải quyết.
- Yêu cầu **2f866f44-8c31-458c-9cc9-fb530b80d1be** được giao cho Staff Đào tạo #7. File sửa thiếu bị Preflight từ chối ở dòng 36. File sửa đầy đủ được nạp qua chính yêu cầu thành Job **#21**, Cleaning Run **6408ebad-00ae-4a8d-b6ef-0d18cf317cc7**. Đối chiếu trả `resolved=2`, Data Admin #2 ghi `VERIFIED`. Manager đúng phòng đọc được chi tiết và lịch sử.
- Để thử bước xác minh bản chưa đạt trên hạ tầng thật, Staff lưu nguyên bytes bản sửa qua chế độ Bronze-only hiện có rồi nộp Job **#30** vào một yêu cầu riêng. Chẩn đoán còn 1 dòng cách ly. API xác minh trả HTTP **422** `VERIFICATION_RUN_NOT_PUBLISHED`; yêu cầu **6875d0c9-5ce5-4462-95f4-6cbff7d75d35** vẫn `PENDING_VERIFICATION`. Hai tệp sửa dùng tên tệp nguồn trong multipart theo quy tắc hiện tại.
- Hai manifest Silver **97c81f77-bc7e-4801-9e5d-2094b4d8537f** và **94c286de-53ac-4234-9ad8-7d69abe386d9** đọc được từ MinIO, cùng scope và có lineage riêng. Gold **e45d8e41-0f56-4900-88d3-86b446a0c800** của Job #21 công bố và sync thành công. Bản xung đột Job #27 công bố Gold, còn Business Synchronization bị chặn `IMPORT_CONFLICTING_ROWS` sau cả lần thử lại. PostgreSQL giữ đúng 5 khóa GOV-DUP.

## Phase 4 · Silver Profile Approval

- Các ca chờ duyệt bị BLOCKED vì QA thiếu Silver Profile đăng ký. Revision alias nằm trong Import Mapping, khác vòng đời phê duyệt Silver Profile.
- Đăng ký Silver Profile **gov-qa-course-0b02382e** từ cấu hình nguồn Academic đã chạy. Grant QA **ddbfba36-0e18-4e6b-a2a0-8f64e81fe8b2** đưa revision 1 vào hàng đợi của Manager Đào tạo. Duyệt revision 1 trả HTTP **201**. Sau khi Data Admin lưu revision 2, yêu cầu duyệt bản 1 với fingerprint cũ trả **409**. Thu hồi quyết định revision 1 được ghi vào lịch sử. Grant tạm cũng đã thu hồi.

## Phase 5 · RBAC và PostgreSQL

- Data Admin giao sai phòng ban hoặc người phụ trách sai domain nhận **422**. HR Staff đọc yêu cầu Academic và Academic Manager đọc yêu cầu HR **0ec3f739-5378-4db2-93fc-9e1217ef91f3** đều nhận **404**. HR Manager truy cập yêu cầu HR trả **200**.
- Manager gọi sửa profile, giao yêu cầu và nạp tệp đều nhận **403**. Viewer gọi upload nhận **403**. PostgreSQL trước và sau các phép thử ghi bị từ chối có cùng số job và yêu cầu, với **0 job ingestion** do Viewer hoặc Academic Manager tạo. GOV-047 là **N/A** vì phạm vi QA hiện tại chưa cấp Manager quyền tạo dataset.
- Admissions Preflight trả `IMPORT_REFERENCE_SAMPLE_MISSING` cho `program_code` dòng 2. PostgreSQL có **0 chương trình GOV-NOT-FOUND**. Fixture sửa đúng đồng bộ 1 hồ sơ và 1 ứng viên.

## Tệp thay đổi

| Kho | Tệp | Thay đổi |
|---|---|---|
| Backend | `app/modules/pipeline/services/bronze_diagnostics.py`, `app/modules/pipeline/routers/pipeline.py` | Luồng chẩn đoán Bronze và API giới hạn Data Admin |
| Backend | `app/modules/pipeline/services/source_cleaning.py`, `app/modules/pipeline/cleaning/quarantine.py`, `app/modules/pipeline/repositories/cleaning_runs.py` | Phân quyền ngữ cảnh, parser đã ghim và một giao dịch cho Cleaning Run cùng hồ sơ cách ly |
| Backend | `app/modules/ingestion/router.py`, `app/modules/ingestion/services/workbook_plan.py` | Discovery theo bộ dữ liệu và lỗi ánh xạ của từng sheet |
| Backend | `app/modules/pipeline/services/issue_comparison.py`, `app/modules/staff/services/quality_issues.py` | Đối chiếu theo khóa đã ghim và chặn xác minh nếu công bố một phần còn lỗi |
| Backend | `tests/test_workbook_plan.py`, `tests/test_data_quality_issue_assignees.py`, `tests/test_governance_bronze_diagnostics_live.py` | Regression mapping ba domain, xác minh từng phần và tích hợp PostgreSQL/MinIO |
| Frontend | `src/api/admindata/cleaning.ts`, `src/types/staff-upload.ts`, `src/views/data/cleaning-view.tsx`, `src/views/staff/staff-upload-view.tsx` | Chẩn đoán Bronze và xác nhận ánh xạ |
| Frontend | `src/views/data/cleaning-view.test.tsx` | Regression cho thao tác kiểm tra Bronze-only |

Không cần database migration. QA có thêm hai dataset tạm #49 và #50 cho các ca cần scope cấu hình mới và hai Silver Profile QA. Các lượt chẩn đoán chạy lặp được lưu thành các lần chạy riêng để giữ lịch sử.

## Kiểm thử và giới hạn

- **Backend** chạy các suite nguồn Cleaning, profile governance, Quarantine, Workbook, ImportContract, Staff layout và nghiệp vụ giao yêu cầu. Test tích hợp đọc MinIO và PostgreSQL đối chiếu SHA-256 của fixture, locator và publication SKIPPED.
- **Frontend** Vitest chạy 16 test. Chrome QA xác nhận thao tác Kiểm tra Bronze và màn hình xử lý hai cột cạnh tranh. Bộ TypeScript toàn repo vẫn báo lỗi sẵn có `d.retry_wait` có thể undefined ở `src/views/staff/staff-overview-view.tsx:259`.
- Bộ 50 ca dùng retest kết hợp API, dữ liệu lưu trữ và UI, với kênh bằng chứng ghi theo từng ca. Chưa chạy một lượt thao tác Chrome riêng cho cả 50 ca.
