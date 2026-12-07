# UniLake AI · Triển khai không gian Quản trị dữ liệu

## Màn hình và API

| Khu vực | Thay đổi | API dùng lại hoặc bổ sung |
|---|---|---|
| Tổng quan | 9 chỉ số có nguồn riêng, danh sách việc cần ưu tiên, xu hướng tiếp nhận, chất lượng theo phòng ban, nhóm lỗi và kết quả cập nhật nghiệp vụ | Dùng thống kê lần nạp, nguồn, yêu cầu sửa và cách ly. Bổ sung `GET /datasets/stats`, `GET /pipeline/profiles/approval-overview` và các báo cáo tổng hợp. |
| Bộ dữ liệu | Drawer sáu tab có thông tin tổng quan, nguồn cùng hệ thống, loại nạp, chất lượng, lịch sử kiểm tra và phiên bản đang dùng để tổng hợp | Dùng `GET/POST /datasets`, ownership, import types, cleaning runs. Bổ sung `PATCH /datasets/{id}` để sửa tên, mô tả hoặc danh sách loại nhập. Kiểm tra bản đã đọc dưới khóa giao dịch. Thêm lọc `dataset_id` cho danh sách nguồn tổng hợp hiện hành. |
| Nguồn, tệp và nghiệp vụ | Giữ công cụ đăng ký, kiểm tra kết nối, chỉnh cấu hình. Mở luồng nạp Excel/workbook và tra cứu tệp, lịch sử nạp, dữ liệu nghiệp vụ ba lĩnh vực bằng thành phần dùng chung | `/datasources`, `/staff/context`, `/staff/files/{domain}`, `/staff/business/{domain}`, `/ingestion/imports/*` và `/ingestion/uploads`. |
| Chất lượng | Điều hướng sang tổng quan, hồ sơ cần sửa, yêu cầu, chờ xác minh và lịch sử. Giá trị dòng gốc đọc qua API kiểm tra quyền | Dùng cleaning runs, `/quarantine-records` và `/data-quality-issues`. Giữ kiểm tra giao đúng đơn vị, đối chiếu và xác minh. |
| Cấu hình và phê duyệt | Tách quy tắc làm sạch, ánh xạ tên cột, ánh xạ giá trị và lịch sử. Trang phê duyệt cho biết phiên bản, phạm vi, người có quyền và quyết định | Dùng mapping revisions, value requests và profile revisions. `approval-overview` dùng kiểm tra phân công và quyền hiệu lực hiện hành. |
| Vận hành và truy vết | Nhóm tiếp nhận, kiểm tra, phiên bản, tổng hợp và cập nhật nghiệp vụ, máy xử lý thành các trang chuyển nhanh. Giữ route và tham số cũ | Dùng auto-pipeline, cleaning, snapshots, workers, Gold, database-sync và `/governance/lineage`. |
| Báo cáo | 11 chủ đề. Có bộ lọc lĩnh vực, bộ dữ liệu và thời gian, xem trước, biểu đồ khi phù hợp, bảng và xuất PDF/Excel | Bổ sung `GET /governance/reports` và `GET /governance/reports/{code}`. Dùng cùng phép chọn dữ liệu cho xem trước và xuất. Dùng lại renderer PDF/XLSX và quy tắc bảo vệ công thức Excel của Manager. |
| Cá nhân | Menu thông báo, hoạt động nạp dữ liệu và hồ sơ | Dùng `/notifications`, lịch sử tệp và hồ sơ chung. Route AI cũ được giữ, chưa đưa vào menu. |

## Ma trận quyền

| Chức năng | DATA_ADMIN | ADMIN | Manager | Staff và Viewer |
|---|---|---|---|---|
| Workspace `/data`, thống kê/báo cáo quản trị, cấu hình loại nạp của bộ dữ liệu | Quyền Data Admin hiện có | Cần có vai trò Data Admin | Không | Không |
| Tra cứu tệp và nghiệp vụ | Theo phạm vi Backend cấp | Theo khả năng và vai trò hiện có | Theo phòng ban và phạm vi hiện có | Staff theo phạm vi, Viewer dùng luồng đọc hiện có |
| Tải tệp gốc trong màn hình dùng chung | Theo chính sách Backend hiện hành đối với lần nạp | Theo chính sách hiện hành | Không cấp thêm | Theo chính sách hiện hành |
| Giao và xác minh yêu cầu | Theo workflow hiện có | Quyền hiện hành | Giám sát theo phạm vi | Staff xử lý yêu cầu thuộc quyền |
| Cấp/thu hồi quyền phê duyệt | Không | Theo cơ chế ADMIN | Không tự cấp | Không |
| Quyết định phê duyệt phiên bản | Trang mới theo dõi, dùng workflow hiện có | Theo vai trò riêng hiện hành | Cần grant, phân công hiệu lực và phiên bản hợp lệ | Không |

## Tính nhất quán của số liệu

