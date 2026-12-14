# UniLake AI · Quality Policy Generalization

Bản review 06/12/2026. Phạm vi lượt này là ổn định pilot, kiểm toán registry và thiết kế trước khi mở rộng. Chưa thêm contract vào luồng Safe Partial Publication, chưa thay chính sách đang dùng và chưa tạo migration.

## Stabilization

- `staff-overview-view.tsx` dùng 0 khi API cũ không có `retry_wait`. Polling vẫn chạy khi có job QUEUED, RUNNING hoặc RETRY_WAIT.
- Sửa thứ tự React Hook ở Staff Upload. Query khả năng bật Quality Review luôn được khai báo và vẫn bị khóa khi Staff không có quyền, workflow khác Học phần hoặc chưa xác nhận mapping. Sửa lint trong test adapter và các import/type tại những tệp pilot liên quan.
- Checkpoint ZIP lưu patch Backend và Frontend từ working tree **trước sửa Stabilization**, kèm commit gốc, SHA-256 và hướng dẫn phục hồi. Đã đối chiếu cả hai patch với working tree trước khi sửa. Checkpoint không chứa cấu hình môi trường, dữ liệu database hay thông tin đăng nhập.

| Kiểm tra | Kết quả |
|---|---|
| Frontend TypeScript | PASS |
| Frontend ESLint toàn kho | 0 lỗi, 17 cảnh báo có sẵn; lệnh dùng `--max-warnings=0` vẫn báo FAIL |
| Frontend Vitest pilot | 17 PASS |
| Frontend Vitest toàn kho | 262 PASS, 3 FAIL. Ba ca lỗi tái hiện trên HEAD sạch, ở menu Staff/Manager/Viewer, trả focus sau Escape và thông báo loading Dashboard |
| Next.js production build | PASS với URL HTTPS dành cho kiểm tra build. Build dùng cấu hình máy hiện tại bị chặn do URL API là HTTP. Không đổi tệp môi trường, không triển khai bản build ra môi trường khác |
| Backend suite | 1.906 PASS, 150 skip theo cấu hình opt-in mặc định |
| PostgreSQL/MinIO live | Smoke test Bronze Job #1 PASS. SQL chỉ đọc đối chiếu khóa và ràng buộc QA |
| Governance và pilot | Giữ nguyên 45 ca Governance đã PASS và 12 ca pilot đã xác minh ở vòng trước. Lượt này chạy bộ Backend tổng quát, test Frontend và smoke QA; không tuyên bố chạy lại toàn bộ 45 ca live |

## Kiến trúc chung đề xuất

### 1. Tách khả năng contract khỏi bật tính năng

- Tạo registry capability theo **contract và phiên bản**, trỏ tới adapter của nhóm nghiệp vụ. Mỗi capability mô tả khóa nguồn, khóa nghiệp vụ sau phân giải, các unique phụ, đơn vị có thể cách ly, references cung cấp/tiêu thụ, chế độ ghi hỗ trợ và chiến lược snapshot. `anchors`, required và validation tiếp tục lấy từ ImportContract. Capability chưa khai báo mặc định dùng luồng nguyên lô.
- Feature flag triển khai cho phép bật theo contract/fingerprint và phạm vi nguồn hoặc phòng ban QA đã được cấp quyền. Phạm vi kỹ thuật đề xuất là contract + nguồn/dataset binding **đã phân giải từ quyền hiện tại**, không dùng một dataset ID viết cứng trong code. Khởi đầu có thể dùng cấu hình phiên bản hóa do đội vận hành quản lý và ghim bản đã chọn vào metadata hiện có; Data Admin chỉ xử lý ngoại lệ qua quy trình quản trị hiện tại.
- Ghim Quality Policy Version, Capability Version, ImportContract fingerprint, Mapping Revision, Bronze version, Batch ID, khóa định danh đầu vào và hash plan. Tắt flag chặn tiếp nhận/công bố mới theo chính sách, giữ nguyên bằng chứng của job cũ. Lượt đang chạy cần kiểm lại kill switch tại ranh giới công bố.

### 2. Luồng đánh giá và công bố

| Bước | Tái sử dụng | Phần cần bổ sung |
|---|---|---|
| Preflight và Cleaning | Dynamic Mapping, normalize_row, Reference Resolver, Bronze Diagnostics, Unified Quality Evidence | Bộ đánh giá trả các nhóm hợp lệ, nhóm cách ly và lỗi chặn. Mọi lỗi khóa, va chạm với dòng cách ly hoặc tham chiếu mơ hồ phải được giải trước khi chọn tập hợp lệ |
| Chứng minh định danh | Planner, Business Identity và khóa thật trong PostgreSQL | Chuẩn hóa business key bằng một resolver dùng chung. Phân biệt neo nhận diện import, khóa nguồn namespaced và khóa đích. So sánh khóa phụ và group dùng chung như Applicant, Employee/Lecturer và Curriculum Header/Detail |
| Lập snapshot dự kiến | Silver Publication, đọc parent manifest, kiểm snapshot, lineage và approvals | Merge incremental theo khóa đã xác minh, giữ dòng cũ của nhóm cách ly và khóa vắng mặt. Ghim bằng chứng dependency, phạm vi khóa mới và hash parent. Dừng nếu schema/namespace/parent không tương thích hoặc không thể giữ bản cũ |
| Ghi nghiệp vụ | Gold delta, `plan_import_records`, luật hiện tại, giao dịch và khóa PostgreSQL | Adapter cung cấp guard riêng ở cả lúc lập kế hoạch và lúc apply. Kiểm lại quyền, trạng thái/revision, khóa ngoại và điều kiện phía đích trong giao dịch trước khi ghi. Chênh lệch plan phải chặn hoặc yêu cầu kiểm tra lại |
| Retry và rollback | Idempotency, active head, lease, phê duyệt và evidence đã ghim | Chỉ retry delta còn hiện hành; không tái kích hoạt delta lịch sử. Chưa cho batch sau thay thế một delta còn chờ sync nếu chưa có cơ chế bao phủ đầy đủ phần trước |

