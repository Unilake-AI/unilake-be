# Staff Business Capability Audit

## Hiện trạng trước khi sửa

| Chức năng | API và nguồn | Output hiện có | Khoảng trống và hướng triển khai |
|---|---|---|---|
| Tổng quan | Staff UI đọc thống kê ingestion và yêu cầu sửa lỗi | Số tệp theo trạng thái, tỷ lệ tiếp nhận | Dashboard theo phòng ban, số liệu nghiệp vụ và liên kết đến bản ghi |
| Context và điều hướng | `GET /staff/context`, vai trò và phân công hiệu lực | Phạm vi Staff, quyền nạp/xử lý lỗi, menu hồ sơ/tệp | Dùng lại Context để chọn phạm vi được cấp |
| Kiểm tra tệp và ánh xạ | ImportContract Registry, ingestion analyze, mapping revisions, workbook plan | Cột thiếu, đề xuất ánh xạ, lỗi cấu trúc, mẫu nhập | Giữ Dynamic Mapping Engine và kiểm tra phụ thuộc workbook |
| Tiếp nhận | Ingestion upload/jobs, workbook batches, PostgreSQL jobs, MinIO Bronze có version | Tình trạng nạp, tên tệp, dòng nguồn, truy xuất tệp gốc theo quyền | Đưa danh sách gần đây xuống sau chỉ số và công việc |
| Chuẩn hóa và chất lượng | Unified Quality Policy, cleaning run, Silver snapshot và báo cáo xử lý | Dòng hợp lệ, cần sửa, gộp, preview khi workflow cho phép | Dùng bằng chứng của lần nạp, phân biệt với dữ liệu hiện hành |
| Tổng hợp và cập nhật | Gold Publication, Publication Safety, Gold sync job và identity | Trạng thái tổng hợp và cập nhật độc lập, biên nhận đồng bộ | Hiển thị số ghi nhận từ biên nhận nếu có, không suy diễn từ trạng thái tiếp nhận |
| Nghiệp vụ HR/Academic | `GET /staff/business/{domain}/{entity}`, bảng read-only PostgreSQL | Tìm kiếm, lọc trạng thái, sắp xếp, phân trang, chi tiết và liên kết | Nối chiều lọc của dashboard với bảng, bổ sung tên tham chiếu |
| Nghiệp vụ Admissions | Staff business và `GET /admissions/registrations`, app.admission, identity theo namespace | Hồ sơ, kết quả, xác nhận, danh mục và mẫu có revision | Dashboard theo namespace nguồn; giữ nguyên workflow ghi và xuất mẫu cập nhật |
| Sửa lỗi | `GET /data-quality-issues`, upload bản sửa, resolution, verification | Yêu cầu theo quyền, dòng lỗi, nộp và xác minh theo vai trò | Gom các công việc liên quan; cảnh báo thống kê giữ ở dạng chỉ dẫn tra cứu |
| Báo cáo và xuất | Manager Report Engine, Governance reports; Staff tải tệp nguồn và mẫu Admissions | Báo cáo theo quyền của từng vai trò | Không dùng quyền xuất của Manager/Data Admin để cấp quyền xuất cho Staff |
| RBAC | Xác minh JWT với phiên/role DB, department access, admission dataset scope | Các API đã xác thực và giới hạn đọc/ghi theo vai trò | Dashboard tái sử dụng kiểm tra scope và không có thao tác ghi |

Đối chiếu ImportContract chi tiết trong [Capability Audit](UniLake_ImportContract_Capability_Audit.md). Audit trước đây của [Staff Workspace](UniLake_Staff_Workspace_Audit.md) ghi nhận các màn hình và kiểm thử có sẵn. Báo cáo và Gold metrics đo dữ liệu đã công bố theo tập/snapshot. Dashboard mới cần phản ánh bảng nghiệp vụ hiện hành.

## Input – Process – Output

