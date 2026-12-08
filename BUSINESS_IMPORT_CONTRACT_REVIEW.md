# Rà soát Import Contract theo Nghiệp vụ Thực tế — UniLake AI

Tài liệu này rà soát toàn bộ các **Import Contract** thuộc phạm vi đào tạo (và các quy tắc nền tảng liên quan) dựa trên **source code thực tế** của UniLake AI, đối chiếu giữa nhu cầu nghiệp vụ thực tế của cán bộ (Staff) với thiết kế `ImportContract`, Data Pipeline (Bronze/Silver/Quality Policy), Backend (Gold Sync & Validation) và Frontend (Contract Metadata & Mapping UI).

> [!IMPORTANT]
> **Nguyên tắc rà soát:**
> 1. Dữ liệu nguồn từ Staff chỉ cần cung cấp **khóa nghiệp vụ tự nhiên** và **thuộc tính nghiệp vụ thực sự cần thiết**, không ép khớp 1:1 với database schema.
> 2. **Không** yêu cầu Staff cung cấp internal ID (`*_id`), timestamps (`created_at`), hoặc metadata hệ thống (`revision`, `gold_record_identity`, v.v.).
> 3. **Không** coi việc thiếu *Business Optional Fields* là lỗi chất lượng dữ liệu.
> 4. Chỉ áp dụng giá trị mặc định khi **tạo mới** (nếu được phê duyệt); khi **cập nhật**, trường không được cung cấp **không được ghi đè** giá trị hiện có (`blank_update = "preserve"`).
> 5. **Không** tự ý xóa cột database hoặc migration; mọi đề xuất đều đánh giá tác động trước khi triển khai.

---

## 1. Hệ thống phân loại trường dữ liệu

| Nhóm phân loại | Ký hiệu | Định nghĩa & Quy tắc xử lý |
|---|---|---|
| **Business Required Fields** | `BIZ_REQ` | Trường bắt buộc về mặt nghiệp vụ để định danh bản ghi (Business Key / Composite Key) hoặc đảm bảo bản ghi có ý nghĩa khi tạo mới. Thiếu trường định danh chặn toàn bộ dòng/lô; thiếu trường tạo mới chỉ chặn khi **tạo mới** (`INSERT` hoặc `UPSERT` chưa có bản ghi đích), không ép buộc khi **cập nhật** (`UPDATE`). |
| **Business Optional Fields** | `BIZ_OPT` | Trường nghiệp vụ bổ sung. Staff có thể bỏ trống hoặc không có cột trong file nguồn. Thiếu trường này **không phải lỗi chất lượng dữ liệu**. Khi cập nhật, nếu bỏ trống thì giữ nguyên giá trị hiện tại. |
| **Derived Fields** | `DERIVED` | Trường có thể tự động suy diễn từ trường nghiệp vụ khác, từ bảng tham chiếu, hoặc từ cấu hình cố định của contract (ví dụ: `faculty_id` của `program` suy diễn từ `major_id -> major.faculty_id`; `registration_date` trong bảng điểm suy diễn từ `enrollment.enrollment_date`). |
| **System-managed Fields** | `SYS_MGD` | Surrogate PK (`*_id`), FK nội bộ sinh sau lookup, timestamps (`created_at`), audit/versioning (`revision`, `last_gold_job_id`), cột lịch sử (`major.department_id`) hoặc thuộc tính kỹ thuật cố định (`faculty_type = 'Faculty'`). Staff **không bao giờ** phải cung cấp. |

---

## 2. Phân biệt 3 khái niệm trạng thái trong Đào tạo & Tuyển sinh

Trong nghiệp vụ thực tế tại trường đại học, cần tách bạch rõ 3 khái niệm trạng thái đang dễ bị gộp chung dưới nhãn `"Trạng thái"` hoặc `"Trạng thái đào tạo"`:

| Khái niệm | Bảng / Trường DB | Ý nghĩa nghiệp vụ | Giá trị hợp lệ | Khi nào thay đổi? |
|---|---|---|---|---|
| **1. Trạng thái tồn tại của ngành** | `app.major.status` | Ngành đào tạo còn tồn tại trong danh mục quản lý của trường hay đang dự thảo / đã giải thể (ngừng vĩnh viễn). | `DRAFT`, `ACTIVE`, `RETIRED` | Chỉ đổi khi mở ngành mới hoặc có quyết định giải thể/đóng mã ngành. Một ngành `ACTIVE` vẫn có thể **không tuyển sinh** trong một năm nhất định. |
| **2. Tình trạng tuyển sinh theo năm** | `app.admission_year.status` (và chỉ tiêu/đợt tuyển sinh theo năm) | Đợt/năm tuyển sinh đang chuẩn bị (`UPCOMING`), đang mở nhận hồ sơ (`OPEN`), hay đã đóng (`CLOSED`). | `UPCOMING`, `OPEN`, `CLOSED` | Thay đổi theo chu kỳ tuyển sinh từng năm học. Không phản ánh việc ngành hay chương trình đào tạo bị xóa bỏ. |
| **3. Trạng thái chương trình đào tạo** | `app.program.status` & `app.curriculum.status` | Chương trình đào tạo (CTĐT) hoặc phiên bản khung CTĐT đang được áp dụng (`ACTIVE`), đang soạn thảo (`DRAFT`), hay đã ngừng áp dụng cho khóa mới (`RETIRED`). | `DRAFT`, `ACTIVE`, `RETIRED` | Một ngành `ACTIVE` có thể có nhiều CTĐT/phiên bản khung: phiên bản cũ chuyển `RETIRED` (chỉ còn khóa cũ học tiếp) khi ban hành phiên bản mới `ACTIVE`. |

