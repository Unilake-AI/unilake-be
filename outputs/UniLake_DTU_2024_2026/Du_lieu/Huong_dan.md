# Dữ liệu mẫu UniLake × Đại học Duy Tân 2024–2026

Bộ dữ liệu mô phỏng ba khóa tuyển sinh, mỗi khóa có 2.000 sinh viên đã xác nhận nhập học. Mốc chốt mô phỏng là 31/12/2026. Có 5 học kỳ, 6 học phần trên mỗi sinh viên mỗi học kỳ, 108.000 đăng ký và 108.000 kết quả có điểm giữa kỳ, cuối kỳ, tổng kết, hệ 4 và điểm chữ. Hồ sơ cá nhân, lịch học, khung chương trình, tín chỉ và điểm đều là dữ liệu giả lập. Email dùng tên miền `example.invalid`. Các trường tùy chọn CCCD và điện thoại để trống.

## Tệp dữ liệu

| Thư mục | Nội dung |
|---|---|
| `PTS_Tuyen_sinh` | Danh mục năm và phương thức bổ sung. Mỗi năm có ba tệp đăng ký, kết quả xét tuyển và xác nhận nhập học. Mã `QA-THPT` và `DTU-HOCBA` dùng thang 30. Mã `DTU-SAT` lưu điểm SAT quốc tế trực tiếp theo thang 400–1600. |
| `PDT_Dao_tao` | Khoa, ngành, CTĐT, học phần, học kỳ và khung. Hồ sơ sinh viên và lớp sinh hoạt dùng cùng khóa tuyển sinh. Mỗi học kỳ có tệp lớp học phần, giảng viên, danh sách lớp và điểm từng môn. |
| `PNS_Nhan_su` | Hồ sơ cán bộ, nhân viên và giảng viên, bảng phân công vào `PDT`, `PNS`, `PTS`, chức vụ và bằng cấp. |
| `Danh_muc_day_du` | Danh mục tham chiếu đầy đủ cho môi trường mới. Bao gồm mã `QA-CT…`, `QA-THPT`, học kỳ và mã chức vụ đang dùng. |
| `Doi_chieu` | Bảng điểm đã ghép tên sinh viên, môn, lớp, học kỳ và giảng viên. Có thêm khóa nối Tuyển sinh–Đào tạo, danh mục ngành–chương trình, danh mục nhân sự theo khoa và trích xuất lịch thi gốc. |

Các CSV có dòng tiêu đề, dấu phân cách dấu phẩy, mã hóa UTF-8 BOM và ngày ISO `YYYY-MM-DD`. Giữ trường mã ngành, mã chương trình và mã lớp ở kiểu văn bản khi mở bằng Excel. Bảng `Doi_chieu/Bang_diem_theo_danh_sach_lop.csv` dùng trực tiếp để lọc theo `class_code`, `cohort_code`, `course_code` hoặc `student_code`.

## Thứ tự nạp UniLake

1. Mở `Thu_tu_nap.csv` và chọn `dataset_code` tương ứng cho từng `import_type`. Các bước 1–11 đi theo phụ thuộc khóa. Chờ bước trước đồng bộ Gold xong rồi chạy bước cần tham chiếu. Với database cục bộ đã đối chiếu, dùng tệp danh mục `*_bo_sung.csv`. Với môi trường chưa có các mã tham chiếu, dùng nhóm `Danh_muc_day_du` thay cho các tệp `*_bo_sung.csv` tương ứng. Các tệp ở bước 0 dùng để xem và đối chiếu.
2. Nạp danh mục Tuyển sinh và Nhân sự, sau đó nạp Khoa → Ngành → Chương trình. Nạp thêm học phần, học kỳ và hồ sơ nhân sự. Nếu môi trường mới, bộ seed UniLake phải có sẵn ba mã hệ thống `PDT`, `PNS`, `PTS`.
3. Nạp các tệp Tuyển sinh theo thứ tự đăng ký → kết quả → xác nhận. Cả ba dataset phải cùng `source_system_id`. Tệp kết quả dùng `expected_revision=1`, tệp xác nhận dùng `expected_revision=2` cho lượt nạp mới. Khi hồ sơ đã được cập nhật, đối chiếu revision hiện tại trên chức năng xuất hồ sơ Tuyển sinh trước khi gửi tệp cập nhật.
4. Nạp khung chương trình, lớp sinh hoạt và sinh viên. Sau đó nạp lớp học phần → phân công giảng dạy và đăng ký → bảng điểm. `academic_enrollment_grade` dùng cặp `student_code` + `class_code` và cần bản ghi đăng ký tương ứng. Mỗi CSV nghiệp vụ chứa tối đa 36.000 dòng.

