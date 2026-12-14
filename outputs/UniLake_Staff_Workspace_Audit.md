# UniLake AI · Kiểm toán Staff Workspace

## Đối chiếu chức năng trước khi triển khai

| Chức năng | API và UI hiện có | Khoảng trống | Phạm vi và nguồn |
|---|---|---|---|
| Tổng quan, tài khoản | Staff context, dashboard tổng quan, hồ sơ tài khoản | Thiếu thống kê bảng nghiệp vụ | Vai trò đang hiệu lực, phân công, dữ liệu PostgreSQL |
| Nạp dữ liệu | Ingestion uploads, import-types, workbook-plan, analyze, mapping revisions; Staff Upload Dialog | Sidebar thiếu liên kết trực tiếp | Dataset trong domain, Dynamic Mapping, Quality Policy, Bronze |
| Công việc xử lý | Ingestion jobs, attempts, business-import, preview, workbook-batches theo ID; Staff Ingestion và tracker | Thiếu danh sách batch thông qua danh sách tệp, chưa gom các liên kết đến bằng chứng | PostgreSQL job/batch và biên nhận pipeline |
| Quản lý tệp | Capture Bronze, parser metadata và bằng chứng đối tượng versioned; lịch sử nạp | Thiếu danh sách theo file/root job, tìm kiếm và tải phiên bản gốc | PostgreSQL và MinIO; quyền tải gốc chặt hơn metadata |
| Dữ liệu nghiệp vụ HR và Academic | Reference lookup và catalogue chuyên dùng khi nạp; Manager explorer/analytics theo quyền riêng | Thiếu bảng đọc nghiệp vụ có phân trang và liên kết thật cho Staff | Bảng nghiệp vụ PostgreSQL, active staff role và phân công |
| Tuyển sinh | Admissions registrations, export và history; tải CSV có expected_revision từ giao diện nạp | Thiếu danh sách thí sinh, năm/phương thức, màn hình đọc hồ sơ | Scope dataset/source namespace hiện có, khóa Program, quy tắc Admissions |
| Chất lượng và sửa lỗi | Staff Issue list/detail/submit, Data Admin quarantine API, Quality Evidence và verify | Thiếu cửa vào Staff Quality và điều hướng từ file/job | Correction Workflow giữ quyền xem và trả file, hồ sơ cách ly theo phân công |
| Hoạt động và thông báo | Staff ingestion/history, thông báo dùng chung, tài khoản | Thiếu trang thông báo và điểm vào sidebar thống nhất | API thông báo theo người dùng, ingestion timeline |

## 23 ImportContract đối chiếu

- HR (5) · hr_employee, hr_assignment, hr_qualification, hr_position_catalog, hr_qualification_catalog.
- Academic (13) · academic_faculty, academic_major, academic_program, academic_cohort_class, academic_course, academic_semester, academic_class_lecturer, academic_curriculum, academic_curriculum_catalog, academic_student, academic_class, academic_enrollment, academic_enrollment_grade.
- Admissions (5) · admissions_registration, admissions_results, admissions_enrollment, admissions_year_catalog, admissions_method_catalog.

Khóa/đích từng contract theo [ma trận capability](UniLake_ImportContract_Capability_Audit.md). Program dùng mã chương trình theo [kiểm toán định danh](UniLake_Academic_Program_Integrity_Audit.md). Các hợp đồng import tiếp tục thực thi riêng qua ingestion hoặc workflow Admissions. API đọc chỉ lấy các cột được chọn rõ ràng. Không dùng số CI/CD để suy ra chức năng đã kiểm thử.

## API đã bổ sung và tái sử dụng

Mọi đường dẫn trong bảng có tiền tố `/api/v1`.

