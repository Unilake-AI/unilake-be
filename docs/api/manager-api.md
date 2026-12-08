# Manager MVP – API và UI

Manager **xem tình hình → phát hiện bất thường → tìm hiểu → theo dõi xử lý → xem báo cáo cập nhật**. Manager không giao việc, sửa dữ liệu, xác minh lỗi hay điều khiển pipeline.

## Phạm vi truy cập

Ba role dùng chung workspace, với các cặp domain/phòng: `HR_MANAGER → hr/PNS`, `ACADEMIC_MANAGER → academic/PDT`, `ADMISSIONS_MANAGER → admissions/PTS`.

Quyền hiện hành được đối chiếu DB. Dataset phải ACTIVE, đúng domain và phòng sở hữu; không tự mở quyền toàn domain. Dataset chưa gán owner không hiển thị. Người có nhiều role chỉ được hợp các cặp domain/phòng tương ứng. Phân quyền theo phòng sở hữu dataset, chưa phải lọc từng bản ghi theo phòng công tác.

Các chính sách xem toàn domain, trường nhạy cảm và truy vấn chi tiết chưa được mở rộng trong đợt thu gọn này. ADMIN/DATA_ADMIN/STAFF/VIEWER không tự có quyền vào API Manager.

## API giữ lại

Tiền tố `/api/v1`; tất cả yêu cầu Bearer token.

| API | UI sử dụng |
| --- | --- |
| `GET /manager/context` | Kiểm tra phòng/domain có quyền |
| `GET /manager/overview` | KPI, mức sẵn sàng báo cáo, thời điểm cập nhật và chất lượng chung |
| `GET /manager/analytics` | Biểu đồ cố định trong Tổng quan, không cần menu Phân tích riêng |
| `GET /manager/issues` | Danh sách yêu cầu sửa thuộc phòng/domain |
| `GET /manager/issues/stats` | Thống kê và phân trang yêu cầu |
| `GET /manager/issues/{issue_id}` | Chi tiết, người phụ trách, thời điểm cập nhật và lịch sử |
| `POST /nlq/ask` | Hỏi nghiệp vụ bằng Ollama local trên các view PostgreSQL theo vai trò và dataset. Hỗ trợ báo cáo rà soát điểm F. Xem [cách chạy](local-ai.md). |
| `GET /pipeline/profiles/review-queue` | Grant còn hiệu lực và cấu hình đã đăng ký đúng domain được duyệt |
| `GET /pipeline/profiles/{id}/revisions` | Lịch sử revision theo quyền governance hiện có |
| `POST /pipeline/profiles/{id}/approve` | Duyệt revision/fingerprint chính xác với grant hợp lệ và căn cứ nghiệp vụ |
| `POST /pipeline/profiles/{id}/revisions/{revision}/revoke` | Thu hồi quyết định theo quyền governance hiện có |

API dùng chung cho DATA_ADMIN/STAFF được giữ nguyên. Các API cấp/thu hồi grant tiếp tục chỉ dành cho ADMIN. Phê duyệt cấu hình không đồng nghĩa phê duyệt từng file upload hoặc từng snapshot.

## API và code đã bỏ

- `/manager/datasets`, `/manager/datasets/{id}` và các schema truy xuất nguồn kỹ thuật riêng của Manager.
- `/manager/{domain}/record-types`, `/manager/{domain}/records/{entity}`, `/manager/{domain}/records/{entity}/{id}` và repository đọc hồ sơ chi tiết.
- Trường `database_sync` trong tổng quan Manager: thuộc việc đồng bộ bảng nghiệp vụ chi tiết đã nằm ngoài MVP.
- Đăng ký router rỗng `/dashboard` và `/query-history`; chúng chưa từng cung cấp endpoint.

Các đường dẫn API đã bỏ trả 404. FE chuyển các URL trang cũ `/manager/analytics`, `/manager/datasets`, `/manager/records` về Tổng quan, `/manager/history` về tab lịch sử của Hỏi AI.

## Bộ lọc và dữ liệu báo cáo

`overview`: `domain`, `dataset_id`, `limit` 1–100 (mặc định 20), `offset` >= 0. Phân trang chỉ tác động `kpis`; số dataset/nguồn, chất lượng và thời điểm cập nhật tính toàn phạm vi.

`analytics`: thêm `entity`, `metric` (mặc định `record_count`). Các biểu đồ UI dùng:

| Domain | Entity | Metric |
| --- | --- | --- |
| hr | employee | record_count_by_employee_status |
| academic | student | record_count_by_program_id |
| admissions | admission | record_count_by_admission_status |

