# UniLake AI · Academic Program và an toàn phụ thuộc workbook

## Nguyên nhân gốc

**Academic Program.** Planner dùng cùng nhóm anchor để nhận diện nội dung tệp, tạo source identity và tìm đích. Anchor có `major_code`, trong khi cột vật lý của Program là `major_id`. Nhánh fallback lấy toàn bộ FK và đánh chỉ mục kết quả bằng `major_id`; nhiều hàng cùng Ngành ghi đè nhau trong lần tra. Việc đổi tên hoặc bậc cũng có thể bỏ qua identity cũ vì hai thuộc tính nằm trong source key. [Kiểm toán gốc](UniLake_Academic_Program_Integrity_Audit.md)

**Workbook.** Trạng thái `SYNCED` của một step chỉ nói rằng giao dịch của step đã commit. Với công bố từng phần, một khóa cụ thể có thể bị cách ly dù các dòng khác đã đồng bộ. Workbook trước đây chỉ lưu cạnh theo step, thiếu bằng chứng khóa, locator và PK dùng để kiểm lại khi ghi. [Thiết kế đã audit](UniLake_Multisheet_Dependency_Design.md)

**Độ dài cột.** Quality Review kiểm kiểu dữ liệu và các giới hạn được khai báo trong contract, nhưng kiểm tra độ dài text theo bảng chỉ xảy ra ở Planner. Fixture có tên Khoa dài 205 ký tự tái hiện việc hàng được chấp nhận vào Silver. Luồng Review dùng cùng hàm chuẩn hóa, nhận giới hạn trực tiếp từ cột ORM cho cả Preflight và Cleaning. Fixture giữ nguyên.

## Thay đổi

- `academic_program` giữ nguyên anchor, fingerprint ImportContract và lookup đến Ngành/Khoa. Khóa nghiệp vụ `program_code` chọn đúng một đích, còn source identity mới chỉ chứa mã trong namespace hiện tại. Planner đối chiếu mọi identity lịch sử cùng mã và từ chối nếu chúng trỏ đến PK khác hoặc PK thiếu. Không chỉnh sửa hàng identity cũ. Hợp đồng vẫn `ATOMIC_ONLY`.
- Workbook xác nhận kế hoạch ghim phiên bản bằng chứng, plan digest, SHA-256, thông tin step/sheet, dataset, source system và Mapping Revision. Mỗi tham chiếu trực tiếp có mã chuẩn và locator. Khóa có sẵn ghim PK, còn khóa trong tệp được xác minh bằng receipt Business Sync, PK và mã từ audit giao dịch.
- Chế độ Review workbook trong QA dùng lựa chọn `quality_review: true` cho một sheet có capability đã duyệt và dataset được bật. Giữ nguyên phê duyệt thủ công, Bronze và Quarantine. Xác định dòng bị cách ly bằng locator trong Cleaning Run của predecessor. Chỉ dùng bản cũ khi PK, mã và điều kiện của resolver vẫn đúng. Kiểm tra lại trước ghi trong giao dịch PostgreSQL; plan fingerprint bao gồm quyết định về khóa. Nhánh độc lập tiếp tục theo đồ thị hiện có.
- Phạm vi proof mới bao gồm các danh mục toàn cục có khóa duy nhất được liệt kê trong repository. Khóa namespaced và khóa ghép giữ validation/atomic workflow hiện có. Hợp đồng ngoài ba capability đang triển khai không được mở công bố từng phần. Quyền Staff và Data Admin vẫn theo RBAC hiện hành. Không thay đổi schema.
- Feature flag `WORKBOOK_KEY_PROOF_ENABLED` mặc định tắt. Đợt kiểm thử dùng Docker QA riêng. Giao diện hiện có vẫn gửi kế hoạch thông thường; lựa chọn workbook Quality Review được kiểm qua API QA.

## File thay đổi theo phạm vi

| Phần | Tệp |
|---|---|
| Định danh và đồng bộ | `app/repositories/business_import_repo.py`, `app/repositories/business_identity.py` |
| Bằng chứng workbook | `app/repositories/workbook_key_proof.py`, `app/repositories/ingestion_repo.py`, `app/core/config.py` |
| Lập kế hoạch và tiếp nhận | `app/modules/ingestion/business_imports.py`, `app/modules/ingestion/services/workbook_plan.py`, `workbook_batches.py`, `workbook_dependencies.py`, `reference_preview.py`, `uploads.py` |
| Cleaning | `app/modules/pipeline/services/business_import_profile.py` |
| Integration | `tests/test_program_integrity_postgres.py`, `tests/test_workbook_key_safety_live.py` |

## Ma trận kiểm thử