Tách adapter theo **nhóm** thay vì sao chép pipeline. Danh mục khóa đơn dùng một adapter; bảng liên kết dùng adapter khóa ghép có phân giải danh mục; nghiệp vụ có trạng thái dùng guard chuyên biệt và mặc định nguyên lô. Chuyển `course_quality.py` thành adapter đầu tiên sau khi design review. Mã Course Retirement vẫn là guard riêng cho Course. Công bố Silver, công bố Gold và Business Synchronization giữ ba trạng thái độc lập.

## Workbook nhiều sheet

### Hành vi hiện tại

Workbook Dependency Resolver đọc các hàng đã chuẩn hóa để nhận diện provider hiện có hoặc dự kiến, gồm cả các khóa ghép của Admissions và Enrollment. Hàng đợi chờ step tiền nhiệm **SYNCED** rồi mới xử lý step phụ thuộc. Cơ chế này an toàn với step nguyên lô. Với partial, SYNCED chỉ chứng minh **tập delta của step** đã ghi và không chứng minh mọi khóa provider dự kiến ban đầu đều tồn tại.

### Hành vi cần có trước khi bật

1. Dùng resolver hiện tại để xây cạnh dependency theo locator và khóa chuẩn đã phân giải, rồi loại provider của nhóm bị cách ly khỏi tập provider dự kiến. Ghim bảng quyết định theo từng khóa và hash kế hoạch workbook. Giữ cạnh step hiện có như rào chặn ban đầu.
2. Sau khi đồng bộ step tiền nhiệm, xác minh từng khóa được tiêu thụ có trong PostgreSQL với đúng namespace, bộ dữ liệu, trạng thái và revision cần thiết. Bản ghi cũ chỉ thay thế được provider bị cách ly khi thể hiện cùng danh tính và đáp ứng điều kiện cụ thể. Nếu Enrollment cần bản Results mới thì sự tồn tại của Admission cũ không đủ.
3. Với step hậu nhiệm còn thiếu provider, giữ nguyên lô ở các contract ATOMIC_ONLY. Với contract đã được phê duyệt partial cho workbook, đánh dấu nhóm phụ thuộc chưa đủ bằng chứng, lan truyền ảnh hưởng xuống các step sau và tính lại tập hợp lệ. Vòng phụ thuộc, provider mơ hồ hoặc proof chưa hoàn chỉnh đều chặn nhóm liên quan.
4. Kiểm lại proof ở lúc ghi PostgreSQL kể cả khi đã xác minh lúc lập kế hoạch. Giữ nguyên tệp workbook, sheet selector, vị trí dòng, Mapping Revision, Batch ID và receipt của step cung cấp. Một step bị chặn có thể được kiểm lại sau khi Staff sửa qua luồng hiện có.

### Ca bắt buộc trước khi mở

- Course được cách ly và chưa tồn tại ở DB. Class và Enrollment phụ thuộc phải chờ hoặc bị chặn, dù phần khác của step Course đã SYNCED.
- Bản cập nhật Course lỗi nhưng có bản cũ hợp lệ. Chỉ Class đáp ứng mọi điều kiện có thể dùng bản cũ; kết quả đối chiếu ghi rõ khóa và phiên bản đã dùng.
- Hai sheet cung cấp cùng khóa với nội dung xung đột; nhiều nhánh phụ thuộc; khóa ghép sai namespace; cycle; retry sau sửa; provider đổi giữa lúc kiểm tra và lúc ghi.
- Giữ bản cũ khi cập nhật lỗi và giữ hàng vắng mặt với UPSERT. So sánh trực tiếp snapshot, business delta, lineage và quyền xem bằng PostgreSQL, MinIO và API.

## Thứ tự rollout cần duyệt

1. Giữ Học phần làm đối chứng. Chạy shadow evidence và so sánh quyết định trên các contract còn lại, không bật ghi từng phần.
2. Ưu tiên **HR Position Catalog**, sau đó **Academic Faculty**. Mỗi contract cần test I/U/U+, xung đột khóa sạch/cách ly, giữ dữ liệu cũ, retry, hai lượt đồng thời, dependent có sẵn, bằng chứng Bronze/Silver và RBAC. Chỉ bật một nhóm sau khi suite live qua và có cách tắt flag.
3. Xem xét Semester, Major và bảng liên kết Class Lecturer khi adapter phụ thuộc đã có. Xử lý phát hiện định danh Program và xác lập nghiệp vụ Qualification/Assignment trước khi đổi nhóm. Admissions workflow, Admission Year và Curriculum ghép tiếp tục nguyên lô.
4. Mở workbook partial sau khi test gate theo khóa qua PostgreSQL/MinIO và sau khi từng contract được duyệt riêng. Trước mỗi đợt cần chạy lại 45 ca Governance gốc và 12 ca Quality Policy pilot trên QA sạch, cộng ca mới của contract. Phiên bản đã chốt phải đọc lại được và không ghi trùng khi retry.

## Tài liệu đối chiếu

- [Ma trận ImportContract](UniLake_ImportContract_Capability_Audit.md)
- [SQL chỉ đọc PostgreSQL QA](UniLake_ImportContract_QA_Constraints.tsv)
- [Checkpoint pilot](UniLake_Quality_Pilot_Checkpoint.zip)
- [Bằng chứng vòng pilot và 45 ca Governance](UniLake_Quality_Policy_Evidence.json)