KPI/biểu đồ đọc `gold.current_metrics`. Mỗi nguồn giữ riêng dataset, scope, entity, revision/snapshot và `finished_at`. Đơn vị là **bản ghi**, không tự cộng các nguồn thành số người duy nhất. Không có dữ liệu trả danh sách rỗng, không tạo KPI bằng 0. Chưa hỗ trợ công thức tỷ lệ, so sánh theo kỳ hoặc khoảng ngày nghiệp vụ; bộ lọc không hỗ trợ trả 422.

`overview.status`: `NO_DATA` (chưa có nguồn), `PENDING` (chưa có Gold hiện hành), `PARTIAL` (một phần nguồn đã sẵn sàng), `READY` (mọi nguồn đã có Gold hiện hành). `last_updated_at` là lần công bố Gold mới nhất; từng KPI vẫn có thời gian riêng. Không dùng thời gian này để khẳng định mọi KPI cập nhật cùng lúc.

`issues`/`issues/stats`: `domain`, `dataset_id`, `department_id`, `assignee_user_id`, `status`, `mine_only`, `limit`, `offset`. Các filter không mở rộng scope. `issues` trả danh sách, `stats` không chịu phân trang. Chi tiết ngoài phạm vi trả 404.

Manager chỉ xem trạng thái `ASSIGNED`, `PENDING_VERIFICATION`, `VERIFIED`. **VERIFIED là kết quả sửa đã xác minh, chưa khẳng định báo cáo Gold đã được cập nhật.** Chưa có liên kết lỗi → KPI nên UI chỉ hiển thị chất lượng chung và thời gian công bố, không gán lỗi cụ thể cho KPI.

`context` vẫn trả cờ `needs_department_configuration`; phòng chưa cấu hình trả 403 ở API dữ liệu. `needs_department_assignment` giữ tương thích và luôn false. DB chưa sẵn sàng trả 503, không lộ thông tin kết nối.

## Hỏi AI và lịch sử

Không sử dụng MockLLM/EmptyGoldQueryExecutor làm kết quả thật. API Hỏi AI yêu cầu role Manager và trả 503 cho tới khi có tích hợp truy vấn thật kiểm soát domain, dataset, trường nhạy cảm và quyền hiện hành. UI hiển thị thông báo lỗi từ API, không ghi nhận đó là kết quả “không có dữ liệu”.

Lịch sử hiện lưu cục bộ theo tài khoản trên trình duyệt, chưa có API hoặc đồng bộ đa thiết bị. Không chuyển lịch sử dùng chung cũ sang tài khoản bất kỳ. Sidebar chỉ gồm Tổng quan, Hỏi UniLake AI, Chất lượng dữ liệu; Phê duyệt nguồn chỉ hiện khi có grant hợp lệ. Tài khoản/đăng xuất dùng menu tài khoản hiện có.

## Kiểm thử

```bash
.venv/bin/pytest tests/test_manager_api.py tests/test_silver_profile_governance.py tests/test_architecture.py tests/test_gold_pipeline.py --no-cov
GOLD_LIVE_TEST=1 .venv/bin/pytest tests/test_gold_live.py::test_manager_reads_current_gold_with_dataset_ownership_and_pagination --no-cov
```

Live test chỉ chạy khi bật rõ ràng, dùng dữ liệu kiểm thử riêng.

## Trung tâm báo cáo

- `GET /manager/reports/{domain}` trả danh mục theo phạm vi phòng ban hiện hành và grant phê duyệt. Các báo cáo dùng chung có mặt trong từng danh mục.
- `GET /manager/reports/{domain}/{code}` nhận `dataset_id`, `start`, `end`, `search`, `limit`, `offset` và `format`. Mặc định là `preview`; `pdf` và `xlsx` áp dụng lại đúng bộ lọc, bỏ phân trang xem trước và giới hạn 2.000 dòng cho mỗi lần xuất. Nếu vượt giới hạn, API yêu cầu thu hẹp bộ lọc.
- Registry quy định loại báo cáo, cột cho phép và mốc thời gian. Báo cáo nghiệp vụ đếm dữ liệu đã ghi vào hệ thống theo bằng chứng nguồn sở hữu hoặc phân công Nhân sự hiện hành. Bộ lọc ngày trên loại này dùng thời điểm cập nhật truy vết được. Báo cáo tuyển sinh theo năm dùng năm nghiệp vụ và có chú thích khi kết quả chỉ gồm một năm.
- Báo cáo tệp dựa vào các lượt nạp có phòng sở hữu. Tiếp nhận, kiểm tra, tổng hợp và cập nhật vào hệ thống dùng kết quả riêng. Các lần chưa kiểm tra giữ số liệu chất lượng ở trạng thái chưa có, còn giá trị 0 do PostgreSQL trả giữ nguyên.
- Báo cáo phê duyệt dùng dữ liệu quyết định hiện hành, chỉ trả những phiên bản thuộc bộ dữ liệu mà người dùng đang có quyền xem. Tên nội bộ, định danh kỹ thuật và địa chỉ kho tệp chỉ dùng để kiểm tra ở Backend.
- Các định dạng xuất dùng danh sách cột cho phép. Họ tên dùng ở danh sách và báo cáo hồ sơ cần đối chiếu, thông tin liên hệ, ngày sinh và số định danh cá nhân không có trong bộ cột xuất.
- Thời điểm tạo trong bản xem trước và bản tải phản ánh lúc truy vấn của từng bản. Hệ thống hiện có lịch sử truy vấn AI, chưa có tài nguyên lưu báo cáo, thành phẩm PDF/Excel hoặc chính sách tải lại. Chưa có chuỗi dữ liệu lịch sử đủ để tính biến động nhân sự theo kỳ.
- Thư viện PDF dùng Inter theo giấy phép OFL của tài sản giao diện hiện có. Tệp Excel chứa ba trang tính, định dạng ngày và số theo kiểu dữ liệu, đồng thời ghi dữ liệu văn bản dưới kiểu chuỗi.