- Biểu đồ chất lượng chọn kết quả kiểm tra hoàn tất gần nhất của từng lần nạp trong phạm vi thời gian. Báo cáo phòng ban dùng chủ sở hữu bộ dữ liệu hiện tại. Một hồ sơ cách ly có thể mang nhiều nhãn lỗi nên tổng các nhóm có thể lớn hơn tổng số hồ sơ.
- Dashboard ghi rõ chỉ số cách ly là số hồ sơ đã ghi nhận. Bảng kết quả xử lý tệp giữ số dòng chưa xác định ở trạng thái chưa có số liệu. Báo cáo chỉ dùng các đếm được lưu như dòng đã đọc, hợp lệ, cách ly và gộp trùng.
- Báo cáo đồng bộ lấy trạng thái từ lượt cập nhật nghiệp vụ riêng. Trạng thái tổng hợp không được dùng để tính số lượt cập nhật thành công.
- Các truy vấn chạy trên dữ liệu hiện có và nối theo khóa lưu trữ. Bộ lọc thời gian dùng ngày tại Việt Nam. Lần tải lại báo cáo đọc dữ liệu mới nhất tại thời điểm xuất, vì vậy dữ liệu có thể đổi nếu có lượt xử lý mới giữa lúc xem và xuất.

## Các phần còn mở

- Chưa đưa thao tác tắt/kích hoạt cả bộ dữ liệu vào UI. Thay đổi vòng đời cần kiểm sự phối hợp với tác vụ đang chờ, quy tắc đang duyệt và phiên bản đang dùng. Liên kết nguồn hiện theo hệ thống nguồn; chưa có quan hệ ghép trực tiếp từng nguồn vào nhiều bộ dữ liệu.
- Truy vết đọc các cạnh đã lưu. Chưa có chuỗi hợp nhất ở cấp từng bản ghi cho toàn bộ 23 hợp đồng. Màn hình phê duyệt chưa có kết quả chạy thử gắn cố định vào từng phiên bản quy tắc, hoặc một sự kiện gửi duyệt độc lập.
- Thống kê chưa có số dòng đã chuẩn hóa độc lập trên các lượt cũ thiếu bằng chứng giá trị thay đổi. Chưa có kho lưu cấu hình và tệp báo cáo.
- Giao diện dùng các thao tác Preview, Retry và công bố hiện có. Không có thay đổi schema, pipeline, RBAC hoặc feature flag.
- Các bộ live có ghi dữ liệu cần Docker QA riêng, dataset đã bật đúng tính năng và các tài khoản seed. Chưa phát lại 45 ca Governance live, 12 ca pilot Học phần và toàn bộ integration cho các hợp đồng rollout trong lượt này.

## File thay đổi

- Backend · `app/modules/datasources/datasets_router.py`, `app/modules/governance/{router,reports}.py`, `app/modules/ingestion/contracts/business_imports.py`, `app/modules/manager/{contracts,report_exports}.py`, `app/modules/pipeline/routers/{gold,profiles}.py`, `app/repositories/{governance_reporting_repo,staff_dataset_repo}.py`, `tests/test_governance_api.py`.
- Frontend · Routes dưới `src/app/data`; `src/config/menu.ts`; điều hướng workspace; API Data Admin cho datasets, Gold, profiles, reports; các view Data Admin cho dashboard, chất lượng, bộ dữ liệu, cấu hình, phê duyệt, truy vết và báo cáo. Các phần nạp, quản lý tệp và tra cứu dùng lại `src/views/staff` với thông số workspace riêng.
- Kiểm thử Frontend · menu, workspace navigation, Lineage và regression mới cho báo cáo.

## Kiểm thử thực tế

- Chrome với phiên Data Admin hiện có · kiểm tra dashboard, nhóm điều hướng, bản xem trước báo cáo, drawer bộ dữ liệu Học phần và quản lý tệp ở ba lĩnh vực. Job 91 hiển thị `03_Trung_lap.xlsx`, `duc`, `19:33 05-12`, 13 dòng, 1 trang tính. Thông tin kỹ thuật đóng mặc định.
- PostgreSQL và MinIO Docker QA · đọc 11 báo cáo. Phạm vi cho lượt nạp có 10 Nhân sự, 71 Đào tạo và 10 Tuyển sinh. Xuất PDF và Excel từ dữ liệu đọc được, kiểm tra cấu trúc tệp và đối chiếu tổng Excel với bảng xem trước. Trình kiểm thử Chrome chưa xác nhận đường dẫn tệp tải xuống do sự kiện tải tệp không được trả về.
- Backend · 1.917 đạt, 161 bỏ qua theo điều kiện môi trường. Bộ kiểm tra Governance API, phê duyệt, ranh giới module và renderer có 146 đạt, 3 bỏ qua.
- Frontend · 271/276 Vitest đạt. Năm ca còn lỗi nằm ở menu Manager và menu tài khoản. ESLint phạm vi thay đổi và TypeScript đạt. ESLint toàn dự án có 6 cảnh báo tồn tại trong menu tài khoản.
