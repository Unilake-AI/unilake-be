# Dynamic Data Mapping Engine

## Rà soát phạm vi

Luồng nhập nghiệp vụ có 21 ImportContract. Bộ dữ liệu Bronze đăng ký công việc được phép qua `dataset.upload_import_types`. Danh sách công việc, quyền truy cập và cấu trúc nghiệp vụ tiếp tục lấy từ catalog Backend.

| Lĩnh vực | ImportContract và nhóm công việc |
| --- | --- |
| Nhân sự | `hr_employee`, `hr_assignment`, `hr_qualification`, `hr_position_catalog`, `hr_qualification_catalog` |
| Đào tạo | `academic_faculty`, `academic_major`, `academic_program`, `academic_cohort_class`, `academic_course`, `academic_semester`, `academic_class_lecturer`, `academic_curriculum_catalog`, `academic_curriculum`, `academic_student`, `academic_class`, `academic_enrollment`, `academic_enrollment_grade` |
| Tuyển sinh | `admissions_registration`, `admissions_results`, `admissions_enrollment`, `admissions_year_catalog`, `admissions_method_catalog` |

Các điểm tích hợp gồm API file-layout, analyze, upload, trình đọc Excel ở Bronze và Silver, cấu hình Silver tự động, bộ lập kế hoạch giao dịch Gold, màn hình nạp tệp của cán bộ và trang Profiles của Data Admin. Workbook Đào tạo gồm nhiều **công việc khác nhau** tiếp tục đi qua quy trình Đào tạo hiện có. Nhóm sheet của engine này dành cho cùng một công việc đã chọn.

## Kế hoạch và thiết kế refactor

1. Tách việc ghép tiêu đề khỏi chuyển đổi giá trị. Engine chuẩn hóa Unicode, khoảng trắng, dấu câu và chữ tiếng Việt, sau đó áp dụng profile đã xác nhận, tên chuẩn, alias và từ đồng nghĩa theo ngữ cảnh. Một lựa chọn thủ công luôn được dùng cho lần nạp hiện tại. So khớp theo tên và kiểu mẫu chỉ tạo gợi ý. Cột trùng, cột chưa biết và trường bắt buộc còn thiếu đều có mã lỗi.
2. Lưu revision trong `app.import_mapping_revision` theo dataset, phòng ban sở hữu, hệ thống nguồn, loại upload CSV/Excel, công việc và fingerprint ImportContract. Backend chốt revision khi nhận tệp. API yêu cầu kiểm tra lại nếu revision đã thay đổi sau khi cán bộ xem trước. Cấu hình do Data Admin lưu có lý do và thông tin người sửa. Nút lưu profile ghi riêng cấu trúc đã xác nhận trong phạm vi dataset và nguồn. Thao tác đó không tạo alias.
3. Mở rộng Excel theo nhóm. API tìm các sheet có cùng tập trường sau ánh xạ trong công việc đã chọn và kiểm tra đến 20 dòng mẫu mỗi sheet. Cán bộ chọn nhóm hoặc một sheet. Server kiểm tra lại nhóm khi nhận tệp, lưu thứ tự cột từng sheet rồi Bronze Worker kiểm tra toàn bộ các dòng đã chọn. Bronze giữ nguyên workbook, Silver giữ tên tệp trong provenance và sheet/dòng nguồn trong record locator. Với workbook có tiêu đề giống nhau nhưng ý nghĩa phụ thuộc quy ước nội bộ, lựa chọn công việc và nhóm sheet của cán bộ là xác nhận nghiệp vụ.
4. Giữ dữ liệu ngoài contract trong tệp Bronze. Cột mở rộng được cấu hình đi vào đối tượng Parquet riêng liên kết qua `_source_record_id` trong Silver manifest. Schema nghiệp vụ và đối tượng Gold chỉ nhận trường thuộc contract.
5. Đối chiếu tham chiếu theo danh mục được khai báo. Mã khớp chính xác được ưu tiên. Tên chỉ được sử dụng khi khớp duy nhất trong danh mục. Silver lưu mã trong các cột phân tích và giữ giá trị đầu vào trong artifact nghiệp vụ để Gold kiểm tra lại. Gold ghi khóa ngoại theo giao dịch nghiệp vụ hiện có và trả lỗi thiếu hoặc trùng tham chiếu theo dòng.
6. Kiểm tra quy tắc ánh xạ, hợp đồng từng phòng, API và revision PostgreSQL, Excel một/nhiều sheet, lineage và ảnh hưởng đến publication. Xác minh thay đổi UI và kiểm tra tương thích với payload cũ.