> [!WARNING]
> **Vấn đề hiện tại trong source code (`app/modules/ingestion/business_imports.py#L515`):**
> Trường `status` của `academic_major` đang dùng alias `"Trạng thái đào tạo"`. Tên gọi này dễ khiến Staff nhầm với *Tình trạng tuyển sinh theo năm* hoặc *Trạng thái chương trình đào tạo*. Đề xuất đổi nhãn alias hiển thị thành `"Trạng thái ngành"` (giữ alias cũ để tương thích ngược) và bổ sung đầy đủ `values` tiếng Việt (`dự thảo` → `DRAFT`, `đang hoạt động` → `ACTIVE`, `ngừng hoạt động` → `RETIRED`).

---

## 3. Rà soát chi tiết Import Contract theo từng Dataset

> **Lưu ý về trạng thái hiện tại trong code:**
> - `ImportContract` (`app/modules/ingestion/business_imports.py`) hiện chưa tách rạch ròi giữa *Khóa định danh* và *Trường bắt buộc khi tạo mới* — mọi trường trong `contract.anchors` đều bị `mapping_engine.py#L183-L193` bắt buộc có cột ở bước upload/intake (kể cả khi `write_mode = "UPDATE"`), và bị `normalize_row()` (`business_imports.py#L1057-L1063`) bắt buộc có giá trị ở mọi dòng.
> - `business_import_repo.py#L1188-L1197` đã xử lý đúng nguyên tắc **không ghi đè khi cập nhật**: lọc `if v is not None`, chỉ `UPDATE` các cột thay đổi (`v != op.target[n]`).
> - Riêng luồng xem trước **Academic Workbook** (`app/modules/ingestion/services/academic_workbook.py#L46-L56` và `academic_catalog.py#L91-L93`) hiện **đang yêu cầu internal ID** (`faculty_id`, `major_id`, `program_id`, `admission_year_id`, `course_id`, `semester_id`, `student_id`, `class_id`) để nhận diện sheet và khớp tham chiếu.

---

### 3.1. Khoa (`academic_faculty` → `app.faculty`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_faculty` | `faculty_code` | `anchors` (Bắt buộc mọi lúc) | `BIZ_REQ` (Key) | Mã định danh duy nhất của Khoa trong toàn trường; không được trùng mã đơn vị hệ thống (`PDT`, `PNS`, `PTS`). | Không | Bắt buộc có & duy nhất; cấm `PDT`/`PNS`/`PTS`. | Dùng để tra cứu bản ghi; không đổi khóa. | Không đổi. |
| `academic_faculty` | `faculty_name` | `required_on_intake` | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Tên gọi chính thức của Khoa để hiển thị báo cáo và đối chiếu. | Không | Bắt buộc có (`NOT NULL`, không default). | Tùy chọn; nếu bỏ trống giữ nguyên tên cũ. | **BE/Pipeline:** Chuyển kiểm tra bắt buộc từ `required_on_intake` sang `write_requirements` / `validate()` theo mode Create. **FE:** Đánh dấu bắt buộc khi tạo mới. |
| `academic_faculty` | `faculty_type` | `required_on_intake` + `fixed_values=('Faculty',)` | `SYS_MGD` (hoặc `DERIVED`) | Hợp đồng `academic_faculty` chỉ quản lý đơn vị loại `Faculty`. Bắt Staff nhập cột "Loại đơn vị" chỉ để điền chữ `Khoa` là thừa. | `'Faculty'` | Hệ thống tự gán `'Faculty'` khi vắng mặt; nếu Staff có cung cấp thì phải khớp `'Faculty'`. | Không thay đổi (`CHECK faculty_type = 'Faculty'`). | **BE (`business_imports.py#L503`):** Bỏ `faculty_type` khỏi `required_on_intake`. **FE:** Ẩn khỏi danh sách cột bắt buộc khi map. |
| `academic_faculty` | `status` | Optional (`VALUE_ALIASES['status']`) | `BIZ_OPT` | Trạng thái tồn tại của Khoa (`DRAFT`/`ACTIVE`/`RETIRED`). Khoa mới đưa vào danh mục mặc định đang hoạt động. | `'ACTIVE'` (DB `server_default`) | Cho phép thiếu; nếu thiếu DB tự gán `'ACTIVE'`. | Tùy chọn; bỏ trống giữ nguyên trạng thái cũ. Chặn chuyển `DRAFT`/`RETIRED` nếu còn `major` phụ thuộc. | **BE:** Bổ sung alias tiếng Việt (`dự thảo`, `đang hoạt động`, `ngừng hoạt động`) vào `ImportField.values`. **Pipeline:** Không báo lỗi thiếu. |
| `academic_faculty` | `faculty_id`, `created_at` | Không có trong contract (trừ `academic_catalog.py` yêu cầu `faculty_id`) | `SYS_MGD` | Surrogate PK và timestamp tạo bản ghi do PostgreSQL quản lý. | Tự sinh | Tự sinh bởi DB. | Không cập nhật. | **BE (`academic_catalog.py`):** Loại bỏ yêu cầu `faculty_id` trong Excel workbook preview. |

---