| API | Nguồn, quyền và hành vi |
|---|---|
| GET `/staff/business/{domain}` | Thống kê bảng nghiệp vụ. Admissions có thể chọn dataset để đếm thí sinh, hồ sơ và hồ sơ đủ điều kiện xác nhận theo namespace. |
| GET `/staff/business/{domain}/{entity}` | Projection cột giới hạn, phân trang server, tìm kiếm và sắp xếp. Bộ lọc trạng thái có mặt khi thực thể có trạng thái. |
| GET `/staff/business/{domain}/{entity}/{key}` và `…/relations/{related}` | Kiểm phạm vi bản ghi cha và con. Program tra theo `program_code`. Bản ghi trình độ nhân viên dùng khóa ghép nhân viên và trình độ. |
| GET `/staff/files/{domain}`, `…/{job_id}`, `…/{job_id}/download` | Quản lý tệp theo root job, các attempt có liên quan, sheet đã chọn, Bronze version và SHA-256. PostgreSQL cung cấp metadata, MinIO cung cấp đúng bản Bronze. Quyền tải gốc giới hạn ở người nạp có quyền hiện hành; phạm vi metadata còn cho phép chủ sở hữu dataset theo phòng ban. |
| GET `/staff/batches/{domain}` | Danh sách batch của người nạp, phân trang/tìm kiếm và số bước. Chi tiết dùng `/ingestion/imports/workbook-batches/{batch_id}`. |
| GET `/data-quality-issues/{issue_id}/records/{record_id}/source` | Người được giao có quyền hiện hành đọc các trường phi nhạy cảm trong dòng đã liên kết. Kiểm locator, phiên bản và provenance Bronze trước khi trả giá trị. Data Admin giữ quyền quản trị đã có. |
| GET `/admissions/registrations` | Giữ scope nguồn và lịch sử. Bổ sung bộ lọc đọc, nguyện vọng và ngày nộp; tải CSV theo workflow và expected_revision qua API export hiện có. |
| `/ingestion/jobs`, `/ingestion/jobs/{id}/business-import`, `/data-quality-issues`, `/notifications` | Tái sử dụng quyền, API đọc Job, báo cáo theo từng lớp, gửi bản sửa, xác minh và thông báo. |

Các API mới dành cho Staff dùng vai trò đã xác thực và phân công đang hiệu lực. HR giới hạn danh sách hồ sơ nhân viên, phân công và trình độ theo phòng ban thực tế. Academic dùng các bảng nghiệp vụ thuộc phạm vi Đào tạo. Admissions dùng namespace của nguồn đã chọn cho thí sinh và hồ sơ. File và dòng nguồn áp dụng thêm điều kiện sở hữu hoặc được giao. Không thêm quyền ghi trực tiếp, migration hoặc cơ chế lưu tệp mới.

## Màn hình

- Sidebar dùng chung có điểm vào Nạp dữ liệu, Quản lý tệp, Công việc xử lý, Batch workbook, Dữ liệu nghiệp vụ, Chất lượng dữ liệu, Yêu cầu xử lý dữ liệu lỗi, Lịch sử hoạt động, Thông báo và Tài khoản. Không gian nghiệp vụ chỉ tải các mục thuộc domain đã được Staff Context xác nhận.
- HR có tổng quan, Nhân viên, Phân công, Chức vụ, Trình độ chuyên môn và Danh mục trình độ. Drawer nhân viên có các bản ghi phân công và trình độ từ PostgreSQL.
- Academic có Khoa, Ngành, Program, Học phần, Học kỳ, Sinh viên, Lớp sinh hoạt, Lớp học phần, Giảng dạy, Khung chương trình, Đăng ký học phần và Kết quả học tập. Drawer mở các bảng liên quan và chuyển sang bản ghi được chọn.
- Admissions có tổng quan theo nguồn, Thí sinh cùng hồ sơ/nguyện vọng, Hồ sơ xét tuyển, Kết quả, Xác nhận nhập học, Năm và Phương thức. Thao tác cập nhật dùng tải bản mẫu có revision và nạp qua luồng hiện hành.
- Quản lý tệp hiển thị metadata theo phiên bản đã ghi nhận, số sheet đã xử lý và lần chạy liên quan. Lịch sử hoạt động ghép điểm vào lịch sử truy vấn với công việc ingestion. Chất lượng lọc các lần nạp có tín hiệu chất lượng; Correction giữ UI gửi bản sửa hiện có.
- Màn hình Quản lý tệp liệt kê các lần nạp và attempt đã có lineage. Hệ thống hiện chưa có quan hệ phiên bản giữa hai lần nạp độc lập, kể cả khi tên tệp giống nhau. Một số danh sách tái sử dụng như thông báo và lịch sử Job vẫn dùng bộ lọc/thứ tự hiện hữu.