## Vận hành và mở rộng

Migration `20261204_dynamic_mapping.sql` được đăng ký trong `upgrade.psql`. Sau khi nâng cấp, Data Admin mở **Cấu hình Silver (Profiles) → Ánh xạ tệp nhập** để đổi alias, từ đồng nghĩa, cột mở rộng và xem lịch sử. Dataset mới dùng một công việc đã đăng ký có thể dùng cùng engine và tạo cấu hình từ giao diện. Công việc hoặc lĩnh vực mới cần khai báo ImportContract cùng quyền và quy tắc ghi dữ liệu tương ứng trong hệ thống.

## Kiểm tra đồng bộ Gold

Job mới ghi dataset, lĩnh vực, hệ thống nguồn, nguồn tải, tên tệp và danh sách sheet đã chọn vào manifest nghiệp vụ Silver. Gold kiểm tra ràng buộc dataset, lĩnh vực, namespace, revision và vị trí dòng. Snapshot cũ tiếp tục đối chiếu dataset theo lineage đã công bố.

Gold phân biệt hợp đồng chưa đăng ký trong worker, sai lĩnh vực, lỗi phiên bản ánh xạ và lỗi tham chiếu theo dòng. Khi nâng cấp code hoặc registry, triển khai cùng phiên bản cho API, Silver Worker và Gold Worker. Khởi động lại tiến trình Python sau khi cập nhật code trên volume bind mount.

Các danh mục có khóa ngoại dùng danh mục tham chiếu và khóa ngoại của bảng đích để ghi mã định danh. Danh mục phòng ban hệ thống dùng cho phân quyền. “Nhóm ngành” có thể giữ như dữ liệu phân loại tại Silver. Bộ dữ liệu Ngành đào tạo tra mã hoặc tên duy nhất của khoa đang hoạt động trong danh mục Khoa.

## Kiểm tra ngữ nghĩa trước khi nạp

Lịch sử revision 1 của dataset 11 ghi thao tác `PROFILE_CONFIRMED`, với `Nhóm ngành → department_code` trong profile và `Đơn vị quản lý` trong danh sách chỉ giữ tại Bronze. Không có alias cấu hình cho ánh xạ đó. Profile áp dụng lại theo cấu trúc tiêu đề mà trước đây chưa kiểm tra nội dung cột tham chiếu.

API file-layout và upload quét các hàng đã chọn theo lô và trả tối đa 200 lỗi tham chiếu. Kết quả nêu giá trị, danh mục, sheet và dòng gốc. Mã chính xác được ưu tiên trước tên duy nhất trong danh mục. Upload nghiệp vụ chặn lỗi tham chiếu dù client cũ còn gửi xác nhận. Cán bộ có thể tra danh mục, chuẩn bị yêu cầu bổ sung và bấm kiểm tra lại trên cùng tệp. Gold vẫn kiểm tra toàn bộ dữ liệu trong giao dịch ghi.

Chế độ `processing_mode=bronze_only` tiếp nhận tệp qua kiểm tra cấu trúc Bronze và không xếp hàng Silver. Màn hình theo dõi nêu rõ kết quả chỉ lưu Bronze. Khi dữ liệu đủ điều kiện, có thể tạo một job nghiệp vụ mới theo quy trình nạp lại từ Bronze.

Nếu nghiệp vụ dùng chế độ `unmapped_policy=bronze`, cột ngoài contract được giữ trong tệp Bronze và có thể được ánh xạ thủ công. Cột mở rộng đã khai báo tiếp tục được lưu tại Silver. Điểm tương đồng chỉ xếp hạng gợi ý. Các tiêu đề cạnh tranh cùng một trường cần được phân giải trước khi ánh xạ.

