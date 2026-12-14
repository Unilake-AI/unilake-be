# UniLake AI · Báo cáo Quality Policy Controlled Rollout

Ngày 06/12/2026. Safe Partial Publication đã qua kiểm thử cho Học phần, Danh mục chức vụ và Danh mục Khoa trong phạm vi một sheet hoặc CSV và quy trình phê duyệt hiện hành. Hai danh mục mới được bật qua `QUALITY_REVIEW_DATASETS` trong Docker QA. [Ma trận 23 ImportContract](UniLake_ImportContract_Capability_Audit.md) · [Bằng chứng kiểm thử](UniLake_Quality_Rollout_Evidence.json)

## Danh mục chức vụ

Bản chạy cuối dùng dataset QA #63. Bronze job #121 công bố 3 dòng và cách ly dòng thứ tư; SHA-256 của dữ liệu nguồn khớp với tệp Excel. UPSERT job #122 chỉ đồng bộ 1 dòng. Dòng có bản cập nhật lỗi và dòng vắng mặt vẫn giữ dữ liệu từ snapshot trước; phân công #11 vẫn trỏ tới chức vụ cũ. Hai yêu cầu cùng chạy trả HTTP 200 và 409. API Silver và `app.gold_scope` thống nhất active snapshot sau xung đột, chỉ có một snapshot mới trong danh sách đã công bố. Retry dùng snapshot thắng làm cha và PostgreSQL ghi 0 hàng mới. INSERT #126 tạo đúng 1 bản ghi và UPDATE #127 sửa đúng 1 bản ghi. Hai mode cũng được kiểm tra ở các tình huống trùng mã và thiếu đích.

Nguyên nhân của HTTP 422 trước đó là lớp ánh xạ lỗi gom `ACTIVE_SNAPSHOT_CHANGED` vào cùng nhóm HTTP với lỗi dữ liệu. Bản sửa chỉ chuyển xung đột active snapshot thành HTTP 409. Lỗi dữ liệu tiếp tục qua validation và các đường báo lỗi/cách ly đã có. Các assertion baseline được giữ nguyên về hành vi. [Kết quả catalog và phản hồi API](hr_position_catalog.json)

## Danh mục Khoa

Bản chạy cuối dùng dataset QA #64. Khoa có khóa `faculty_code` duy nhất và PK `faculty_id`. Ràng buộc thật xác nhận Major trỏ trực tiếp tới Khoa, Program trỏ tới Major, còn Curriculum, Cohort Class, Student và Admission trỏ tới Program. Kiểm tra DRAFT và RETIRED đặt ở capability vì resolver của Major và kiểm tra Khoa của Program yêu cầu Khoa ACTIVE.

Bronze #129 công bố 3 dòng và cách ly 1 dòng. UPSERT #131 giữ bản Khoa cũ ở dòng cách ly và hàng vắng mặt. INSERT #135 và UPDATE #136 qua PostgreSQL. Hai yêu cầu đồng thời trả 200 và 409, giữ đúng active snapshot và không tạo trùng khi retry. Với Ngành đã có FK tới Khoa, thay đổi trạng thái bị chặn trước Silver. Khi Ngành được tạo sau Silver, Gold job `ea242784-d6fc-4a43-8c54-6fca534b51e8` vẫn công bố và Business Synchronization báo `QUALITY_FACULTY_DEPENDENTS`; PostgreSQL giữ Khoa ACTIVE. [Kết quả catalog và phản hồi API](academic_faculty.json) · [Ràng buộc PostgreSQL](UniLake_Quality_Rollout_Constraints.txt)

## Phạm vi triển khai

- Backend dùng capability registry theo contract và dataset, tái dùng validator ImportContract, Silver Publication và Gold delta. Khóa nguồn của mọi dòng, kể cả dòng cách ly, phải xác định được và không va chạm. Silver gộp theo khóa, giữ dòng cũ và lineage; Business Synchronization khóa bản ghi liên quan và kiểm lại trong giao dịch.
- Frontend lấy eligibility và trường có thể cách ly từ Backend cho workflow đã chọn. Bản cấu hình vẫn phải được phê duyệt theo quyền hiện tại. Baseline đã sửa menu Staff, khôi phục focus khi đóng menu và hoàn thiện thông báo tải Dashboard cùng các import không dùng.
- Công bố từng phần mặc định tắt với danh mục chưa cấu hình. Với hai danh mục mới, sử dụng `QUALITY_REVIEW_DATASETS` theo ID của môi trường đích sau khi được phê duyệt triển khai. Rollout ghi nghiệp vụ trong báo cáo này chỉ chạy ở QA. Không có migration hoặc thay đổi RBAC. Tám hợp đồng ATOMIC_ONLY và 12 hợp đồng có điều kiện còn lại giữ chính sách hiện hành.
- Nếu Gold đã công bố nhưng đồng bộ bị chặn, scope chờ xử lý kết quả đồng bộ trước khi công bố delta tiếp. Checkpoint ZIP giữ nguyên và checksum của cả hai patch khớp manifest. [Checkpoint](UniLake_Quality_Pilot_Checkpoint.zip)

