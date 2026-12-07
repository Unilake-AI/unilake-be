# UniLake AI · Academic Program Integrity Audit

Ngày 06/12/2026. `academic_program` giữ phân loại **ATOMIC_ONLY** và nằm ngoài Quality Review từng phần. Kiểm toán xác định sai lệch giữa khóa mà PostgreSQL bảo đảm và khóa fallback của Business Planner.

## Định danh thực tế

- `program_id` là PK vật lý. `program_code` là khóa nghiệp vụ duy nhất, bắt buộc và dài tối đa 30 ký tự. `major_id` là FK bắt buộc đến Ngành. Hai chương trình được phép dùng cùng `major_id`. Các FK đi vào Program từ `admission`, `student`, `curriculum` và `cohort_class` giữ `program_id`. Kiểm kê dữ liệu PostgreSQL QA lúc truy vấn có 0 ngành chứa nhiều Program. Kết quả này mô tả dữ liệu tại thời điểm kiểm tra. [ORM](../app/modules/users/models.py) · [Ràng buộc PostgreSQL QA](UniLake_Quality_Rollout_Constraints.txt)
- ImportContract dùng `program_code`, `program_name`, `major_code`, `degree_level` làm anchor, phục vụ nhận diện/validation đầu vào. Reference Lookup của các hợp đồng tiêu thụ dùng `program_code`. Luồng Academic Workbook catalog riêng cũng tra đích bằng `CatalogSpec.key = program_code`. [ImportContract](../app/modules/ingestion/business_imports.py) · [Reference Lookup](../app/modules/ingestion/reference_lookup.py) · [Academic Workbook catalog](../app/modules/ingestion/services/academic_catalog.py)

## INSERT, UPDATE và UPSERT qua Business Planner

1. `add_catalog_row` tạo source identity từ toàn bộ anchor. `major_code` được phân giải thành `major_id`. Nếu cung cấp `faculty_code`, code kiểm tra Khoa ACTIVE và khớp Khoa quản lý Ngành.
2. Khi source identity có sẵn, `resolve_existing` chọn PK từ registry. Việc đổi tên/bậc hoặc mã Ngành làm đổi source key và có thể chuyển sang fallback. Khi thiếu identity, `add_catalog_row` lấy danh sách khóa ngoại do ít nhất một anchor (`major_code`) không phải cột vật lý. Khóa fallback thực tế của Program là `(major_id,)`.
3. `matching_rows` lấy kết quả theo thứ tự PK rồi gán vào dictionary theo khóa tra. Nếu nhiều Program cùng Ngành thì mục sau cùng ghi đè mục trước. UPDATE/UPSERT có thể lập kế hoạch với sai PK. Kiểm tra UNIQUE có thể chặn nếu mã đầu vào đã thuộc hàng khác, nhưng bản thân việc chọn đích vẫn sai và mã mới có rủi ro cập nhật nhầm đích. INSERT cũng có thể bị báo đích đã tồn tại đối với mã mới cùng Ngành. [Business Planner](../app/repositories/business_import_repo.py)

## Tái hiện trên PostgreSQL QA

Chạy `Planner.add_catalog_row` và `resolve_existing` thực tế trong giao dịch có hai Program tạm cùng Ngành, không có source identity. Cả ba chế độ nhận mã `QAP6602324D0EA`, tên mới, nhưng đều chọn mã `QAP6602324D0EB` qua fallback `major_id`. Không gọi apply. Sau rollback, truy vấn xác nhận không còn hai Program fixture. [Bằng chứng Planner](UniLake_Quality_Rollout_Evidence.json)

## Đề xuất sửa

- Khai báo khóa tra cứu vật lý và khóa source identity ổn định riêng cho Program, cùng dùng `program_code` đã chuẩn hóa. Giữ các anchor hiện có để nhận diện file và validation. Coi `major_code` là tham chiếu và tên/bậc là thuộc tính nghiệp vụ. Quy tắc đổi `major_id` cần quyết định riêng nếu đã có hồ sơ phụ thuộc.
- Với identity cũ, xác minh PK còn tồn tại và mã trên PK bằng mã nguồn/chính sách đổi mã đã duyệt. Nếu identity và tra cứu `program_code` không thống nhất, chặn và đưa vào đối chiếu Data Admin. Kế hoạch chuyển cách ghi identity cần tương thích với lịch sử, giữ namespace và evidence. Triển khai bằng resolver/adapter trước khi cân nhắc migration nào.
- Thêm regression hai Program chung Ngành, đổi tên/bậc, UPDATE mã thiếu, INSERT mã mới cùng Ngành, UPSERT mã hiện hữu, identity lịch sử xung đột, quyền theo namespace và hai giao dịch cùng mã. Kiểm mọi FK vào Program vẫn trỏ đúng PK. Chỉ mở Safe Partial Publication sau khi giải quyết định danh và chạy các ca này trên PostgreSQL/MinIO.

Đợt này không sửa Planner, không thay đổi constraint và không bật Program.

## Kết quả sửa và kiểm chứng

Planner hiện chọn Program bằng `program_code`, đồng thời giữ `major_id` là FK. Source identity mới chỉ dùng mã ổn định trong namespace và kiểm tra tính nhất quán với các identity lịch sử. Regression PostgreSQL xác nhận nhiều Program cùng Ngành có thể được thêm và cập nhật độc lập, Khung chương trình giữ đúng PK, retry không chèn trùng, UPDATE mã thiếu và identity sai đều bị từ chối. Hợp đồng giữ `ATOMIC_ONLY`. [RCA và kết quả đợt sửa](UniLake_Program_Workbook_RCA.md)