### 3.2. Ngành đào tạo (`academic_major` → `app.major`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_major` | `major_code` | `anchors` (Bắt buộc mọi lúc) | `BIZ_REQ` (Key) | Mã ngành đào tạo duy nhất (ví dụ mã ngành tuyển sinh/đào tạo) dùng làm khóa nghiệp vụ chính. | Không | Bắt buộc có & duy nhất. | Dùng để định danh bản ghi cần cập nhật. | Không đổi. |
| `academic_major` | `major_name` | Optional trên intake; bắt buộc ở DB (`NOT NULL`) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Tên ngành đào tạo là thuộc tính nghiệp vụ cốt lõi không thể thiếu khi mở ngành mới. | Không | Bắt buộc có (`NOT NULL`, không default). | Tùy chọn; bỏ trống giữ nguyên tên ngành hiện tại. | **BE/Pipeline:** Bổ sung kiểm tra `major_name` khi tạo mới tại `missing_create_values()` (hoặc intake theo mode); không chặn ở `UPDATE`. **FE:** Hiển thị bắt buộc khi tạo mới. |
| `academic_major` | `faculty_code` | `required_on_intake` + bắt buộc lúc tạo ở `validate()` | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Mọi ngành đào tạo mới phải thuộc một Khoa quản lý đang `ACTIVE` (`faculty_id`). Tuy nhiên khi cập nhật tên/trạng thái ngành, Staff không nhất thiết phải nạp lại mã khoa. | Không | Bắt buộc có và phải map tới `faculty` có `status = 'ACTIVE'`. | Tùy chọn; nếu cung cấp thì kiểm tra `faculty` `ACTIVE` và cập nhật `faculty_id`; nếu bỏ trống giữ nguyên khoa hiện tại. | **BE (`business_imports.py#L521`):** Bỏ `faculty_code` khỏi `required_on_intake` (vì `business_import_repo.py#L1050-1051` đã kiểm tra bắt buộc khi `op.target is None`). **FE:** Cho phép cập nhật ngành không cần cột Khoa. |
| `academic_major` | `status` | Optional (`VALUE_ALIASES['status']`) | `BIZ_OPT` | Trạng thái tồn tại của ngành (`DRAFT`/`ACTIVE`/`RETIRED`). Trong thực tế, file danh mục ngành thường chỉ có Mã ngành, Tên ngành, Khoa. Không bắt buộc Staff nhập trạng thái. | `'ACTIVE'` (DB `server_default` — **chỉ áp dụng khi tạo mới nếu được phê duyệt**) | Cho phép thiếu; nếu không cung cấp, áp dụng `'ACTIVE'` khi tạo mới (theo DB `server_default` hiện có). | **Không ghi đè** giá trị hiện có nếu file nguồn bỏ trống hoặc không có cột. | **BE:** Đổi nhãn hiển thị thành `"Trạng thái ngành"` (giữ `"Trạng thái đào tạo"` làm alias), thêm `values` tiếng Việt. **Pipeline:** Không coi thiếu `status` là lỗi chất lượng. |
| `academic_major` | `major_id`, `faculty_id`, `department_id` | Không có trong contract (`academic_catalog.py` yêu cầu `major_id`) | `SYS_MGD` | `major_id` là PK tự sinh; `faculty_id` suy diễn từ `faculty_code`; `department_id` là cột liên kết phòng ban lịch sử đã `DROP NOT NULL`. | Tự sinh / NULL | `faculty_id` phân giải từ `faculty_code`; `department_id` để `NULL`. | Không cho phép nhập trực tiếp. | **BE (`academic_catalog.py`):** Bỏ yêu cầu `major_id` trong workbook preview. |

---

### 3.3. Chương trình đào tạo (`academic_program`, `academic_curriculum_catalog`, `academic_curriculum`)

Trong UniLake AI, nghiệp vụ "Chương trình đào tạo" gồm 3 contract:
1. `academic_program` → `app.program` (Thông tin chung CTĐT theo Ngành và Bậc đào tạo)
2. `academic_curriculum_catalog` → `app.curriculum` (Header Khung CTĐT theo phiên bản)
3. `academic_curriculum` → `app.curriculum` + `app.curriculum_course` (Khung CTĐT kèm chi tiết học phần)

#### A. `academic_program` (`app.program`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_program` | `program_code` | `anchors` | `BIZ_REQ` (Key) | Mã CTĐT duy nhất trong toàn hệ thống (`UQ program_code`). | Không | Bắt buộc có & duy nhất. | Dùng để tra cứu bản ghi (`natural = ("program_code",)`). | **BE:** Giữ `program_code` là anchor duy nhất. |
| `academic_program` | `program_name` | `anchors` (Bắt buộc mọi lúc) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Tên CTĐT cần thiết khi tạo mới, nhưng không nên bắt buộc khi chỉ cập nhật học phí/thời lượng/trạng thái. | Không | Bắt buộc có (`NOT NULL`). | Tùy chọn; bỏ trống giữ nguyên tên cũ. | **BE:** Rút khỏi `anchors`, kiểm tra khi tạo mới. **Pipeline/FE:** Bớt cột bắt buộc khi `UPDATE`. |
| `academic_program` | `major_code` | `anchors` (Bắt buộc mọi lúc) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | CTĐT phải gắn với một Ngành đào tạo (`major_id NOT NULL`). | Không | Bắt buộc có và tồn tại trong `app.major`. | Tùy chọn; bỏ trống giữ nguyên ngành cũ. | **BE:** Rút khỏi `anchors`, kiểm tra khi tạo mới. |
| `academic_program` | `degree_level` | `anchors` (Bắt buộc mọi lúc) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Bậc đào tạo (`Bachelor`/`Engineer`/`Master`) là thuộc tính phân loại bắt buộc của CTĐT khi mở mới. | Không | Bắt buộc có (`NOT NULL`). | Tùy chọn; bỏ trống giữ nguyên bậc cũ. | **BE:** Rút khỏi `anchors`, kiểm tra khi tạo mới. |
| `academic_program` | `faculty_code` | Optional (chỉ dùng đối chiếu chéo) | `DERIVED` (từ `major_code`) / `BIZ_OPT` | `app.program` không lưu `faculty_id`; Khoa quản lý được suy diễn từ `major_id -> major.faculty_id`. | Suy diễn từ Ngành | Không bắt buộc; nếu cung cấp thì đối chiếu khớp Khoa của Ngành (`IMPORT_PROGRAM_FACULTY_MISMATCH`). | Không lưu xuống DB; nếu cung cấp vẫn đối chiếu chéo. | Không đổi (giữ tùy chọn đối chiếu). |
| `academic_program` | `duration_years`, `tuition_fee_per_credit` | Optional | `BIZ_OPT` | Thông tin thời lượng đào tạo và học phí/tín chỉ có thể bổ sung sau khi ban hành CTĐT. | `NULL` | Cho phép thiếu (`NULL`). | Tùy chọn; bỏ trống giữ nguyên giá trị cũ. | Không đổi. |
| `academic_program` | `status` | Optional | `BIZ_OPT` | Trạng thái CTĐT (`ACTIVE`/`RETIRED`...). | `'ACTIVE'` (DB `server_default`) | Cho phép thiếu; mặc định `'ACTIVE'` khi tạo mới. | Tùy chọn; bỏ trống giữ nguyên. | **BE:** Bổ sung `values` tiếng Việt cho `status`. |
| `academic_program` | `program_id`, `major_id` | Không có trong contract (`academic_catalog.py` yêu cầu `program_id`) | `SYS_MGD` | Surrogate PK và FK nội bộ. | Tự sinh | Tự sinh / phân giải từ `major_code`. | Không cho phép nhập trực tiếp. | **BE (`academic_catalog.py`):** Bỏ yêu cầu `program_id`. |