`academic_student` nhận hồ sơ sinh viên qua mã chương trình, năm và lớp sinh hoạt. Hai khóa nội bộ `applicant_id`, `admission_id` do backend quản lý. Dùng `Doi_chieu/Thi_sinh_nhap_hoc_va_sinh_vien.csv` để nối nghiệp vụ qua mã thí sinh, mã sinh viên và khóa xét tuyển tương ứng.

## Nguồn và quy ước

- Lịch thi dự kiến Duy Tân có sheet `DL`, tiêu đề ở dòng 5. Các cột `Mã môn`, `Môn thi` và `Khoa chủ trì` được trích xuất. Cột `Mã ngành` trong lịch chứa tiền tố như `HIS`, `ENG`, `CMU-SE`, được lưu dưới `source_subject_prefix`. Bản tổng hợp học phần ưu tiên tên xuất hiện nhiều nhất theo mã. Cột `source_row` trỏ về dòng trong file gốc. [Tệp lịch thi gốc](https://files01.duytan.edu.vn/svruploads/is-duytan/639306948498365970-lichthikthphki20262027tuan1920dukien.xlsx).
- Mã ngành, tên ngành và mã chuyên ngành dùng danh mục tuyển sinh và danh mục DB làm căn cứ. Cột `origin` trong bảng đối chiếu ghi nguồn theo chương trình. `faculty_code` giữ quan hệ quản lý của UniLake cho các ngành dùng lại. `host_units` ghi đơn vị trong lịch thi và có thể khác khoa quản lý. Các mã `DTU-…` mới là khóa dùng cho bộ dữ liệu mẫu. [Thông báo tuyển sinh chính quy DTU 2026](https://pdaotao.duytan.edu.vn/uploads/Mark/Thong%20bao%20tuyen%20sinh%20chinh%20quy%202026.pdf) · [Danh mục ngành nghề](https://duytan.edu.vn/tuyen-sinh/Page/EducationView.aspx).
- SAT quốc tế là một trong ba phương thức của kịch bản kiểm thử UniLake. Duy Tân công bố V-SAT là một phương thức riêng năm 2026 và có tài liệu đề cập cách sử dụng chứng chỉ SAT trong xét tuyển kết hợp hoặc cộng điểm. Chỉ tiêu, điểm và tỷ lệ phương thức trong gói được mô phỏng. [Thông tin tuyển sinh và số liệu các năm 2024–2025](https://files01.duytan.edu.vn/svruploads/ndcb-duytan/639150552429965286-thong-tin-tuyen-sinh-2026-1.pdf) · [Thang điểm College Board](https://satsuite.collegeboard.org/scores/what-scores-mean).
- Điểm tổng kết là `round(0.3 × giữa kỳ + 0.7 × cuối kỳ, 1)` theo quy ước UniLake, rồi đối chiếu bảng quy đổi điểm hệ 4 và điểm chữ. Bảng điểm HK1 2026–2027 nằm trong mốc mô phỏng cuối năm.

`Manifest.json` liệt kê số dòng, dung lượng và SHA-256 theo tệp. `Kiem_tra.json` ghi kết quả chạy bộ chuẩn hóa của backend, kiểm tra chuyển trạng thái tuyển sinh, đối chiếu độ dài cột PostgreSQL, khóa tham chiếu và điểm. Các bước kiểm tra dữ liệu thực hiện ngoài database đang chạy.