### Kiểm chứng ngày 07-12-2026

- Chạy fixture tích hợp cho Nhân sự, Đào tạo và Tuyển sinh trên PostgreSQL local. Fixture cung cấp danh tính kiểm thử và thực hiện đối chiếu role, phạm vi bộ dữ liệu và truy vấn báo cáo với Backend thật. Các ca gọi mã báo cáo lạ, sai lĩnh vực, bộ dữ liệu không hợp lệ, truyền phòng ban tùy ý và xuất lịch sử thiếu grant được kiểm tra.
- Đã xuất và kiểm tra A4, tiếng Việt và bảng dữ liệu từ ba báo cáo tổng quan. Tệp Excel được mở lại bằng openpyxl để kiểm tra kiểu số, dữ liệu trống, ngày tháng, bộ lọc, cố định hàng và giá trị giống công thức.
- Kiểm thử Frontend bao gồm xem trước, áp dụng ngày và bộ dữ liệu, xuất đúng bộ lọc và khóa nút xuất sau khi đổi điều kiện.
- Đối chiếu riêng danh sách Nhân sự với tổng quan trên cùng phạm vi cho kết quả 114 hồ sơ. PDF chi tiết gồm 5 trang, lặp tiêu đề bảng và có số trang.
- Full Backend đạt 1.908 ca, 161 ca bỏ qua theo cấu hình. Ba vai trò và kiểm thử định dạng đạt 4/4 trên PostgreSQL local. TypeScript, ESLint trong phần báo cáo và Production Build đạt. Full Vitest còn các lỗi ở bộ kiểm tra menu, điều hướng và Chế độ giao diện từ trạng thái workspace ngoài thay đổi báo cáo. Full ESLint còn vấn đề ở các thành phần điều hướng ngoài phạm vi báo cáo.

### Nhãn nghiệp vụ và nguồn số liệu phân tích

- Cả hai trang Manager dùng tài liệu xem trước và xuất từ cùng Report Registry. Danh mục phân tích dùng `analysis=true` để bỏ chủ đề hiện chưa có bản ghi trong phạm vi Manager.
- Nguyên nhân giao diện cũ là danh mục lập trực tiếp từ các cặp entity/metric kỹ thuật, trong khi bộ diễn giải nhỏ hơn danh mục thực tế. Dòng tổng có dimensions rỗng bị gắn số thứ tự. Một số chiều hợp lệ có giá trị trống, và chiều danh mục trước đây bị rút gọn theo số ký tự. PostgreSQL vẫn giữ entity, metric, dimensions, dataset_id, scope, phiên bản đã xuất bản và giá trị.
- Các chủ đề số liệu đã tổng hợp chỉ dùng cặp entity/metric đã đăng ký và phiên bản hiện hành của từng nguồn. Hiển thị nguồn, lần nạp nếu truy vết được và thời điểm cập nhật. Giữ riêng các nguồn kể cả khi cùng nhãn. Đơn vị là số dòng của từng nguồn. Không có mẫu số liên nguồn được xác thực nên giao diện hiển thị số lượng. Các chiều chưa diễn giải có thể tra trong log module `app.repositories.manager_reporting_repo`.
- Các báo cáo từ dữ liệu nghiệp vụ dùng phạm vi đã kiểm chứng của bản ghi. Nhóm chức vụ, ngành, chương trình và phương thức có tên kèm mã nghiệp vụ để tách các danh mục cùng tên. Không có thay đổi Pipeline, Quality Policy, quyền hay migration.