#### B. `academic_curriculum_catalog` & `academic_curriculum` (`app.curriculum`, `app.curriculum_course`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_curriculum*` | `program_code`, `version` | `anchors` | `BIZ_REQ` (Key) | Cặp `(program_id, version)` là khóa tự nhiên duy nhất của một phiên bản khung CTĐT (`uq_curriculum_version`). | Không | Bắt buộc có; `program_code` phải tồn tại. | Dùng để định danh header `curriculum`. | Không đổi (với `academic_curriculum_catalog` rút `curriculum_code`, `curriculum_name` khỏi `anchors`). |
| `academic_curriculum*` | `curriculum_code`, `curriculum_name` | `anchors` ở `catalog`; Optional trên intake ở `curriculum` | `BIZ_REQ` (On Create Header) / `BIZ_OPT` (On Update) | Cần mã và tên khung để hiển thị khi tạo phiên bản khung mới, nhưng khi cập nhật chi tiết môn học hoặc trạng thái khung thì không cần ép nhập lại. (Có thể cân nhắc suy diễn `curriculum_code` từ `program_code + version` nếu chưa có). | Không (hiện tại `NOT NULL`) | Bắt buộc có khi tạo mới header `curriculum`. | Tùy chọn; nếu cung cấp trong cùng lô `academic_curriculum` phải nhất quán giữa các dòng. | **BE:** Rút `curriculum_code`, `curriculum_name` khỏi `anchors` của `academic_curriculum_catalog`. |
| `academic_curriculum*` | `effective_from`, `effective_to`, `status` | Optional | `BIZ_OPT` | Thời gian hiệu lực và trạng thái khung CTĐT (`DRAFT`/`ACTIVE`/`RETIRED`). | `status`: `'ACTIVE'` (DB `server_default`); ngày hiệu lực: `NULL` | Cho phép thiếu; kiểm tra `effective_from <= effective_to` nếu có cả hai. | Tùy chọn; bỏ trống giữ nguyên. | **BE:** Bổ sung `values` tiếng Việt cho `status`. |
| `academic_curriculum` | `course_code` | `anchors` | `BIZ_REQ` (Key chi tiết) | Xác định học phần thuộc khung CTĐT (`uq_curriculum_course(curriculum_id, course_id)`). | Không | Bắt buộc có và tồn tại trong `app.course`. | Dùng cùng `(program_code, version)` để cập nhật dòng chi tiết. | Không đổi. |
| `academic_curriculum` | `semester_no`, `course_type`, `prerequisite_course_code` | Optional | `BIZ_OPT` | Học kỳ dự kiến, loại học phần (Đại cương/Cơ sở/Chuyên ngành...), môn tiên quyết có thể chưa chốt ở bản nháp hoặc không áp dụng cho mọi môn. | `NULL` | Cho phép thiếu; `semester_no >= 1` nếu có; `prerequisite_course_code` phải tồn tại nếu có. | Tùy chọn; bỏ trống giữ nguyên. | Không đổi. |
| `academic_curriculum` | `is_required` | Optional | `BIZ_OPT` | Phân biệt học phần bắt buộc hay tự chọn. | `TRUE` (DB `server_default`) | Cho phép thiếu; mặc định `TRUE`. | Tùy chọn; bỏ trống giữ nguyên. | Không đổi. |
| `academic_curriculum*` | `curriculum_id`, `curriculum_course_id`, `program_id`, `course_id`, `prerequisite_course_id` | Không có trong contract | `SYS_MGD` | Surrogate PK và FK nội bộ. | Tự sinh | Phân giải qua code nghiệp vụ. | Không cho phép nhập trực tiếp. | Không đổi. |

---