| Input | Process | Output Staff |
|---|---|---|
| Tệp + bộ dữ liệu trong phạm vi | Kiểm tra ImportContract, cấu trúc tệp và ánh xạ | Kết quả kiểm tra, đề xuất tên cột và mẫu |
| Tệp được tiếp nhận | Ghi đối tượng có phiên bản và tạo ingestion job/batch | Tên tệp, người nạp, thời gian, số dòng nguồn và trạng thái tiếp nhận |
| Đợt tiếp nhận | Chuẩn hóa, kiểm tra chất lượng và tham chiếu | Dòng hợp lệ/cần sửa, kết quả lần nạp và yêu cầu sửa nếu có |
| Dữ liệu qua kiểm tra | Công bố theo điều kiện, tổng hợp, đồng bộ có biên nhận | Trạng thái riêng của từng bước và số đã ghi theo bằng chứng |
| Bản sửa | Staff được giao gửi sửa, người đủ quyền xác minh | Trạng thái xác minh hoặc yêu cầu thực hiện lại |
| Bảng nghiệp vụ hiện hành | Đọc theo vai trò, khóa nghiệp vụ và bộ lọc áp dụng | KPI, biểu đồ, hồ sơ và danh mục có thể tra cứu |

## Metric Registry

Nguồn chính là PostgreSQL `app`. Một bản ghi được tính theo khóa duy nhất của bảng nghiệp vụ. API kèm định nghĩa, đơn vị, nguồn, khóa bảng, bộ lọc áp dụng, trạng thái dữ liệu và dấu thời gian mới nhất có bằng chứng trong phạm vi kết quả. Thời điểm cập nhật lấy từ identity đồng bộ và, với hồ sơ xét tuyển, từ sự kiện Admissions trong phạm vi được cấp. Bản ghi có thể tồn tại từ trước khi hệ thống lưu dấu thời gian đồng bộ.

| Role | Chỉ số | Bảng và quy tắc |
|---|---|---|
| HR | Tổng nhân viên, đang công tác, đã nghỉ việc/nghỉ hưu | `employee`, mỗi mã nhân viên một lần. Nhóm đang công tác dùng `ACTIVE`; nhóm đã nghỉ dùng `RESIGNED` và `RETIRED`. |
| HR | Giảng viên | `lecturer.employee_id`, một người một lần. Giảng viên có thể đã nằm trong tổng nhân viên. |
| HR | Chức vụ | `position`, mỗi mã chức vụ một lần. Khi lọc theo đơn vị hoặc trạng thái nhân viên, dùng phân công còn hiệu lực để xác định danh sách. |
| HR | Phân công hiện hành | `assignment`, đếm phân công `ACTIVE` có ngày bắt đầu và kết thúc bao phủ ngày hiện tại tại Việt Nam. |
| Đào tạo | Sinh viên, khoa, ngành, chương trình, học phần, lớp học phần | `student`, `faculty`, `major`, `program`, `course`, `class`, mỗi mã nghiệp vụ tương ứng tính một lần. |
| Đào tạo | Lượt đăng ký học phần | `enrollment`, mỗi cặp sinh viên và lớp học phần một lần. |
| Đào tạo | Thiếu điểm tổng kết | Đăng ký `COMPLETED` hoặc còn hiệu lực trong lớp đã kết thúc (`CLOSED`/`COMPLETED`), chưa có `enrollment_grade.total_score`. Điểm 0 đã được ghi nhận. |
| Tuyển sinh | Thí sinh duy nhất | `applicant` theo định danh nguồn. Khi lọc hồ sơ, lấy các thí sinh có ít nhất một hồ sơ thuộc nhóm lọc. |
| Tuyển sinh | Tổng hồ sơ | `admission`, mỗi tổ hợp thí sinh, chương trình, năm và phương thức một lần trong nguồn được phép. |
| Tuyển sinh | Đã có kết quả / chưa có kết quả cuối | Trúng tuyển hoặc không trúng tuyển (`ACCEPTED`, `REJECTED`); đã đăng ký hoặc danh sách chờ (`APPLIED`, `WAITLISTED`). |
| Tuyển sinh | Trúng tuyển / không trúng tuyển | Đếm riêng `ACCEPTED` và `REJECTED`. |
| Tuyển sinh | Đã xác nhận / đang chờ | Đếm hồ sơ `ACCEPTED` có trạng thái nhập học `CONFIRMED` hoặc `PENDING`. |

