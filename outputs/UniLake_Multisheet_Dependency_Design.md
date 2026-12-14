# UniLake AI · Thiết kế an toàn phụ thuộc workbook nhiều sheet

Ngày 06/12/2026. Phạm vi là thiết kế, ma trận kiểm thử và đánh giá ảnh hưởng. Luồng Quality Review từng phần tiếp tục giới hạn một sheet hoặc CSV.

## Điểm kiểm tra hiện tại

Workbook Deferred Ingestion phân tích các dòng qua Mapping Revision và Reference Resolver, nhận diện provider trong tệp hoặc PostgreSQL, rồi ghi cạnh theo step. Cả trạng thái hiển thị và truy vấn nhận job đều chờ predecessor `SYNCED`. Với công bố từng phần, trạng thái đó chỉ chứng minh delta đã ghi, trong khi một khóa cụ thể trong delta dự kiến có thể đã bị cách ly. Hiện tại upload guard ngăn Quality Review của các step workbook. [Phân tích khóa và provider](../app/modules/ingestion/services/workbook_dependencies.py) · [Ghi và đọc kế hoạch](../app/modules/ingestion/services/workbook_batches.py) · [Ingestion claim](../app/repositories/ingestion_repo.py)

## Thiết kế đề xuất

1. Khi xác nhận kế hoạch, Materialize danh sách **khóa bắt buộc** cho từng nhóm dòng của successor. Dùng ImportContract + Reference Resolver để tạo khóa chuẩn gồm loại tham chiếu, namespace khi áp dụng, khóa đơn hoặc tuple đủ thành phần và điều kiện nghiệp vụ bắt buộc. Tên hiển thị chỉ là dữ liệu tìm kiếm trước khi phân giải. Ghim `workbook_batch_id`, SHA-256 tệp, plan digest, `step_id`, bản nhận diện sheet gồm tên và thứ tự trong tệp gốc, selector, locator, job gốc và ImportContract fingerprint/Mapping Revision. Cạnh step hiện tại vẫn quyết định thứ tự.
2. Khi predecessor kết thúc, đối chiếu receipt với tập khóa ngoài DB. Receipt phải liên kết root/attempt Job ID, Silver Snapshot, Gold Job ID, Business Synchronization receipt, Batch ID, source locator và delta đã commit. Phân loại từng khóa theo bảng dưới đây. Mã hoặc locator trong hồ sơ được hiển thị theo RBAC hiện hành. Append evidence mới cho mỗi attempt và giữ evidence cũ.
3. Đánh giá theo nhóm nghiệp vụ có thể tách biệt. Khi hợp đồng nguyên lô, một proof bắt buộc thiếu sẽ hoãn hoặc chặn cả step. Khi đã được duyệt partial cho workbook, loại nhóm không đủ proof, tính lại provider và lan truyền chặn theo đồ thị. Nếu không còn hàng hợp lệ, gặp vòng, nhiều provider tranh cùng khóa hoặc proof không đọc được thì giữ trạng thái chặn. Duyệt lại sau bản sửa qua luồng correction hiện hành.
4. Trong giao dịch Business Synchronization, kiểm lại khóa, trạng thái và revision theo cùng resolver với PostgreSQL, khóa hàng theo thứ tự ổn định và kiểm lại receipt/plan. Với tham chiếu đến bản ghi vừa thay đổi, yêu cầu điều kiện revision hoặc nội dung từ receipt. Khi bằng chứng đổi, rollback delta và ghi nguyên nhân kèm dòng nguồn. Đọc snapshot, callback worker và Gold Publication không xác định kết quả commit.
5. Với retry, proof mới phải khớp đúng hash kế hoạch đã ghim và lấy từ predecessor attempt có bằng chứng commit hợp lệ. Dùng khóa idempotency của lần đồng bộ để tránh ghi lặp. Khi bộ xử lý dừng giữa các step, khôi phục từ lineage đã lưu và chỉ tiếp tục sau khi chứng minh lại trạng thái.