### 3.4. Học phần (`academic_course` → `app.course`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_course` | `course_code` | `anchors` | `BIZ_REQ` (Key) | Mã học phần duy nhất dùng xuyên suốt khung CTĐT, mở lớp học phần và bảng điểm. | Không | Bắt buộc có & duy nhất. | Dùng để tra cứu bản ghi. | Không đổi. |
| `academic_course` | `course_name` | Optional trên intake; bắt buộc ở DB (`NOT NULL`) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Tên học phần bắt buộc để nhận diện môn học khi tạo mới. | Không | Bắt buộc có (`NOT NULL`). | Tùy chọn; bỏ trống giữ nguyên tên cũ. | **BE/Pipeline:** Kiểm tra khi tạo mới; không bắt buộc khi `UPDATE`. |
| `academic_course` | `credit_hours` | Optional trên intake; bắt buộc ở DB (`NOT NULL`) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Số tín chỉ là cơ sở tính khối lượng học tập, học phí và xét tốt nghiệp. | Không | Bắt buộc có (`NOT NULL`, số nguyên). Đề xuất validate `>= 0` hoặc `> 0` theo quy chế. | Tùy chọn; bỏ trống giữ nguyên. | **BE/Pipeline:** Kiểm tra khi tạo mới; không bắt buộc khi `UPDATE`. |
| `academic_course` | `status` | Optional (`validation_values` có tiếng Việt) | `BIZ_OPT` | Trạng thái sử dụng học phần (`DRAFT`/`ACTIVE`/`RETIRED`). | `'ACTIVE'` (DB `server_default`) | Cho phép thiếu; mặc định `'ACTIVE'`. | Tùy chọn; bỏ trống giữ nguyên; pilot `publication_safety` chặn chuyển `RETIRED` nếu có lớp/khung đang dùng. | Không đổi (đã chuẩn). |
| `academic_course` | `course_id` | Không có trong contract (`academic_catalog.py` yêu cầu `course_id`) | `SYS_MGD` | Surrogate PK tự tăng. | Tự sinh | Tự sinh bởi DB. | Không cho phép nhập. | **BE (`academic_catalog.py`):** Bỏ yêu cầu `course_id`. |

---

### 3.5. Sinh viên (`academic_student` → `app.student`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_student` | `student_code` | `anchors` | `BIZ_REQ` (Key) | Mã sinh viên (MSSV) duy nhất trong toàn trường. | Không | Bắt buộc có & duy nhất. | Dùng để tra cứu bản ghi sinh viên. | Không đổi. |
| `academic_student` | `full_name` | Optional trên intake; bắt buộc ở DB (`NOT NULL`) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Họ và tên sinh viên bắt buộc khi lập hồ sơ mới. | Không | Bắt buộc có (`NOT NULL`). | Tùy chọn; bỏ trống giữ nguyên. | **BE/Pipeline:** Kiểm tra khi tạo mới. |
| `academic_student` | `program_code`, `year_label` | `anchors` (Bắt buộc mọi lúc) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) (hoặc `DERIVED` nếu có `cohort_code`) | Xác định sinh viên học CTĐT nào và thuộc khóa tuyển sinh nào. Nếu đã gắn `cohort_code`, thực tế có thể suy diễn `program_code` và `year_label` từ `cohort_class`. | Không | Bắt buộc có (trừ khi suy diễn từ `cohort_code`). | Tùy chọn; nếu cung cấp mà SV đã có `admission_id` thì chặn đổi (`IMPORT_STUDENT_REFERENCE_CHANGE`). | **BE:** Rút `program_code`, `year_label` khỏi `anchors` để cho phép `UPDATE` chỉ bằng `student_code` (ví dụ cập nhật `cohort_code` hoặc `student_status`). |
| `academic_student` | `cohort_code` | Optional | `BIZ_OPT` | Lớp sinh hoạt có thể phân bổ sau khi nhập học hoặc thay đổi khi sinh viên chuyển lớp. | `NULL` | Cho phép thiếu; nếu có phải khớp `(program_id, admission_year_id)` của sinh viên. | Tùy chọn; bỏ trống giữ nguyên lớp sinh hoạt cũ. | Không đổi. |
| `academic_student` | `date_of_birth`, `gender` | Optional | `BIZ_OPT` | Thông tin nhân thân bổ sung; thiếu không làm hỏng hồ sơ học vụ. | `NULL` | Cho phép thiếu. | Tùy chọn; bỏ trống giữ nguyên. | Không đổi. |
| `academic_student` | `student_status` | Optional trên intake; bắt buộc ở DB (`NOT NULL`, **không có default**) | `BIZ_REQ` (On Create) hoặc `BIZ_OPT` nếu duyệt default `'Active'` | Trạng thái học vụ (`Active`/`Graduated`/`Suspended`/`Dropped`). | Đề xuất `'Active'` khi tạo mới nếu được phê duyệt (hiện tại DB chưa có default) | Hiện tại: bắt buộc khi tạo mới. Nếu được phê duyệt default `'Active'`: cho phép thiếu khi tạo mới. | Tùy chọn; bỏ trống giữ nguyên trạng thái học vụ hiện tại. | **BE (`business_import_repo.py`):** Nếu duyệt default `'Active'` khi tạo mới, gán mặc định ở planner khi `op.target is None`; không cần sửa migration nếu gán ở tầng app, hoặc thêm `DEFAULT 'Active'` nếu muốn đồng bộ DB. |
| `academic_student` | `student_id`, `cohort_class_id`, `program_id`, `admission_year_id`, `applicant_id`, `admission_id`, `created_at` | Không có trong contract (`academic_workbook.py` yêu cầu `student_id`, `program_id`, `admission_year_id`) | `SYS_MGD` | Surrogate PK, FK nội bộ, liên kết tuyển sinh và timestamp. | Tự sinh | Tự sinh / phân giải tự động. | Không cho phép nhập trực tiếp. | **BE (`academic_workbook.py#L47-L50`):** Chuyển signature nhận diện sheet sang business keys (`student_code`, `program_code`, `year_label`). |

---