- HR lọc theo đơn vị, chức vụ và trạng thái công tác. Biểu đồ theo chức vụ/đơn vị đếm nhân viên duy nhất trong từng nhóm phân công hiện hành. Một người có thể xuất hiện trong nhiều nhóm. Biểu đồ bằng cấp đếm hồ sơ bằng cấp theo loại trình độ.
- Đào tạo lọc theo năm học/học kỳ ở nhóm lớp và đăng ký. Khoa/ngành lọc hồ sơ có quan hệ với chương trình hoặc sinh viên. Khóa dựa trên năm tuyển sinh của sinh viên. Chỉ cảnh báo phân công với lớp đã triển khai mà chưa có phân công giao với giai đoạn học kỳ đến thời điểm kiểm tra.
- Tuyển sinh lọc theo nguồn đã được xác minh, năm tuyển sinh, ngành, phương thức và trạng thái hồ sơ. Hồ sơ mới trên Dashboard phải có định danh nguồn và bằng chứng thuộc phòng ban. Hồ sơ trước thời kỳ lưu lineage có thể vẫn được xem qua luồng Tuyển sinh hiện hữu nhưng chưa xuất hiện trong tổng Dashboard.
- Trạng thái 0 dùng cho tập nghiệp vụ có dữ liệu với nhóm rỗng. `NO_DATA` biểu thị bảng chưa có dữ liệu trong phạm vi, `NO_SOURCE` biểu thị Tuyển sinh chưa có nguồn, và `NOT_APPLICABLE` hiển thị khi chưa có đăng ký đến hạn kiểm điểm. Hàng đợi và lỗi cập nhật tệp lấy từ biên nhận riêng.

## API

| Thay đổi | API |
|---|---|
| Bổ sung | `GET /api/v1/staff/dashboard` trả KPI, biểu đồ, bộ lọc theo nguồn, danh sách cần rà soát và tham số điều hướng. Backend kiểm tra lại vai trò và phân công với domain được yêu cầu. Tài khoản chỉ có một domain có thể bỏ qua tham số domain. |
| Mở rộng | `GET /api/v1/staff/business/{domain}/{entity}` dùng cùng điều kiện drill-down, trả thêm bộ lọc hỗ trợ và thời điểm đồng bộ. Bổ sung bảng giảng viên và hồ sơ xét tuyển theo nguồn, vẫn dùng API detail và relation hiện có. |
| Mở rộng | `GET /api/v1/staff/files/{domain}` và chi tiết tệp bổ sung số bản ghi ghi nhận trong biên nhận đồng bộ. |
| Dùng lại | Staff Context, danh sách bộ dữ liệu, ingest analyze/upload/jobs/batches, business-import và preview, yêu cầu sửa lỗi và tải tệp gốc. |
| Dùng lại | `/admissions/registrations` và export mẫu cập nhật giữ mã nghiệp vụ và revision. CSV dùng cùng tìm kiếm, trạng thái và thứ tự của danh sách. Giá trị có thể mở dưới dạng công thức bị từ chối trước khi phát hành. |

## Tệp thay đổi

- Backend: `app/modules/staff/router.py`, `app/modules/staff/schemas.py`, `app/repositories/staff_dashboard_repo.py`, `app/repositories/staff_business_repo.py`, `app/repositories/staff_file_repo.py`, `app/modules/admissions/router.py`, `tests/test_staff_workspace_live.py`.
- Frontend: `src/api/staff/dashboard.ts`, `src/api/staff/upload.ts`, `src/app/staff/business/page.tsx`, `src/views/staff/staff-overview-view.tsx`, `src/views/staff/staff-overview-view.test.tsx`, `src/views/staff/staff-workspace-view.tsx`, `src/views/staff/staff-file-details.tsx`, `src/views/staff/staff-business-import.tsx`, `src/views/staff/staff-upload-view.tsx`, `src/views/staff/staff-upload-view.test.tsx`.