## Kết quả kiểm thử cuối

| Kiểm tra | Kết quả |
|---|---|
| Backend Ruff | PASS toàn repo |
| Backend pytest | 1.906 PASS, 152 skip theo cấu hình suite mặc định, coverage 77% làm tròn |
| TypeScript | PASS |
| Frontend ESLint | PASS, 0 cảnh báo |
| Frontend Vitest | 265/265 PASS, 52 tệp |
| Production build | PASS, 59/59 static pages, dùng URL HTTPS dành cho build; giữ nguyên cấu hình môi trường |
| Governance live | 45/45 PASS theo các kỳ vọng gốc qua API, PostgreSQL và MinIO |
| Quality Policy pilot Học phần | 12/12 tình huống được đối chiếu qua 8 mục kiểm thử unit và 1 kiểm thử live bao quát nhiều bước |
| Danh mục chức vụ live | PASS, PostgreSQL và MinIO |
| Danh mục Khoa live | PASS, PostgreSQL và MinIO |

Governance và hai danh mục được kiểm bằng API live với các tài khoản QA. Báo cáo này không ghi nhận thêm lượt kiểm thử trình duyệt cho hai danh mục. Dữ liệu tổng hợp có Job ID, Cleaning Run ID, Profile Revision, Request ID, snapshot và kết quả đồng bộ. [Bằng chứng](UniLake_Quality_Rollout_Evidence.json)

## Phần đánh giá trước đợt rollout kế tiếp

Workbook nhiều sheet có thiết kế proof từng khóa, ma trận test, chiến lược giữ lineage và điều kiện mở; hành vi mới chưa bật. `academic_program` tiếp tục ATOMIC_ONLY. Planner hiện tái hiện được chọn Program sai khi fallback theo `major_id`; audit đã rollback fixture. [Thiết kế workbook](UniLake_Multisheet_Dependency_Design.md) · [Kiểm toán Program](UniLake_Academic_Program_Integrity_Audit.md)

## Danh sách mã nguồn thay đổi

Các danh sách bên dưới đối chiếu toàn bộ thay đổi chưa commit với HEAD của mỗi kho. Danh sách bao gồm các thay đổi pilot và Governance có sẵn khi tiếp tục công việc. Phần triển khai lần này trực tiếp bổ sung capability dùng chung cho Khoa, kiểm binding contract, mở rộng integration test và xử lý lint Backend.

### Backend