## Tệp mã thay đổi trong đợt này

**Backend:** `app/modules/staff/router.py`, `app/repositories/staff_business_repo.py`, `app/repositories/staff_file_repo.py`, `app/modules/admissions/router.py`, `app/repositories/admission_api_repo.py`, `app/modules/pipeline/routers/data_quality_issues.py`, `app/repositories/quality_issue_repo.py`, `tests/test_staff_workspace_live.py`.

**Frontend:** `src/config/menu.ts`, `src/views/staff/staff-workspace-view.tsx`, `src/views/staff/staff-workspace-view.test.tsx`, `src/views/staff/staff-upload-view.tsx`, `src/views/staff/staff-quality-issue-detail-view.tsx`, `src/api/staff/quality-issues.ts`, các trang mới trong `src/app/staff/{activity,business,files,quality,notifications,upload,ingestion/batches}`.

## Ma trận xác minh

| Kiểm tra | Bằng chứng |
|---|---|
| Cả ba role tách domain, thay ID/đường dẫn khác domain | API live trả 404 với dữ liệu ngoài quyền, xem lại scope HR/Academic/Admissions trong JSON |
| Phân trang, tìm kiếm, khóa Program và quan hệ | PostgreSQL trả đúng mã Program, mở được khung chương trình và phân công của nhân viên được chọn |
| Dữ liệu tuyển sinh | Tổng quan theo dataset khớp số thí sinh, projection không trả giấy tờ định danh |
| Bronze, job và batch | Metadata nguồn thật, tải đúng từng byte và hash; Staff khác domain và Viewer bị từ chối; DELETE trả 405 |
| Lỗi và sửa dữ liệu | Dòng nguồn thuộc đúng yêu cầu, kiểm tra ID khác bị chặn; Governance kiểm gửi bản sửa và xác minh đúng quyền |
| Frontend | Vitest mới kiểm domain hiện hành, truyền tìm kiếm server và mở đúng Program bằng mã |

## Kết quả cuối

| Kiểm tra | Kết quả |
|---|---|
| Backend Ruff và pytest | Ruff PASS. 1.906 ca PASS, 155 ca opt-in được bỏ qua trong suite mặc định. Staff Workspace chạy riêng trên QA. |
| TypeScript và ESLint | PASS, 0 cảnh báo ESLint |
| Full Vitest và Production Build | 266/266 PASS. Build PASS, dùng URL HTTPS kiểm thử. |
| Governance trên Docker QA | 45/45 PASS qua API, PostgreSQL và MinIO thật |
| Course Quality Pilot | 12/12 tình huống qua tám mục unit và một kiểm thử live nhiều bước |
| Staff Workspace live | PASS, kiểm các danh sách nghiệp vụ của ba domain, quyền truy cập khi đổi ID, quan hệ, batch, tệp gốc và dòng nguồn |

Tệp QA từ job #274 có Bronze version `4ce7fb3a-1e5b-4aa6-b98b-126a46f4065b`. SHA-256 khớp giữa dữ liệu đã tải và metadata PostgreSQL. Dòng nguồn Staff được giao xác minh tại `sheet:Học phần:row:31`. Kiểm tra giao diện dùng Vitest; kiểm tra tích hợp dùng API live. [Bằng chứng JSON](UniLake_Staff_Workspace_Evidence.json)