### 3.6. Lớp sinh hoạt (`academic_cohort_class` → `app.cohort_class`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_cohort_class` | `cohort_code` | `anchors` | `BIZ_REQ` (Key) | Mã lớp sinh hoạt duy nhất. | Không | Bắt buộc có & duy nhất. | Dùng để tra cứu lớp sinh hoạt. | Không đổi. |
| `academic_cohort_class` | `cohort_name` | `anchors` (Bắt buộc mọi lúc) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Tên lớp sinh hoạt bắt buộc khi mở lớp mới. | Không | Bắt buộc có (`NOT NULL`). | Tùy chọn; bỏ trống giữ nguyên. | **BE:** Rút khỏi `anchors`, kiểm tra khi tạo mới. |
| `academic_cohort_class` | `program_code`, `year_label` | `anchors` (Bắt buộc mọi lúc) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Gắn lớp sinh hoạt vào đúng CTĐT và Khóa tuyển sinh (làm scope ràng buộc cho `student`). | Không | Bắt buộc có và tồn tại trong DB. | Tùy chọn; nếu đổi khi đã có `student` thuộc lớp sẽ vi phạm FK ghép `fk_student_cohort_class_scope`. | **BE:** Rút khỏi `anchors`, kiểm tra khi tạo mới. |
| `academic_cohort_class` | `advisor_employee_code` | Optional | `BIZ_OPT` | Giảng viên cố vấn học tập có thể phân công sau khi mở lớp. | `NULL` | Cho phép thiếu; nếu có phải là `employee` đã có hồ sơ `lecturer`. | Tùy chọn; bỏ trống giữ nguyên cố vấn cũ. | Không đổi. |
| `academic_cohort_class` | `status` | Optional (có `values` Anh/Việt) | `BIZ_OPT` | Trạng thái lớp sinh hoạt (`DRAFT`/`ACTIVE`/`RETIRED`). | `'ACTIVE'` (DB `server_default`) | Cho phép thiếu; mặc định `'ACTIVE'`. | Tùy chọn; bỏ trống giữ nguyên. | Không đổi. |
| `academic_cohort_class` | `cohort_class_id`, `program_id`, `admission_year_id`, `advisor_lecturer_id` | Không có trong contract | `SYS_MGD` | Surrogate PK và FK nội bộ. | Tự sinh | Phân giải tự động. | Không cho phép nhập trực tiếp. | Không đổi. |

---

### 3.7. Lớp học phần (`academic_class` → `app.class`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_class` | `class_code` | `anchors` | `BIZ_REQ` (Key) | Mã lớp học phần duy nhất (ví dụ `CS101-2026HK1-01`). | Không | Bắt buộc có & duy nhất. | Dùng để tra cứu lớp học phần. | Không đổi. |
| `academic_class` | `course_code`, `semester_code` | `anchors` (Bắt buộc mọi lúc) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Lớp học phần mở cho học phần nào và trong học kỳ nào. Khi đã tạo lớp, không được đổi học phần/học kỳ (`IMPORT_CLASS_REFERENCE_CHANGE`). | Không | Bắt buộc có và tồn tại trong `course`, `semester`. | Tùy chọn (nếu chỉ cập nhật phòng học, sĩ số, trạng thái lớp); nếu cung cấp phải khớp bản ghi cũ. | **BE:** Rút khỏi `anchors`; tại `validate_academic_row` chỉ kiểm tra mismatch nếu Staff có truyền `course_code`/`semester_code`. |
| `academic_class` | `max_capacity`, `room` | Optional | `BIZ_OPT` | Sĩ số tối đa (`1–200`) và phòng học thường được sắp xếp sau hoặc điều chỉnh riêng. | `NULL` | Cho phép thiếu. | Tùy chọn; bỏ trống giữ nguyên. | Không đổi. |
| `academic_class` | `class_status` | Optional trên intake; bắt buộc ở DB (`NOT NULL`, **không có default**) | `BIZ_REQ` (On Create) hoặc `BIZ_OPT` nếu duyệt default `'Open'` | Trạng thái mở lớp (`Open`/`InProgress`/`Completed`/`Cancelled`). | Đề xuất `'Open'` khi tạo mới nếu được phê duyệt (hiện tại DB chưa có default) | Hiện tại: bắt buộc khi tạo mới. Nếu duyệt default `'Open'`: cho phép thiếu khi tạo mới. | Tùy chọn; bỏ trống giữ nguyên trạng thái lớp cũ. | **BE:** Nếu duyệt default `'Open'`, gán khi `op.target is None`. |
| `academic_class` | `class_id`, `course_id`, `semester_id` | Không có trong contract (`academic_workbook.py` yêu cầu cả 3) | `SYS_MGD` | Surrogate PK và FK nội bộ. | Tự sinh | Phân giải tự động. | Không cho phép nhập. | **BE (`academic_workbook.py#L51`):** Dùng `(class_code, course_code, semester_code)` thay vì `*_id`. |

---