| Kết quả đối chiếu khóa | Quyết định đề xuất |
|---|---|
| Đã commit cùng step và receipt, DB vẫn đúng điều kiện | Cho qua nhóm phụ thuộc |
| Khóa cũ cùng danh tính, trạng thái/revision thỏa nghiệp vụ | Cho qua nếu contract cho phép dùng phiên bản cũ. Ghi tham chiếu đến bản cũ |
| Dòng mới bị cách ly, không có bản cũ hợp lệ | Chặn hoặc hoãn nhóm phụ thuộc |
| Có bản cũ nhưng successor cần phiên bản mới | Chặn, ví dụ Admission Enrollment cần kết quả đã chốt đúng revision |
| Provider, namespace hoặc khóa ghép mơ hồ | Chặn và yêu cầu đối chiếu |
| Kho đối tượng/receipt không đọc được hoặc evidence không khớp | Hoãn để kiểm tra lại bằng chứng |

## Ma trận test trước khi bật

| Tình huống | Kỳ vọng và bằng chứng |
|---|---|
| Course mới bị cách ly, step Course sync được khóa khác | Class và Enrollment phụ thuộc bị chặn. DB không có key thiếu, Bronze giữ tất cả sheet |
| Cập nhật Course lỗi, khóa cũ còn ACTIVE | Class được dùng đúng phiên bản cũ nếu hợp đồng cho phép. Evidence chỉ rõ bản cũ và locator bị cách ly |
| Khoa cũ đã DRAFT/RETIRED hoặc bản ACTIVE không còn khớp | Major bị chặn, kể cả khi tiền nhiệm SYNCED |
| Người học/trạng thái Admissions có revision cũ | Enrollment bị chặn nếu khóa ghép hoặc revision không khớp |
| Trùng cung cấp khóa qua nhiều sheet, nhiều nhánh hoặc có cycle | Chặn nhánh mơ hồ và các nhóm phụ thuộc. Đồ thị ghi đúng lineage |
| Khóa tự nhiên giống nhau ở hai namespace hoặc giá trị tra theo tên có hai đích | Chặn theo nguyên nhân mơ hồ, audit không lẫn phạm vi truy cập |
| FK/reference thay đổi giữa kiểm tra và ghi | Transaction-time recheck chặn toàn bộ delta chưa an toàn, không có thay đổi trái phép |
| Retry sau sửa hoặc worker mất lease | Receipt đúng attempt, không trùng dòng, giữ lịch sử attempt |
| Staff thiếu quyền một domain, stale Mapping Revision, Bronze hash khác | Chặn theo RBAC hoặc binding hiện hành. Không gắn nhầm tệp hoặc revision |
| Workbook không có lỗi và hợp đồng ATOMIC_ONLY | Thứ tự, dữ liệu và kỳ vọng regression cũ giữ nguyên |

## Ảnh hưởng và điều kiện triển khai

Thay đổi tương lai tập trung ở Reference Resolver, workbook plan/claim, Gold Sync transaction và báo cáo trạng thái. Metadata phiên bản hóa trong object store phù hợp để thử nghiệm read-only; chỉ xem xét migration nếu cần truy vấn receipt theo khóa trong cơ chế claim hoặc cần bảo đảm tính duy nhất mà kho hiện tại không đáp ứng. Mặc định fail-closed khi không thể xác minh proof. Chạy shadow đối chiếu quyết định, kiểm truy vấn theo tập khóa và tải bộ nhớ, rồi chạy matrix trên PostgreSQL và MinIO trước khi mở một cặp provider/successor đã được duyệt. Thiết kế này chưa thay đổi Workbook Dependency Resolver.

## Triển khai thử trong Docker QA

Bản proof v1 đã thêm kiểm tra khóa đơn được bảo đảm bởi ràng buộc catalogue, receipt Business Sync và bằng chứng cách ly từ Cleaning Run. Kiểm thử live xác nhận nhận diện khóa đã sync, giữ bản cũ hợp lệ, chặn khóa bị cách ly và bản cũ không còn hiệu lực, giữ nhánh độc lập, chặn thay đổi tham chiếu giữa prepare và ghi, và retry. Các đối tượng khóa ghép có namespace tiếp tục dùng resolver và giao dịch nguyên lô hiện hành. Feature flag mặc định tắt. [RCA và test matrix](UniLake_Program_Workbook_RCA.md)