Data Admin có thể sửa hoặc ngừng dùng profile từ phiên bản kế tiếp. Phạm vi và nội dung revision đã ghim trong các job đã tạo tiếp tục phục vụ truy vết. Endpoint `POST /api/v1/ingestion/jobs/{job_id}/reimport` cho phép Data Admin tạo job mới từ bản Bronze nguyên gốc của job upload thành công. Body dùng cùng `ImportOptions` với upload, ví dụ `{"import_type":"academic_major","mapping_revision":3,"unmapped_policy":"bronze"}`. Nếu API trả `IMPORT_REFERENCE_VALIDATION_FAILED`, cần sửa ánh xạ hoặc đối chiếu danh mục trước khi nạp nghiệp vụ. Endpoint kiểm tra checksum, phiên bản object, giới hạn kích thước và hệ thống nguồn. Job mới lưu `replay_of_job_id` và có chuỗi xử lý riêng. Retry thông thường tiếp tục dùng revision của job ban đầu.

`academic_program` ghi danh mục chương trình vào `app.program`. Mã khoa nếu có phải khớp với khoa sở hữu ngành. `academic_cohort_class` ghi danh mục lớp sinh hoạt vào `app.cohort_class` theo chương trình, khóa tuyển sinh và cố vấn học tập nếu có. Sinh viên có thể tham chiếu lớp bằng mã lớp cụ thể. Batch xử lý chương trình trước khung chương trình và lớp sinh hoạt, rồi xử lý sinh viên có mã lớp sau khi lớp đã đồng bộ.

`academic_curriculum_catalog` tiếp nhận thông tin khung theo chương trình và phiên bản. Bộ tiếp nhận Khung chương trình cũng hỗ trợ `academic_curriculum` cho tệp có mã học phần. Cả hai công việc dùng chung khóa chương trình và phiên bản khi tra cứu khung.

## Từ điển giá trị theo revision

Trong **Cấu hình Silver (Profiles) → Ánh xạ tệp nhập**, chọn dataset, loại nguồn và công việc. Mở **Từ điển giá trị** và nhập từng cặp theo dạng `Đang hoạt động = ACTIVE` dưới trường cần cấu hình. Danh sách đích hợp lệ do ImportContract cung cấp. Lưu kèm lý do sẽ tạo revision mới trong PostgreSQL cùng lịch sử người thay đổi. Job đang xử lý hoặc được retry dùng cấu hình đã ghim khi tiếp nhận.

Cả 21 hợp đồng dùng chung bộ chuyển đổi. Từ điển áp dụng cho enum và boolean. Ngày, số và chuỗi định danh tiếp tục dùng quy tắc kiểu dữ liệu. Khi tìm nhãn, hệ thống chuẩn hóa Unicode, chữ hoa/thường, dấu tiếng Việt và khoảng trắng, đồng thời giữ dấu câu. Hai nhãn có cùng dạng chuẩn hóa chỉ được khai báo một lần. Giá trị không khớp xuất hiện ở màn hình xem trước theo cột, sheet và dòng gốc, đồng thời chặn nạp nghiệp vụ. Bronze giữ tệp gốc. Silver chuyển nhãn sang giá trị chuẩn trước khi kiểm tra kiểu và Gold kiểm tra các ràng buộc nghiệp vụ dựa trên giá trị chuẩn đó.

## Trường bắt buộc và nguồn giá trị bổ sung

Công việc `academic_faculty` nhận danh mục Khoa qua `app.faculty`. Tệp cần Mã khoa và Tên khoa. Khi thiếu cột Loại đơn vị, công việc bổ sung `Faculty` và lưu nguồn giá trị trong Silver. Nếu tệp có cột này, Value Mapping đưa nhãn về giá trị chuẩn rồi kiểm tra giá trị phải là `Faculty`. Mã phòng ban phân quyền được dành riêng trong hệ thống. Xem [migration danh mục Khoa](faculty-catalog-migration.md).