- [`app/core/config.py`](../app/core/config.py)
- [`app/modules/ingestion/business_imports.py`](../app/modules/ingestion/business_imports.py)
- [`app/modules/ingestion/contracts/business_imports.py`](../app/modules/ingestion/contracts/business_imports.py)
- [`app/modules/ingestion/models.py`](../app/modules/ingestion/models.py)
- [`app/modules/ingestion/router.py`](../app/modules/ingestion/router.py)
- [`app/modules/ingestion/schemas.py`](../app/modules/ingestion/schemas.py)
- [`app/modules/ingestion/services/business_imports.py`](../app/modules/ingestion/services/business_imports.py)
- [`app/modules/ingestion/services/reference_preview.py`](../app/modules/ingestion/services/reference_preview.py)
- [`app/modules/ingestion/services/uploads.py`](../app/modules/ingestion/services/uploads.py)
- [`app/modules/ingestion/services/workbook_plan.py`](../app/modules/ingestion/services/workbook_plan.py)
- [`app/modules/pipeline/cleaning/quarantine.py`](../app/modules/pipeline/cleaning/quarantine.py)
- [`app/modules/pipeline/repositories/auto_pipeline.py`](../app/modules/pipeline/repositories/auto_pipeline.py)
- [`app/modules/pipeline/repositories/cleaning_runs.py`](../app/modules/pipeline/repositories/cleaning_runs.py)
- [`app/modules/pipeline/routers/pipeline.py`](../app/modules/pipeline/routers/pipeline.py)
- [`app/modules/pipeline/routers/snapshots.py`](../app/modules/pipeline/routers/snapshots.py)
- [`app/modules/pipeline/services/bronze_diagnostics.py`](../app/modules/pipeline/services/bronze_diagnostics.py)
- [`app/modules/pipeline/services/business_import_profile.py`](../app/modules/pipeline/services/business_import_profile.py)
- [`app/modules/pipeline/services/cleaning_report.py`](../app/modules/pipeline/services/cleaning_report.py)
- [`app/modules/pipeline/services/cleaning_setup.py`](../app/modules/pipeline/services/cleaning_setup.py)
- [`app/modules/pipeline/services/gold_business_sync.py`](../app/modules/pipeline/services/gold_business_sync.py)
- [`app/modules/pipeline/services/issue_comparison.py`](../app/modules/pipeline/services/issue_comparison.py)
- [`app/modules/pipeline/services/publication_safety.py`](../app/modules/pipeline/services/publication_safety.py)
- [`app/modules/pipeline/services/source_cleaning.py`](../app/modules/pipeline/services/source_cleaning.py)
- [`app/modules/pipeline/services/source_schema_builder.py`](../app/modules/pipeline/services/source_schema_builder.py)
- [`app/modules/pipeline/silver/publication.py`](../app/modules/pipeline/silver/publication.py)
- [`app/modules/staff/services/quality_issues.py`](../app/modules/staff/services/quality_issues.py)
- [`app/shared/publication_capabilities.py`](../app/shared/publication_capabilities.py)
- [`app/shared/quality_policy.py`](../app/shared/quality_policy.py)
- [`tests/test_data_quality_issue_assignees.py`](../tests/test_data_quality_issue_assignees.py)
- [`tests/test_governance_bronze_diagnostics_live.py`](../tests/test_governance_bronze_diagnostics_live.py)
- [`tests/test_manager_v1.py`](../tests/test_manager_v1.py)
- [`tests/test_quality_policy.py`](../tests/test_quality_policy.py)
- [`tests/test_quality_policy_catalog_live.py`](../tests/test_quality_policy_catalog_live.py)
- [`tests/test_quality_policy_course_live.py`](../tests/test_quality_policy_course_live.py)
- [`tests/test_workbook_plan.py`](../tests/test_workbook_plan.py)

### Frontend

- [`src/api/admindata/cleaning.ts`](../../Unilake-FE/src/api/admindata/cleaning.ts)
- [`src/api/staff/upload.ts`](../../Unilake-FE/src/api/staff/upload.ts)
- [`src/components/page/quality-evidence.test.tsx`](../../Unilake-FE/src/components/page/quality-evidence.test.tsx)
- [`src/components/page/quality-evidence.tsx`](../../Unilake-FE/src/components/page/quality-evidence.tsx)
- [`src/config/menu.ts`](../../Unilake-FE/src/config/menu.ts)
- [`src/types/cleaning.ts`](../../Unilake-FE/src/types/cleaning.ts)
- [`src/types/ingestion.ts`](../../Unilake-FE/src/types/ingestion.ts)
- [`src/types/staff-upload.ts`](../../Unilake-FE/src/types/staff-upload.ts)
- [`src/views/data/cleaning-view.test.tsx`](../../Unilake-FE/src/views/data/cleaning-view.test.tsx)
- [`src/views/data/cleaning-view.tsx`](../../Unilake-FE/src/views/data/cleaning-view.tsx)
- [`src/views/data/components/alert-banner.tsx`](../../Unilake-FE/src/views/data/components/alert-banner.tsx)
- [`src/views/data/components/import-table.tsx`](../../Unilake-FE/src/views/data/components/import-table.tsx)
- [`src/views/data/components/job-detail-drawer.tsx`](../../Unilake-FE/src/views/data/components/job-detail-drawer.tsx)
- [`src/views/data/dashboard-view.tsx`](../../Unilake-FE/src/views/data/dashboard-view.tsx)
- [`src/views/data/ingestion-view.tsx`](../../Unilake-FE/src/views/data/ingestion-view.tsx)
- [`src/views/staff/explore-view.tsx`](../../Unilake-FE/src/views/staff/explore-view.tsx)
- [`src/views/staff/staff-business-import.tsx`](../../Unilake-FE/src/views/staff/staff-business-import.tsx)
- [`src/views/staff/staff-overview-view.test.tsx`](../../Unilake-FE/src/views/staff/staff-overview-view.test.tsx)
- [`src/views/staff/staff-overview-view.tsx`](../../Unilake-FE/src/views/staff/staff-overview-view.tsx)
- [`src/views/staff/staff-upload-view.tsx`](../../Unilake-FE/src/views/staff/staff-upload-view.tsx)
- [`src/views/staff/staff-workbook-plan.tsx`](../../Unilake-FE/src/views/staff/staff-workbook-plan.tsx)
