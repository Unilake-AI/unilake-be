# Tách danh mục Khoa khỏi phòng ban phân quyền

## Phạm vi

`app.department` phục vụ RBAC, chủ sở hữu dữ liệu, phạm vi xử lý chất lượng dữ liệu và phân công nhân sự. Giới hạn mã `PDT`, `PNS`, `PTS` vẫn áp dụng. Phân công nhân sự (`hr_assignment`) tiếp tục dùng danh mục phòng ban theo quy tắc nghiệp vụ hiện hành.

`academic_faculty` ghi `app.faculty`. `academic_major` ghi `app.major` với `faculty_id` tra từ mã hoặc tên khoa đang hoạt động. `program` và các bản ghi Đào tạo/Tuyển sinh tham chiếu gián tiếp qua `major_id`, nên khóa của chúng giữ nguyên. Luồng workbook Đào tạo dùng sheet danh mục `faculty` với `faculty_id`, `faculty_code`, `faculty_name` khi cần tạo ngành mới.

## Nâng cấp và phiên bản cũ

Chạy `infra/postgres/migrations/upgrade.psql` để đăng ký và áp dụng `20261204_faculty_catalog.sql`. Migration giữ lại `major.department_id` và khóa ngoại cũ để truy vết, đồng thời thêm `faculty_id`. Ngành có sẵn cần một lần đối chiếu khoa được xác nhận trước khi cập nhật `faculty_id`. Các bản ghi phòng ban hệ thống không được đưa vào danh mục Khoa.

Hai contract dùng entity đích v2 và fingerprint mới. Revision và dữ liệu của job v1 được giữ trong phạm vi fingerprint ban đầu để phục vụ truy vết. Các profile cũ ánh xạ `department_code` cần được rà lại trong phạm vi v2. Nếu cần xử lý job v1, Data Admin tạo lần nạp mới từ bản Bronze với revision v2. Worker báo lỗi yêu cầu nạp lại khi gặp snapshot v1 đang chờ ghi.

API danh mục và màn hình Profiles áp dụng quyền hiện có của bộ dữ liệu tiếp nhận. API tìm khoa tham chiếu chỉ trả khoa đang hoạt động. Màn hình danh mục có thể xem cả trạng thái khác để quản trị dữ liệu.

## Tệp thay đổi

- Database và ERD — `infra/postgres/migrations/20261204_faculty_catalog.sql`, `infra/postgres/migrations/upgrade.psql`, `docs/database.md`.
- ORM và định danh — `app/modules/users/models.py`, `app/modules/users/contracts.py`, `app/repositories/business_identity.py`.
- ImportContract, API và tra danh mục — `app/modules/ingestion/business_imports.py`, `app/modules/ingestion/reference_lookup.py`, `app/modules/ingestion/router.py`, `app/modules/ingestion/services/academic_catalog.py`, `app/modules/ingestion/services/mapping_configuration.py`, `app/modules/ingestion/services/reference_preview.py`, `app/modules/ingestion/services/upload_layout.py`.
- Silver và Gold — `app/modules/pipeline/services/business_import_profile.py`, `app/modules/pipeline/services/gold_engine.py`, `app/repositories/business_import_repo.py`, `app/repositories/gold_business_sync_repo.py`.
- Frontend — `src/api/staff/upload.ts`, `src/views/data/import-mapping-view.tsx`, `src/views/staff/staff-business-import.tsx`.
- Hồi quy — `tests/test_dynamic_import_mapping.py`, `tests/test_business_imports_live.py`.
- Vận hành — `docs/dynamic-data-mapping.md`, tài liệu này.

## Kết quả đối chiếu cục bộ

Lần nạp Khoa #17 phát lại bản Bronze của job #16 và đồng bộ bốn khoa. Lần nạp Ngành #18 đồng bộ 28 ngành từ bốn sheet. PostgreSQL xác nhận CNTT có 8 ngành, KTQT có 8, NNDL có 7 và KHSK có 5. Danh mục phân quyền vẫn chứa đúng PDT, PNS, PTS. Revision 1 ở hai phạm vi Excel v2 khai báo `Đang hoạt động → ACTIVE` cho Khoa và `Đang đào tạo → ACTIVE` cho Ngành.