Xem trước quét các dòng được chọn bằng bộ chuyển đổi dùng chung với Silver. Ô bắt buộc bị trống, giá trị sai kiểu và giá trị khác với ngữ cảnh nhập đã chọn đều được báo trước khi tạo job nghiệp vụ. Các quy tắc chỉ áp dụng khi tạo mới bản ghi đích vẫn được Gold kiểm tra theo giao dịch, để các nghiệp vụ cập nhật tiếp tục dùng dữ liệu hiện có.

Hai công việc nhận ngữ cảnh do cán bộ chọn là `admissions_registration` (chương trình, năm, phương thức tuyển sinh) và `academic_curriculum` (chương trình, phiên bản). Silver ghi các giá trị lấy từ ngữ cảnh hoặc quy tắc của công việc vào `supplemented_values` trong bản ghi nghiệp vụ, cùng vị trí dòng gốc. Khi ô nguồn đã có giá trị, hệ thống kiểm tra giá trị đó khớp với ngữ cảnh trước khi xử lý. Bronze giữ nguyên tệp tải lên.

## Một giao diện nạp workbook

Chọn tệp Excel trong **Nạp dữ liệu** sẽ nhận diện các sheet qua ImportContract và cấu hình của bộ tiếp nhận đang chọn, nếu có. Tên sheet dùng để hiển thị và truy vết. Các tiêu đề có thể nhận vào nhiều công việc được đưa ra xác nhận. Sheet trống, sheet ẩn hoặc sheet chưa có contract khả dụng được liệt kê để người dùng biết phần nào cần xử lý.

Các sheet cùng công việc và tương thích được gửi qua `parser_options.sheet_names`. Backend tạo `sheet_layouts` và ExcelReader đọc từng sheet từ workbook gốc trong một job. Với nhiều công việc, người dùng chọn đích cho từng sheet và xác nhận kế hoạch. Hệ thống kiểm tra ánh xạ và giá trị của các sheet đã chọn trước khi tạo job. Tham chiếu được kiểm tra lại trước từng bước, sau khi các job phụ thuộc đã đồng bộ. Các bước dùng bản Excel gốc, ghim Mapping Revision và giữ tách biệt phạm vi snapshot theo công việc và nhóm sheet.

Workbook quan hệ cũ dùng ID nội bộ vẫn được hỗ trợ trong cùng giao diện. Luồng tương thích xử lý các công việc thực sự xuất hiện trong tệp và chỉ yêu cầu các sheet cần thiết để đối chiếu ID của những công việc đó.

### Batch có phụ thuộc nghiệp vụ

Kế hoạch batch phân biệt tham chiếu đã có trong PostgreSQL, tham chiếu do một dòng hợp lệ của bước khác cung cấp, dữ liệu thiếu và trường hợp nhiều kết quả. Resolver dùng ImportContract, danh mục tham chiếu và khóa ngoại đích. Đăng ký tuyển sinh được đối chiếu theo tổ hợp thí sinh, chương trình, năm, phương thức và phạm vi nguồn. Kết quả học phần được đối chiếu theo cặp sinh viên và lớp.

API xác nhận khóa kế hoạch theo nội dung workbook, cấu hình và Mapping Revision. Một Batch ID chỉ tạo một tập job cho kế hoạch đó. Mỗi job giữ workbook Excel gốc và vị trí sheet/dòng. Hàng đợi chỉ chạy bước phụ thuộc sau khi bước tiền nhiệm có kết quả `SYNCED` ở PostgreSQL. Parser, mapping, validation và kiểm tra quyền của Gold tiếp tục áp dụng. Có thể đóng giao diện sau khi xác nhận và mở lại trang tiến độ theo Batch ID.

Nếu bước tiền nhiệm gặp lỗi, trạng thái của các bước phụ thuộc được hiển thị là tạm dừng. Các bước độc lập vẫn được nhận xử lý. Chạy lại Bronze, Silver hoặc Gold bằng quy trình retry hiện có sẽ cập nhật trạng thái theo lần thử của job gốc. Nếu workbook hoặc Mapping Revision thay đổi, kiểm tra lại rồi xác nhận một batch mới. Danh mục nguồn chưa có ImportContract tạo mới cần được thiết lập qua luồng quản trị của danh mục đó.
