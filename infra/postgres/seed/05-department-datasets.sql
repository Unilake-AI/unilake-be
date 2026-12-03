-- Bộ tiếp nhận tệp Bronze theo phòng ban. Nguồn CSV/Excel cụ thể được tạo khi tải tệp lần đầu.
WITH department_sources (department_code, domain, source_code, source_name) AS (
    VALUES
        ('PTS', 'admissions', 'UPLOAD_ADMISSIONS', 'Tệp tải lên - Tuyển sinh'),
        ('PDT', 'academic', 'UPLOAD_ACADEMIC', 'Tệp tải lên - Đào tạo'),
        ('PNS', 'hr', 'UPLOAD_HR', 'Tệp tải lên - Nhân sự')
), active_departments AS (
    SELECT config.*, department.department_id
    FROM department_sources config
    JOIN app.department department USING (department_code)
    WHERE department.status = 'ACTIVE'
), added_layer AS (
    -- Docker chạy seed trước migration danh mục tầng dữ liệu.
    INSERT INTO app.data_layer (layer_code, layer_name, storage_type, description)
    VALUES ('BRONZE', 'Bronze', 'OBJECT_STORAGE', 'Dữ liệu nguồn đã được nạp và xác nhận')
    ON CONFLICT (layer_code) DO NOTHING
    RETURNING data_layer_id
), bronze AS (
    SELECT data_layer_id FROM added_layer
    UNION ALL
    SELECT data_layer_id FROM app.data_layer WHERE layer_code = 'BRONZE'
), added_sources AS (
    INSERT INTO app.source_system (source_code, source_name, source_type, owner_department_id)
    SELECT source_code, source_name, 'UPLOAD', department_id
    FROM active_departments
    ON CONFLICT (source_code) DO NOTHING
    RETURNING source_code, source_system_id
), upload_sources AS (
    SELECT source_code, source_system_id FROM added_sources
    UNION ALL
    SELECT source_code, source_system_id
    FROM app.source_system
    WHERE source_type = 'UPLOAD' AND is_active
), department_datasets (domain, dataset_code, dataset_name, description, upload_import_types) AS (
    VALUES
        ('admissions', 'PTS_DANG_KY_XET_TUYEN', 'Hồ sơ đăng ký xét tuyển',
         'Hồ sơ thí sinh và đăng ký theo chương trình, năm và phương thức xét tuyển.', NULL::jsonb),
        ('academic', 'PDT_KHOA', 'Khoa',
         'Danh mục khoa và mã đơn vị học thuật.', '[]'::jsonb),
        ('academic', 'PDT_NGANH_DAO_TAO', 'Ngành đào tạo',
         'Danh mục mã ngành, tên ngành và khoa phụ trách.', '[]'::jsonb),
        ('academic', 'PDT_CHUONG_TRINH_DAO_TAO', 'Chương trình đào tạo',
         'Chương trình theo ngành, bậc học và thời lượng đào tạo.', '[]'::jsonb),
        ('academic', 'PDT_KHUNG_CHUONG_TRINH', 'Khung chương trình',
         'Phiên bản khung chương trình, danh sách học phần và điều kiện tiên quyết.', '["academic_curriculum"]'::jsonb),
        ('academic', 'PDT_SINH_VIEN', 'Sinh viên',
         'Hồ sơ sinh viên, chương trình và năm tuyển sinh.', '["academic_student"]'::jsonb),
        ('academic', 'PDT_LOP_SINH_HOAT', 'Lớp sinh hoạt',
         'Danh sách lớp sinh hoạt và phân nhóm sinh viên.', '[]'::jsonb),
        ('academic', 'PDT_HOC_PHAN', 'Học phần',
         'Danh mục mã học phần, tên học phần và số tín chỉ.', '[]'::jsonb),
        ('academic', 'PDT_HOC_KY', 'Học kỳ',
         'Danh mục học kỳ, năm học và thời gian áp dụng.', '[]'::jsonb),
        ('academic', 'PDT_LOP_HOC_PHAN', 'Lớp học phần',
         'Các lớp mở cho từng học phần trong từng học kỳ.', '["academic_class"]'::jsonb),
        ('academic', 'PDT_PHAN_CONG_GIANG_DAY', 'Phân công giảng dạy',
         'Danh sách giảng viên được phân công theo lớp học phần.', '[]'::jsonb),
        ('academic', 'PDT_DANG_KY_HOC_PHAN', 'Đăng ký học phần',
         'Danh sách sinh viên đăng ký theo lớp học phần.', '["academic_enrollment"]'::jsonb),
        ('academic', 'PDT_KET_QUA_HOC_TAP', 'Kết quả học tập',
         'Điểm và kết quả học tập theo từng lượt đăng ký học phần.', '["academic_enrollment_grade"]'::jsonb),
        ('hr', 'HR_DEPARTMENT', 'Danh mục phòng ban Nhân sự',
         'Tệp danh mục phòng ban phục vụ đối soát dữ liệu Nhân sự.', NULL::jsonb),
        ('hr', 'HR_POSITION', 'Danh mục chức vụ',
         'Tệp danh mục mã và tên chức vụ.', NULL::jsonb),
        ('hr', 'HR_QUALIFICATION', 'Danh mục bằng cấp',
         'Tệp danh mục tên và loại bằng cấp.', NULL::jsonb),
        ('hr', 'HR_EMPLOYEE', 'Hồ sơ nhân viên',
         'Thông tin và trạng thái công tác của nhân viên.', NULL::jsonb),
        ('hr', 'HR_LECTURER', 'Hồ sơ giảng viên',
         'Thông tin giảng viên, học vị, học hàm và lĩnh vực nghiên cứu.', NULL::jsonb),
        ('hr', 'HR_EMPLOYEE_QUALIFICATION', 'Bằng cấp nhân viên',
         'Bằng cấp của nhân viên, loại bằng, nơi cấp và năm cấp.', NULL::jsonb),
        ('hr', 'HR_ASSIGNMENT', 'Phân công công tác',
         'Phân công nhân viên theo phòng, chức vụ và thời gian hiệu lực.', NULL::jsonb)
), legacy_hr_codes (old_code, new_code) AS (
    VALUES
        ('PNS_HO_SO_NHAN_VIEN', 'HR_EMPLOYEE'),
        ('PNS_PHAN_CONG_CONG_TAC', 'HR_ASSIGNMENT'),
        ('PNS_BANG_CAP', 'HR_EMPLOYEE_QUALIFICATION')
), renamed_datasets AS (
    -- Giữ ID và cấu hình đã chỉnh sửa của các bộ từ lần seed trước.
    UPDATE app.dataset AS existing
    SET dataset_code = config.dataset_code,
        dataset_name = CASE
            WHEN existing.dataset_name = 'Hồ sơ nhân viên và giảng viên'
                AND legacy.new_code = 'HR_EMPLOYEE' THEN config.dataset_name
            ELSE existing.dataset_name
        END,
        description = CASE
            WHEN legacy.new_code = 'HR_EMPLOYEE' AND existing.description =
                'Thông tin nhân viên, trạng thái công tác và thông tin giảng viên.'
                THEN config.description
            ELSE existing.description
        END
    FROM legacy_hr_codes legacy
    JOIN department_datasets config ON config.dataset_code = legacy.new_code
    WHERE existing.dataset_code = legacy.old_code AND existing.domain = config.domain
        AND NOT EXISTS (
            SELECT 1 FROM app.dataset current_dataset
            WHERE current_dataset.dataset_code = legacy.new_code
        )
    RETURNING existing.dataset_code
)
INSERT INTO app.dataset (
    dataset_code, dataset_name, domain, source_system_id, data_layer_id,
    owner_department_id, status, description, upload_import_types
)
SELECT
    dataset.dataset_code, dataset.dataset_name, dataset.domain,
    source.source_system_id, bronze.data_layer_id, department.department_id,
    'ACTIVE', dataset.description, dataset.upload_import_types
FROM department_datasets dataset
JOIN active_departments department USING (domain)
JOIN upload_sources source USING (source_code)
CROSS JOIN bronze
WHERE NOT EXISTS (
    SELECT 1 FROM renamed_datasets renamed WHERE renamed.dataset_code = dataset.dataset_code
)
ON CONFLICT (dataset_code) DO UPDATE
SET dataset_name = EXCLUDED.dataset_name
WHERE app.dataset.dataset_code = 'PDT_KHUNG_CHUONG_TRINH'
    AND app.dataset.domain = EXCLUDED.domain
    AND app.dataset.dataset_name = 'Khung chương trình và học phần';
