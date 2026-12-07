# UniLake AI · Unified Quality Policy

Retest ngày 06/12/2026 trên Docker QA riêng với PostgreSQL và MinIO. Không có database migration. Job Bronze-only hiện tại và các chính sách công bố ngoài pilot giữ nguyên.

## Phase 1 · Unified Quality Evidence

- Backend dùng app/shared/quality_policy.py để chuẩn hóa mức độ CRITICAL, ERROR, WARNING và INFO, phạm vi, hành động và nguyên nhân. Preflight, Bronze Diagnostics và báo cáo Cleaning dùng chung bộ tổng hợp theo quy tắc, trường, bước và locator. Số dòng ảnh hưởng được đếm theo locator duy nhất.
- Upload ghim phiên bản chính sách. Bằng chứng ghi kèm Mapping Revision, ImportContract fingerprint, Bronze version và Batch ID khi có. Báo cáo lịch sử đọc nội dung đã lưu. Test kiểm tra dữ liệu riêng tư, đếm dòng duy nhất và đọc báo cáo cũ khi quy tắc hiện hành thay đổi.
- Phân loại này áp dụng cả HR, Academic và Admissions. Luồng hiện tại chạy song song với bằng chứng mới mà giữ quyết định công bố cũ.

## Phase 2 · Row-level Error Handling

- business_import_profile.py tách dữ liệu hợp lệ, dòng cách ly và lỗi chặn. uploads.py chỉ cho phép tiếp nhận lỗi dòng đủ điều kiện khi Staff chủ động chọn Quality Review trên dataset Học phần được bật pilot. Validator vẫn quét toàn tệp. Worker không tự công bố job chờ review.
- Job QA #54 nhận đủ 40 dòng. Quarantine truy xuất đúng hai dòng Excel 31 và 36 từ phiên bản MinIO đã ghim. Khi chưa phê duyệt hoặc lượt chạy không cho phép công bố từng phần, Silver không được công bố.

## Phase 3 · Safe Partial Publication

- course_quality.py dùng khóa duy nhất course_code, kiểm tra xung đột khóa, chế độ ghi và lớp hoặc khung chương trình phụ thuộc. source_cleaning.py kiểm lại phê duyệt khi giao dịch công bố Silver được chốt. silver/publication.py kiểm tra toàn bộ snapshot dự kiến sau khi gộp.
- INSERT yêu cầu khóa mới, UPDATE yêu cầu khóa đã có, UPSERT chỉ cập nhật khóa trong phần hợp lệ. Pilot dùng phiên bản Silver hiện hành và từ chối FULL REPLACEMENT. API từ chối kích hoạt lại snapshot tăng dần cũ.
- Job #54 công bố Silver 38 dòng. Job #55 chỉ đồng bộ một dòng mới hợp lệ, snapshot vẫn giữ đủ 38 khóa, gồm bản cũ của dòng bị cách ly và các khóa vắng mặt trong tệp. Retry tạo thêm 0 bản ghi.
- Job #56 bị chặn vì cùng khóa với dòng cách ly. Job #57 bị chặn vì lớp phụ thuộc. Khi lớp phụ thuộc được tạo sau Silver, Gold 776fd130-6571-4b3b-b22a-59846184ba08 công bố thành công nhưng Business Synchronization bị chặn với QUALITY_COURSE_DEPENDENTS. PostgreSQL giữ học phần ở trạng thái ACTIVE.
- Batch pilot mới chờ batch trước trong cùng scope đồng bộ xong để giữ đầy đủ delta. Nếu sync bị chặn, Data Admin cần xử lý nguyên nhân rồi chạy lại trước khi công bố tiếp. Pilot giới hạn một sheet nghiệp vụ hoặc một CSV. Tính năng mặc định tắt khi không đặt QUALITY_COURSE_PILOT_DATASET_ID. Grant QA tạm đã thu hồi.

## Phase 4 · Frontend

- Component quality-evidence.tsx hiển thị số dòng, các nhóm lỗi, mức độ, phạm vi, lý do công bố và phiên bản. Staff upload hiển thị kết quả dự kiến. Cleaning View đưa cấu hình Học phần vào hàng đợi phê duyệt hiện có. Trạng thái Silver, Gold và Business Synchronization hiển thị riêng.
- Chrome QA hiển thị đủ 40 dòng, 38 hợp lệ và 2 dòng dự kiến cách ly trên cả Staff và Data Admin. 17 test Frontend PASS. TypeScript toàn kho còn lỗi có trước về d.retry_wait ở staff-overview-view.tsx:259.

## Phase 5 · Regression

- 45/45 ca Governance đã PASS tiếp tục PASS khi đối chiếu Expected Result gốc qua API, PostgreSQL, MinIO và kiểm tra UI phù hợp. Năm ca N/A cũ nằm ngoài phạm vi retest.
- 1.905 test Backend PASS trong lượt tổng quát. 150 test opt-in được bỏ qua theo môi trường mặc định. Test Học phần live chạy riêng và PASS, gồm tình huống tham chiếu thay đổi trước lúc ghi PostgreSQL.
- Các test mới gồm: 01 công bố 38/40 dòng; 02 xung đột khóa sạch/cách ly; 03 bản ghi phụ thuộc; 04 giữ bản cũ khi cập nhật lỗi; 05 bảo toàn khóa vắng mặt trong UPSERT; 06 phụ thuộc thay đổi trước lúc ghi; 07 nội dung xung đột cùng khóa; 08 retry; 09 lịch sử phiên bản chính sách; 10 RBAC; 11 một dòng có nhiều lỗi; 12 không đủ điều kiện công bố.
- Bằng chứng JSON đi kèm có bảng kết quả 45 ca gốc, kết quả pilot, Job ID, Cleaning Run ID, snapshot, phản hồi API và đối chiếu PostgreSQL.