| Tình huống | Kỳ vọng |
|---|---|
| Nhiều Program chung Ngành | UPDATE/UPSERT theo mã, INSERT mã mới, giữ FK đến PK cũ, retry không chèn trùng |
| Identity cũ xung đột hoặc UPDATE mã thiếu | Chặn trước khi ghi và giữ mọi Program khác |
| Tất cả khóa tiền nhiệm đã đồng bộ; nhiều sheet tham chiếu cùng khóa | Successor chỉ dùng đúng PK có receipt; không ghi trùng khi xác nhận cùng Batch ID |
| Khóa cách ly chưa có bản cũ | Giữ step nguyên lô và chặn nhóm cần khóa; không tạo danh mục |
| Khóa cách ly có bản cũ ACTIVE | Ghi rõ `EXISTING_AFTER_QUARANTINE` và giữ FK |
| Bản cũ đã DRAFT | `WORKBOOK_DEPENDENCY_INELIGIBLE`; bản ghi cũ của successor được giữ |
| Có nhánh độc lập trong batch lỗi | Học phần độc lập vẫn đồng bộ; nhánh lỗi giữ mã lỗi riêng |
| Tham chiếu đổi sau prepare | Transaction-time recheck chặn ghi; retry sau khôi phục chỉ tạo một hàng |
| Slot đồng bộ cùng lúc, active snapshot đổi | CAS trả HTTP 409 và snapshot thắng vẫn hiện hành |
| Staff ngoài domain | Không lập kế hoạch và không xem tiến độ batch của người khác |

## Cách chạy lại

- Bộ test mặc định dùng `ruff check .` và `pytest -q`. Các ca live chạy riêng vì cần PostgreSQL/MinIO QA và quyền kiểm thử của các vai trò hiện có.
- Program dùng `PROGRAM_TEST_DATABASE_URL` trỏ tới PostgreSQL QA và có thể ghi JSON vào `PROGRAM_TEST_EVIDENCE`. Fixture dùng transaction rollback. Test cần ít nhất một Gold scope Academic đã được khởi tạo trong QA.
- Workbook dùng `WORKBOOK_QA_API`, `PROGRAM_TEST_DATABASE_URL`, `GOVERNANCE_QA_PASSWORD`, `QUALITY_COURSE_QA_DB_CONTAINER` và ba dataset QA qua `WORKBOOK_QA_FACULTY_DATASET`, `WORKBOOK_QA_MAJOR_DATASET`, `WORKBOOK_QA_COURSE_DATASET`. Bật flag và capability cho dataset Faculty thử nghiệm mới. Dùng dataset Faculty mới khi chạy lại vì lượt chạy thu hồi grant và giữ lịch sử phê duyệt theo yêu cầu. `WORKBOOK_QA_EVIDENCE` nhận đường dẫn JSON.

## Kết quả thực tế

| Kiểm thử | Kết quả |
|---|---|
| Ruff và kiểm tra diff | PASS |
| Backend pytest mặc định | 1.906 PASS, 154 skip theo cấu hình môi trường; các ca opt-in liên quan chạy riêng bên dưới |
| TypeScript và ESLint | PASS, 0 cảnh báo ESLint |
| Full Vitest và production build | 265/265 PASS; build PASS với URL API HTTPS dành riêng cho kiểm tra |
| Governance live | 45/45 PASS khi giữ nguyên kỳ vọng |
| Course Quality Pilot | 12/12 tình huống từ 8 mục unit và 1 kiểm thử live nhiều bước |
| HR Position Catalog và Academic Faculty | Cả hai PASS trên PostgreSQL và MinIO; snapshot conflict HTTP 409, active head và retry được đối chiếu |
| Academic Program | PASS trên PostgreSQL; UPDATE/UPSERT đúng Program khi cùng Ngành, INSERT mã mới, giữ FK của Curriculum, từ chối identity cũ sai; fixture rollback |
| Workbook | PASS trên PostgreSQL và MinIO; gồm đồng thời xác nhận cùng Batch ID, hai sheet dùng cùng khóa, nhánh cách ly, RBAC, đổi tham chiếu sau prepare và retry |

Batch `661797d4-f39d-4ca2-b2f5-8aa6bb2d23e6` đồng bộ toàn bộ. Batch `697e1e0c-084c-41b5-a4c6-45d6d08ad469` cách ly ba dòng của sheet Khoa, giữ nhánh dùng Khoa cũ còn ACTIVE, chặn hai nhánh và đồng bộ Học phần độc lập. Gold job `feea8b5d-a574-488f-a826-cf0c13dc5168` bị chặn khi FK nghiệp vụ không còn hợp lệ sau prepare, sau đó retry thành công với đúng một hàng ở PostgreSQL. Hai danh mục đơn sheet cung cấp bằng chứng CAS 200/409; workbook kiểm đồng thời ở bước confirm và thay đổi tham chiếu trước ghi. Checkpoint pilot giữ nguyên. [Bằng chứng JSON](UniLake_Program_Workbook_Evidence.json)