## Phạm vi còn thiếu

- Tải dữ liệu PostgreSQL hàng loạt, file chuẩn hóa, dữ liệu cần sửa hàng loạt và báo cáo theo lần nạp vẫn cần quyền xuất tương ứng của Staff. Hiện có thể tải tệp nguồn đúng phiên bản bằng tài khoản nạp, tải mẫu và mở chi tiết được phân quyền.
- Không có biên nhận đồng nhất cho số thêm mới, cập nhật, không đổi và chưa đồng bộ theo dòng của mọi hợp đồng. Chi tiết tệp dùng số dòng và số bản ghi đã ghi theo biên nhận khi có. Snapshot tổng hợp có thể chứa nhiều nguồn/dòng nên không lấy hiệu hai số khác tập.
- Quy tắc đã triển khai về điểm dùng điểm tổng kết và trạng thái lớp/đăng ký. Chưa có quy định ở cấp học phần về việc bắt buộc từng cột điểm. Các cảnh báo về trường tùy chọn, bằng cấp thiếu và dữ liệu tham chiếu đã bị chặn ở bước nạp dùng kết quả kiểm tra hoặc yêu cầu sửa lỗi có sẵn.
- Dashboard hiển thị bản sửa cần thực hiện lại khi yêu cầu được đưa về trạng thái được giao và có biên nhận xác minh. Nội dung phản hồi nằm trong chi tiết của yêu cầu.

## Ảnh Docker QA

- [Dashboard Nhân sự](staff-business-redesign/hr.png) và [bản 390 px](staff-business-redesign/hr-mobile.png)
- [Dashboard Đào tạo](staff-business-redesign/academic.png)
- [Dashboard Tuyển sinh](staff-business-redesign/admissions.png)

Ảnh dùng dữ liệu hiện có trong PostgreSQL Docker QA. Tại thời điểm chụp, nguồn QA chưa có hồ sơ sinh viên và đăng ký học phần thuộc phạm vi hiển thị. Hai số liệu này thể hiện trạng thái chưa có dữ liệu.

## Xác minh chức năng

| Kiểm tra | Bằng chứng |
|---|---|
| Điều hướng trên trình duyệt | Đăng nhập bằng ba tài khoản QA riêng, tải Dashboard, bấm KPI và mở danh sách có nút xem chi tiết. Chrome không cuộn ngang toàn trang ở màn hình Nhân sự 390 px. |
| Phân vùng API | Với mỗi vai trò, kiểm tra hai domain ngoài quyền trả 404. Các bài kiểm thử so sánh KPI/nhóm biểu đồ với tổng phân trang, cả trước và sau khi lọc. |
| Tệp nguồn | Kiểm tra tiếp nhận Bronze độc lập với tổng hợp/đồng bộ, mở chi tiết, và tải đúng byte cùng checksum MinIO. |
| Governance | Chạy nhóm kiểm thử chính sách chất lượng, Gold sync, kiểm soát công bố và ranh giới module. |

| Bộ kiểm thử | Kết quả |
|---|---|
| Backend Regression | 1.917 đạt, 164 ca opt-in được bỏ qua ở lần chạy mặc định. |
| Governance Regression | 174 ca đạt trong nhóm kiểm thử Governance, chất lượng, đồng bộ và ranh giới module. Chẩn đoán Bronze trên Docker QA đạt 1/1 với tệp đúng chế độ chỉ tiếp nhận. |
| Staff Docker QA | 4/4 đạt, gồm kiểm tra phân vùng, điều hướng theo bộ lọc, tải tệp nguồn và mẫu CSV theo quyền. |
| Ruff | Đạt cho `app` và `tests`. |
| TypeScript | Đạt. |
| Vitest | 272/277 đạt. Năm ca liên quan menu và tài khoản cũng thất bại khi chạy trên Frontend gốc trước thay đổi. |
| ESLint | Các tệp đã sửa đạt. Toàn repo còn sáu cảnh báo có sẵn trong `src/components/layout/user-menu.tsx`. |
| Production Build | Đạt với cấu hình URL HTTPS kiểm thử. |