### 3.8. Đăng ký học phần (`academic_enrollment` → `app.enrollment`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_enrollment` | `student_code`, `class_code` | `anchors` | `BIZ_REQ` (Key) | Khóa ghép tự nhiên `(student_id, class_id)` xác định một lượt đăng ký của sinh viên vào lớp học phần (`uq_enrollment`). | Không | Bắt buộc có và tồn tại trong `student`, `class`. | Dùng để tra cứu lượt đăng ký cần cập nhật (ví dụ rút môn/hoàn thành). | Không đổi. |
| `academic_enrollment` | `enrollment_date` | Optional trên intake; bắt buộc ở DB (`NOT NULL`, **không có default**) | `BIZ_REQ` (On Create) / `BIZ_OPT` (On Update) | Ngày đăng ký học phần dùng để đối chiếu hạn đăng ký (`<= semester.end_date`). | Không (hoặc ngày hiện tại nếu được phê duyệt) | Bắt buộc có (`NOT NULL`) và `<= semester.end_date`. | Tùy chọn; bỏ trống giữ nguyên ngày đăng ký gốc. | **BE/Pipeline:** Kiểm tra bắt buộc khi tạo mới. |
| `academic_enrollment` | `enrollment_status` | Optional trên intake; bắt buộc ở DB (`NOT NULL`, **không có default**) | `BIZ_REQ` (On Create) hoặc `BIZ_OPT` nếu duyệt default `'Registered'` | Trạng thái đăng ký (`Registered`/`Withdrawn`/`Completed`). | Đề xuất `'Registered'` khi tạo mới nếu được phê duyệt | Hiện tại: bắt buộc khi tạo mới. Nếu duyệt default `'Registered'`: cho phép thiếu khi tạo mới. | Tùy chọn; bỏ trống giữ nguyên. | **BE:** Tách biệt rõ `enrollment_status` của Academic (`Registered/Withdrawn/Completed`) với `VALUE_ALIASES['enrollment_status']` của Admissions (`PENDING/CONFIRMED/DECLINED/WITHDRAWN`). |
| `academic_enrollment` | `enrollment_id`, `student_id`, `class_id`, `created_at` | Không có trong contract (`academic_workbook.py` yêu cầu `student_id`, `class_id`) | `SYS_MGD` | Surrogate PK, FK nội bộ và timestamp. | Tự sinh | Tự sinh / phân giải tự động. | Không cho phép nhập. | **BE (`academic_workbook.py#L52-L55`):** Dùng `(student_code, class_code)` thay vì `*_id`. |

---

### 3.9. Kết quả học tập (`academic_enrollment_grade` → `app.enrollment_grade`)

| Dataset | Tên trường | Phân loại hiện tại | Phân loại đề xuất | Lý do nghiệp vụ | Giá trị mặc định | Quy tắc khi tạo mới | Quy tắc khi cập nhật | Tác động (Pipeline / BE / FE) |
|---|---|---|---|---|---|---|---|---|
| `academic_enrollment_grade` | `student_code`, `class_code` | `anchors` | `BIZ_REQ` (Key) | Xác định bản ghi `enrollment` đã tồn tại để gắn bảng điểm (`enrollment_id` duy nhất). | Không | Bắt buộc có và bản ghi `enrollment` tương ứng phải đã tồn tại. | Dùng để tra cứu bản ghi điểm cần cập nhật. | Không đổi. |
| `academic_enrollment_grade` | `midterm_score`, `final_score`, `total_score` | Optional (ít nhất 1 trường điểm phải có giá trị) | `BIZ_OPT` (với ràng buộc ít nhất 1 điểm trên dòng) | Điểm thành phần và điểm tổng kết hệ 10 (`0–10`). Thực tế giảng viên có thể nhập điểm giữa kỳ trước, cuối kỳ/tổng kết sau. | `NULL` | Cho phép thiếu từng cột; toàn dòng phải có ít nhất 1 trong 5 trường điểm (`IMPORT_GRADE_REQUIRED`). | Tùy chọn; bỏ trống giữ nguyên điểm cũ (chỉ cập nhật cột điểm được nhập). | Không đổi. |
| `academic_enrollment_grade` | `grade_value`, `letter_grade` | Optional | `BIZ_OPT` (hoặc `DERIVED` từ `total_score` nếu quy chế cố định) | Điểm hệ 4 (`0–4`) và điểm chữ (`A`, `B+`, `B`, `C+`, `C`, `D+`, `D`, `F`). Hiện tại hệ thống cho phép nhập trực tiếp thay vì tự quy đổi vì mỗi trường/học phần có thể có quy tắc làm tròn khác nhau. | `NULL` | Cho phép thiếu nếu đã có điểm số khác. | Tùy chọn; bỏ trống giữ nguyên. | Không đổi (nếu muốn tự suy diễn sau này cần cấu hình thang quy đổi theo quy chế). |
| `academic_enrollment_grade` | `registration_date` | Optional (đối chiếu khớp `enrollment.enrollment_date`) | `DERIVED` (hoặc `BIZ_OPT` chỉ để đối chiếu) | `enrollment_grade` liên kết 1-1 với `enrollment` vốn đã có `enrollment_date`. Staff không cần nhập lại ngày đăng ký vào file bảng điểm. | Suy diễn từ `enrollment.enrollment_date` | Không bắt buộc; nếu Staff có nhập thì đối chiếu khớp `enrollment.enrollment_date` (`IMPORT_GRADE_REGISTRATION_DATE_MISMATCH`). | Không bắt buộc. | **FE:** Đánh dấu là trường tùy chọn/đối chiếu, không khuyến khích Staff phải nhập tay. |
| `academic_enrollment_grade` | `enrollment_grade_id`, `enrollment_id` | Không có trong contract | `SYS_MGD` | Surrogate PK và FK tới `enrollment`. | Tự sinh | Tự sinh / phân giải từ `(student_code, class_code)`. | Không cho phép nhập. | Không đổi. |

---

## 4. Đề xuất thay đổi cần thiết dựa trên Source Code thực tế

Dựa trên quá trình rà soát, dưới đây là các thay đổi cụ thể cần thực hiện (ưu tiên từ ít rủi ro nhất đến thay đổi hành vi contract) kèm đánh giá tác động:

### 4.1. Chuẩn hóa phân biệt "Khóa định danh" vs "Bắt buộc khi tạo mới" (`app/modules/ingestion/business_imports.py`, `mapping_engine.py`, `write_requirements.py`)
1. **Thu gọn `anchors` về đúng Khóa nghiệp vụ tự nhiên (Business Key):**
   - `academic_program`: `("program_code",)` (rút `program_name`, `major_code`, `degree_level`).
   - `academic_cohort_class`: `("cohort_code",)` (rút `cohort_name`, `program_code`, `year_label`).
   - `academic_curriculum_catalog`: `("program_code", "version")` (rút `curriculum_code`, `curriculum_name`).
   - `academic_student`: `("student_code",)` (rút `program_code`, `year_label`).
   - `academic_class`: `("class_code",)` (rút `course_code`, `semester_code`).
   - **Lý do:** Giúp Staff có thể thực hiện `UPDATE` một phần (ví dụ: cập nhật `status`, `room`, `cohort_code`) chỉ bằng khóa nghiệp vụ mà không bị `mapping_engine.resolve()` chặn với lỗi `IMPORT_COLUMN_REQUIRED`.
   - **Tác động:**
     - *Data Pipeline:* `contract.describe()` thay đổi `identity_fields`, làm thay đổi `contract_fingerprint` — cần cập nhật `supported_contract_fingerprints()` hoặc phát hành revision mới cho mapping profile.
     - *Backend:* Bổ sung `required_on_create` (hoặc tận dụng `requires_value_on_create` trong `write_requirements.py` và `business_import_repo.py`) để vẫn chặn các trường `NOT NULL` không có default khi **tạo mới** (`INSERT` hoặc `UPSERT` chưa có bản ghi đích). Lưu ý xử lý `academic_class` trong `validate_academic_row` (`business_import_repo.py#L911-L922`): kiểm tra `op.values.get(column) is not None and op.values[column] != op.target[column]` để tránh `KeyError` khi cập nhật thiếu cột `course_code`/`semester_code`. Tương tự với `academic_student` (`#L933-L944`).
     - *Frontend:* Cập nhật UI hiển thị rõ 2 nhóm: *Khóa định danh (luôn bắt buộc)* và *Bắt buộc khi tạo mới*.

### 4.2. Sửa bất cập ở Khoa và Ngành (`app/modules/ingestion/business_imports.py`)
1. **`academic_faculty` (`#L503`):** Xóa `"faculty_type"` khỏi `required_on_intake=("faculty_name", "faculty_type")`. Vì `fixed_values=(("faculty_type", "Faculty"),)` đã tự động điền giá trị này khi thiếu cột.
2. **`academic_major` (`#L515`, `#L521`):**
   - Đổi alias ưu tiên của `status` từ `"Trạng thái đào tạo"` thành `"Trạng thái ngành"` (vẫn giữ `"Trạng thái đào tạo"` và `"Trạng thái"` làm alias phụ để tương thích file cũ).
   - Bổ sung `values` tiếng Việt cho `status` của `academic_faculty`, `academic_major`, `academic_program`, `academic_curriculum*` (`dự thảo` → `DRAFT`, `đang hoạt động` → `ACTIVE`, `ngừng hoạt động` → `RETIRED`).
   - Bỏ `"faculty_code"` khỏi `required_on_intake` của `academic_major` (vì `business_import_repo.py#L1050-L1051` đã kiểm tra bắt buộc `faculty_code` khi `op.target is None`).

### 4.3. Loại bỏ yêu cầu Internal ID trong Academic Workbook (`app/modules/ingestion/services/academic_workbook.py`, `academic_catalog.py`)
- Hiện tại `STEPS` (`academic_workbook.py#L46-L56`) và `CATALOGS` (`academic_catalog.py#L40-L68`, `#L91-L93`) yêu cầu file Excel phải có các cột internal ID (`student_id`, `program_id`, `admission_year_id`, `class_id`, `course_id`, `semester_id`, `faculty_id`, `major_id`).
- **Đề xuất:** Cập nhật bộ nhận diện sheet và khớp tham chiếu trong `academic_workbook.py` & `academic_catalog.py` sang hoàn toàn bằng **Business Key** (`student_code`, `program_code`, `year_label`, `class_code`, `course_code`, `semester_code`, `faculty_code`, `major_code`), không yêu cầu Staff tạo hoặc xuất internal ID từ database.

### 4.4. Phê duyệt giá trị mặc định khi tạo mới cho các trạng thái chưa có DB Default
- Các bảng sau hiện có cột trạng thái `NOT NULL` nhưng **chưa có `server_default`** trong `app/modules/users/models.py` và `02-schema.sql`:
  - `app.student.student_status` (Đề xuất mặc định khi tạo mới: `'Active'`)
  - `app.class.class_status` (Đề xuất mặc định khi tạo mới: `'Open'`)
  - `app.enrollment.enrollment_status` (Đề xuất mặc định khi tạo mới: `'Registered'`)
- **Khuyến nghị:** Chỉ áp dụng giá trị mặc định ở tầng planner (`business_import_repo.py` khi `op.target is None`) sau khi có phê duyệt nghiệp vụ, **không tự ý xóa hoặc sửa migration cũ** nếu chưa đánh giá tác động tới các báo cáo/truy vấn hiện hành.

### 4.5. Đảm bảo tính nhất quán Quality Policy (`app/shared/quality_policy.py` & `app/modules/ingestion/services/write_requirements.py`)
- Giữ nguyên nguyên tắc: **thiếu trường `BIZ_OPT` không bao giờ sinh `IMPORT_VALUE_REQUIRED` hoặc issue chất lượng dữ liệu**.
- Mở rộng `missing_create_values()` (`write_requirements.py#L28-L31`) để hỗ trợ kiểm tra sớm ở bước Silver/Bronze diagnostics cho các catalog có khóa tự nhiên đơn (`academic_major`, `academic_course`, `academic_program`, `academic_student`, `academic_class`, `academic_cohort_class`), thay vì hiện tại chỉ chạy cho `enrollment` (do điều kiện `key is None or key.namespaced or key.entity != entity` đang bỏ qua hầu hết các dataset).
