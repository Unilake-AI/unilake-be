# Chạy UniLake AI local trên backend

## 1. Chuẩn bị dữ liệu và Docker

Dùng Docker Desktop với WSL 2 và driver NVIDIA hỗ trợ GPU. Từ thư mục backend, nếu đang dựng UniLake lần đầu, làm phần [cài đặt và khởi chạy](../../README.md#cài-đặt-và-khởi-chạy) để có PostgreSQL, MinIO, Redis và các worker. Nếu đã có stack đang chạy, dùng database và các volume hiện tại.

API hỏi nghiệp vụ đọc các bảng đã đồng bộ vào PostgreSQL từ dataset đang hoạt động. Kiểm tra `database_sync_status=SYNCED` trên job tương ứng trước khi đối chiếu kết quả. Xem [luồng Gold](../gold-pipeline.md#đồng-bộ-dữ-liệu-chi-tiết-vào-postgresql).

## 2. Khởi động Ollama và tải model

```powershell
docker compose --profile local-ai up -d ollama
docker compose --profile local-ai exec -T ollama ollama pull qwen2.5-coder:7b
docker compose --profile local-ai exec -T ollama ollama list
```

Model đã huấn luyện sẵn được lưu ở volume `ollama_models`. Ollama nhận kết nối từ mạng Docker của UniLake. [Ollama trong Docker](https://docs.ollama.com/docker) · [Qwen2.5-Coder 7B](https://ollama.com/library/qwen2.5-coder:7b).

## 3. Bật provider ở backend

Giữ cấu hình database, MinIO và xác thực đang dùng trong `.env`. Thêm hoặc cập nhật các biến sau.

```dotenv
LLM_PROVIDER=ollama
LLM_MODEL=qwen2.5-coder:7b
OLLAMA_BASE_URL=http://ollama:11434
LLM_TIMEOUT_SECONDS=30
NLQ_GRADE_REVIEW_RATE=4
NLQ_GRADE_REVIEW_MIN_COUNT=100
```

Nếu đang dùng database đã khởi tạo, chạy `make db-upgrade` để thêm các view và role đọc. Trên PowerShell có thể chạy migration qua container. Cấu hình `DB_READONLY_USER` phải trùng với tài khoản PostgreSQL đọc của backend.

```powershell
docker compose exec -T postgres sh -lc 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f /opt/migrations/upgrade.psql'
```

Áp dụng cấu hình cho service backend và kiểm tra health.

```powershell
docker compose --profile local-ai up -d --no-deps backend
Invoke-RestMethod 'http://localhost:8000/health'
```

Docker Compose trên máy không có GPU NVIDIA có thể dùng Ollama native cùng backend chạy trên host. Cài Ollama theo [hướng dẫn Windows](https://docs.ollama.com/windows), chạy `ollama pull qwen2.5-coder:7b`, đặt `OLLAMA_BASE_URL=http://127.0.0.1:11434` và cấu hình DB/MinIO trên host theo [README](../../README.md#phát-triển-be-ở-terminal-giữ-worker-và-hạ-tầng-trong-docker).

## 4. Kiểm tra vai trò và hỏi qua API

| Vai trò | Phạm vi câu hỏi |
|---|---|
| `HR_MANAGER`, `HR_STAFF` | Dataset Nhân sự đang hoạt động thuộc PNS |
| `ACADEMIC_MANAGER`, `ACADEMIC_STAFF` | Dataset Đào tạo đang hoạt động thuộc PDT |
| `ADMISSIONS_MANAGER`, `ADMISSIONS_STAFF` | Dataset Tuyển sinh đang hoạt động thuộc PTS |
| `VIEWER` | Dataset đang hoạt động của cả ba lĩnh vực, kể cả truy vấn nhiều lĩnh vực |

Role `STAFF` cần có phân công đang hiệu lực tại đúng phòng. Role `MANAGER` lấy phòng hoạt động tương ứng với vai trò. Nếu tài khoản có nhiều role phòng ban, phạm vi là hợp của các quyền hợp lệ. `ADMIN` và `DATA_ADMIN` chỉ hỏi được khi tài khoản có thêm role đọc NLQ được liệt kê. `domain` và `dataset_id` trên request dùng để thu hẹp phạm vi.

Dùng [Swagger của backend](http://localhost:8000/docs) để gọi `POST /api/v1/auth/login`, nhập access token ở **Authorize**, rồi gọi `GET /api/v1/manager/ai-capabilities`. `configured: true` cho biết provider và model đã được cấu hình. `domains` liệt kê phạm vi của tài khoản. Sau đó gọi `POST /api/v1/nlq/ask` với một trong hai body mẫu.

```json
{
  "question": "Khóa 2026 có bao nhiêu sinh viên theo từng ngành?"
}
```

```json
{
  "question": "Trong học kỳ 1 năm học 2026-2027, môn nào có điểm tổng kết trung bình thấp nhất?"
}
```

Đăng nhập `VIEWER` và bỏ trường `domain` để hỏi “Cho tôi ba số riêng gồm tổng số sinh viên, tổng số nguyện vọng xét tuyển và tổng số nhân viên”. Với tài khoản Nhân sự, câu hỏi “Trường có bao nhiêu sinh viên?” trả HTTP `403` ngay cả khi bỏ trường `domain`. Một `dataset_id` ngoài phạm vi trả `404` trước khi gọi model. `GET /api/v1/manager/query-history` trả lịch sử của chính tài khoản theo quyền hiện hành.

## 5. Đọc kết quả và xử lý lỗi

- Kết quả truy vấn trả `sql`, `rows` và `truncated`. Mỗi lần hỏi trả tối đa 200 dòng. Với tuyển sinh, số nguyện vọng và số thí sinh là hai chỉ số riêng vì một thí sinh có thể nộp nhiều nguyện vọng.
- Báo cáo điểm F dùng số lượt có điểm chữ làm mẫu số, trả `graded_count`, `failed_count`, `fail_rate_percent` và `needs_review`. Theo mặc định, học phần được đánh dấu từ 4% với tối thiểu 100 lượt có điểm chữ trong một dataset và học kỳ. Đây là ngưỡng thử nghiệm có thể cấu hình ở backend. Nhân sự phụ trách xem kết quả rồi quyết định xử lý.
- `403` cho biết câu hỏi cần dữ liệu ngoài quyền hiện tại. Với `422 NLQ_UNSUPPORTED`, kiểm tra câu hỏi có đủ kỳ học, năm tuyển sinh hoặc chỉ tiêu nghiệp vụ cần tra cứu.
- Khi SQL bị từ chối, backend có thể yêu cầu Ollama sửa một lần. Với lỗi tên cột, backend lấy tên cột lỗi và đọc danh sách cột thực tế của các view trong truy vấn bằng cùng quyền PostgreSQL. SQL sửa được kiểm tra lại theo quyền ban đầu. `422 INVALID_SQL` cho biết hệ thống chưa tạo được truy vấn hợp lệ cho câu hỏi đó.
- `503 NLQ_UNAVAILABLE` có thể xuất hiện nếu Ollama chưa sẵn sàng hoặc backend thiếu kết nối PostgreSQL chỉ đọc. Kiểm tra cấu hình model, migration và `DB_READONLY_USER`.

Ollama nhận câu hỏi và danh mục cột được phép của các schema `nlq_academic`, `nlq_admissions` và `nlq_hr`. Backend kiểm tra SQL rồi chạy `SELECT` trên PostgreSQL trong giao dịch chỉ đọc với role dành riêng cho các schema trong truy vấn. View lọc thêm theo dataset đã được cấp quyền. Câu hỏi theo nhóm, kỳ, điều kiện hoặc kết hợp các view có thể sinh SQL ngay khi hỏi. Báo cáo rà soát điểm F vẫn áp dụng ngưỡng nghiệp vụ cấu hình sẵn khi được yêu cầu.

Các chỉ tiêu dễ nhầm được mô tả trong ngữ cảnh theo từng phòng.

| Phòng | Cách hệ thống hiểu câu hỏi |
|---|---|
| Đào tạo | View `nlq_academic.course_grade_distribution` đếm từng ký hiệu điểm chữ từ dữ liệu được cấp quyền. Tỷ lệ lấy số lượt đạt ký hiệu hoặc nhóm ký hiệu được hỏi chia cho toàn bộ lượt có điểm chữ. Ngưỡng mẫu tối thiểu áp dụng cho mẫu số. Lớp sinh hoạt, lớp học phần và học phần có khóa nhóm riêng. |
| Tuyển sinh | Một dòng nguyện vọng và một thí sinh là hai đơn vị đếm. Tỷ lệ xác nhận nhập học mặc định tính trong nhóm trúng tuyển, theo đơn vị người hoặc nguyện vọng được hỏi. |
| Nhân sự | Số người theo phòng đếm nhân viên duy nhất. “Đang làm việc tại phòng” dựa trên trạng thái nhân viên và thời hạn phân công. “Phòng công tác chính” lọc riêng phân công chính. |

Với câu hỏi về tỷ lệ, backend yêu cầu truy vấn có phép tính tỷ lệ và đưa lỗi về Ollama để sửa nếu truy vấn chỉ đếm. Với tỷ lệ điểm chữ, backend cũng chặn mẫu SQL lọc riêng điểm đang tính trên toàn nhóm, vì mẫu số phải bao gồm các điểm chữ khác.

Khi hỏi tổng số người mới vào làm, số nguyện vọng hoặc số lượt đăng ký học phần trong cùng khoảng ngày của nhiều năm, Ollama chọn chỉ tiêu và loại so sánh. Backend gắn ngày đầu và ngày cuối riêng cho từng năm, rồi chạy truy vấn tham số hóa bằng quyền PostgreSQL và phạm vi dataset hiện có. Kết quả giữ cả kỳ có số lượng bằng 0. Chênh lệch theo năm chỉ xuất hiện khi có năm liền trước trong yêu cầu.

Với tỷ lệ điểm chữ theo học phần, có thể hỏi một kỳ hoặc so sánh hai kỳ. Câu “điểm A và B+” trả từng tỷ lệ riêng, còn “gộp điểm A hoặc B+” cộng số lượt của cả nhóm trước khi chia. Câu “phân bố điểm chữ” dùng các ký hiệu xuất hiện trong dữ liệu của học phần. Khi so sánh hai kỳ, PostgreSQL ghép theo mã học phần, áp cỡ mẫu ở cả hai kỳ và lấy tỷ lệ kỳ sau trừ kỳ trước. Một điểm được chọn có 0 lượt trong kỳ vẫn có tỷ lệ 0% nếu học phần có đủ lượt đã có điểm chữ. Xếp hạng dùng tỷ lệ hoặc chênh lệch chưa làm tròn. View tỷ lệ F cũ tiếp tục phục vụ các truy vấn và báo cáo hiện có.
