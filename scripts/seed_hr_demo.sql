-- Seed dữ liệu nhân sự minh họa cho dashboard nhân sự (staff + manager).
--
-- Bổ sung cho các nhân sự ĐÃ có dấu vết Gold (app.gold_record_identity, entity='employee'):
--   * giới tính, ngày sinh, ngày vào làm còn trống; học hàm, lĩnh vực nghiên cứu của giảng viên;
--   * chức vụ, phân công công tác (hiện hành, đã kết thúc, kiêm nhiệm, sắp hết hạn, quá hạn);
--   * văn bằng/chứng chỉ và văn bằng của từng nhân sự.
-- Dòng mới được gắn dấu vết Gold (namespace 'seed-hr-demo') để API /stats đếm được.
-- Chỉ dùng 3 đơn vị có sẵn (PDT, PNS, PTS): ràng buộc ck_department_system_code không cho thêm mã khác.
--
-- Chạy thẳng vào DB chính (chạy một lần; lần sau sẽ dừng vì đã có dòng seed):
--   Get-Content scripts/seed_hr_demo.sql | docker exec -i unilake-postgres psql -U unilake -d unilake -v ON_ERROR_STOP=1

BEGIN;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM app.gold_record_identity WHERE namespace = 'seed-hr-demo') THEN
    RAISE EXCEPTION 'Seed nhân sự demo đã chạy rồi.';
  END IF;
END $$;

-- Gold job của một dataset nhân sự đang hoạt động: dấu vết của các dòng seed trỏ về job này.
CREATE TEMP TABLE seed_job ON COMMIT DROP AS
SELECT gj.job_id::text AS job_id
FROM app.gold_job gj
JOIN app.dataset d ON d.dataset_id = gj.dataset_id
JOIN app.gold_record_identity r ON r.last_gold_job_id = gj.job_id::text AND r.entity = 'employee'
WHERE d.domain = 'hr' AND d.status = 'ACTIVE'
GROUP BY gj.job_id
ORDER BY count(*) DESC
LIMIT 1;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM seed_job) THEN
    RAISE EXCEPTION 'Không tìm thấy Gold job nhân sự nào đang hoạt động.';
  END IF;
END $$;

-- Nhân sự có dấu vết Gold, kèm các số băm cố định để chia nhóm (chạy lại cho cùng kết quả).
CREATE TEMP TABLE t ON COMMIT DROP AS
SELECT e.employee_id,
       upper(trim(e.employee_status)) AS status,
       l.employee_id IS NOT NULL AS is_lecturer,
       l.academic_degree AS degree,
       abs(hashtext('h1-' || e.employee_id)) % 1000 AS h1,
       abs(hashtext('h2-' || e.employee_id)) % 1000 AS h2,
       abs(hashtext('h3-' || e.employee_id)) % 1000 AS h3,
       NULL::date AS hire_date,
       NULL::date AS dob
FROM app.employee e
LEFT JOIN app.lecturer l ON l.employee_id = e.employee_id
WHERE EXISTS (
  SELECT 1 FROM app.gold_record_identity r
  WHERE r.entity = 'employee' AND r.target_key ->> 'employee_id' = e.employee_id::text
);

-- 1. Ngày vào làm: điền chỗ trống và chuyển khoảng 1/4 nhân sự sang 2023–2026 (nhân sự mới),
--    vì dữ liệu gốc chỉ có người vào làm đến 2022.
UPDATE app.employee e
SET hire_date = date '2023-01-15' + (t.h2 * 1.39)::int
FROM t
WHERE t.employee_id = e.employee_id AND (e.hire_date IS NULL OR t.h1 % 4 = 0);

-- 2. Giới tính (để trống khoảng 3 người để thấy mục "Thiếu giới tính").
UPDATE app.employee e
SET gender = CASE WHEN t.h2 < 540 THEN 'Female' ELSE 'Male' END
FROM t
WHERE t.employee_id = e.employee_id AND e.gender IS NULL AND e.employee_id % 40 <> 0;

-- 3. Ngày sinh suy từ tuổi lúc vào làm (để trống khoảng 5 người).
UPDATE app.employee e
SET date_of_birth = (
  e.hire_date
  - make_interval(years => 23 + t.h3 % 14 + CASE WHEN t.is_lecturer THEN 5 ELSE 0 END
                           + CASE t.h1 % 10 WHEN 1 THEN 14 WHEN 2 THEN 22 ELSE 0 END)
  - (t.h2 % 300) * interval '1 day'
)::date
FROM t
WHERE t.employee_id = e.employee_id AND e.date_of_birth IS NULL AND e.employee_id % 23 <> 0;

UPDATE t SET hire_date = e.hire_date, dob = e.date_of_birth
FROM app.employee e WHERE e.employee_id = t.employee_id;

-- 4. Học hàm và lĩnh vực nghiên cứu của giảng viên.
WITH phd AS (
  SELECT employee_id, row_number() OVER (ORDER BY h1) AS k
  FROM t WHERE is_lecturer AND upper(degree) IN ('PH.D.', 'PHD', 'TS')
)
UPDATE app.lecturer l
SET academic_title = CASE WHEN phd.k = 1 THEN 'Prof.' ELSE 'Assoc. Prof.' END
FROM phd
WHERE phd.employee_id = l.employee_id AND phd.k <= 7 AND l.academic_title IS NULL;

UPDATE app.lecturer l
SET research_field = (ARRAY[
  'Khoa học máy tính', 'Hệ thống thông tin', 'Trí tuệ nhân tạo', 'Kỹ thuật phần mềm',
  'Kinh tế phát triển', 'Quản trị kinh doanh', 'Tài chính - Ngân hàng', 'Ngôn ngữ Anh',
  'Khoa học dữ liệu', 'An toàn thông tin'
])[1 + t.h2 % 10]
FROM t
WHERE t.employee_id = l.employee_id AND l.research_field IS NULL AND l.employee_id % 13 <> 0;

-- 5. Chức vụ.
CREATE TEMP TABLE seeded_position ON COMMIT DROP AS
WITH ins AS (
  INSERT INTO app.position (position_code, position_name, position_level) VALUES
    ('TK', 'Trưởng khoa', 'Leadership'),
    ('PTK', 'Phó trưởng khoa', 'Leadership'),
    ('TBM', 'Trưởng bộ môn', 'Management'),
    ('PTP', 'Phó trưởng phòng', 'Management'),
    ('GVC', 'Giảng viên chính', 'Academic'),
    ('GV', 'Giảng viên', 'Academic'),
    ('CVC', 'Chuyên viên chính', 'Staff'),
    ('CV', 'Chuyên viên', 'Staff'),
    ('KTV', 'Kỹ thuật viên', 'Staff')
  RETURNING position_id, position_code
)
SELECT * FROM ins;

-- 6. Phân công công tác.
CREATE TEMP TABLE plan (
  employee_id bigint, dept_code text, pos_code text,
  start_date date, end_date date, is_primary boolean, status text
) ON COMMIT DROP;

-- Phân công chính: giảng viên ở Phòng Đào tạo, nhân viên chia theo 3 phòng.
CREATE TEMP TABLE main_asg ON COMMIT DROP AS
SELECT t.*,
       CASE WHEN t.is_lecturer THEN 'PDT'
            WHEN t.h1 % 100 < 40 THEN 'PNS'
            WHEN t.h1 % 100 < 75 THEN 'PTS'
            ELSE 'PDT' END AS dept_code,
       CASE WHEN t.is_lecturer AND upper(t.degree) IN ('PH.D.', 'PHD', 'TS') AND t.h2 % 9 = 0 THEN 'TBM'
            WHEN t.is_lecturer AND t.h2 % 3 = 0 THEN 'GVC'
            WHEN t.is_lecturer THEN 'GV'
            WHEN t.h2 % 15 = 0 THEN 'PTP'
            WHEN t.h2 % 4 = 0 THEN 'CVC'
            WHEN t.h2 % 7 = 0 THEN 'KTV'
            ELSE 'CV' END AS pos_code,
       -- Người vào làm trước 2021 và có h3 % 3 = 0: được bổ nhiệm vị trí hiện tại sau 3 năm.
       (t.hire_date < date '2021-01-01' AND t.h3 % 3 = 0) AS promoted
FROM t
-- Khoảng 3 nhân viên đang công tác chưa có phân công.
WHERE NOT (t.status = 'ACTIVE' AND NOT t.is_lecturer AND t.h3 % 25 = 0);

-- Lịch sử: vị trí trước khi được bổ nhiệm.
INSERT INTO plan
SELECT employee_id, dept_code, CASE WHEN is_lecturer THEN 'GV' ELSE 'CV' END,
       hire_date, (hire_date + interval '3 years' - interval '1 day')::date, true, 'ENDED'
FROM main_asg WHERE promoted;

-- Đang công tác: phân công hiện hành; vài người có hạn kết thúc sắp tới hoặc đã quá hạn.
WITH active AS (
  SELECT m.*, row_number() OVER (ORDER BY m.h1, m.employee_id) AS k
  FROM main_asg m WHERE m.status = 'ACTIVE'
)
INSERT INTO plan
SELECT employee_id, dept_code, pos_code,
       CASE WHEN promoted THEN (hire_date + interval '3 years')::date ELSE hire_date END,
       CASE WHEN k <= 8 THEN current_date + (6 + k * 6)::int            -- sắp hết hạn trong 60 ngày
            WHEN k <= 10 THEN current_date - (k * 7)::int               -- quá hạn nhưng vẫn ACTIVE
            WHEN k <= 14 THEN current_date + (60 + k * 6)::int          -- hợp đồng có thời hạn
            ELSE NULL END,
       true, 'ACTIVE'
FROM active;

-- Đã nghỉ: phân công đã kết thúc; 2 người vẫn còn phân công ACTIVE (bất thường cần rà soát).
WITH departed AS (
  SELECT m.*, row_number() OVER (ORDER BY m.h2, m.employee_id) AS k,
         CASE WHEN m.promoted THEN (m.hire_date + interval '3 years')::date ELSE m.hire_date END AS start_on
  FROM main_asg m WHERE m.status <> 'ACTIVE'
)
INSERT INTO plan
SELECT employee_id, dept_code, pos_code, start_on,
       CASE WHEN k <= 2 THEN NULL
            ELSE greatest(start_on, least(current_date - 30,
                          (start_on + make_interval(years => 1 + h3 % 4))::date)) END,
       true,
       CASE WHEN k <= 2 THEN 'ACTIVE' ELSE 'ENDED' END
FROM departed;

-- Gia hạn đã ghi nhận cho 3 phân công sắp hết hạn đầu tiên (has_successor).
INSERT INTO plan
SELECT p.employee_id, p.dept_code, p.pos_code, p.end_date + 1, NULL, true, 'ACTIVE'
FROM plan p
WHERE p.status = 'ACTIVE' AND p.end_date BETWEEN current_date AND current_date + 20;

-- Kiêm nhiệm: giảng viên kiêm nhiệm Phòng Tuyển sinh, nhân viên kiêm nhiệm phòng khác.
INSERT INTO plan
SELECT m.employee_id,
       CASE WHEN m.is_lecturer THEN 'PTS' WHEN m.dept_code = 'PDT' THEN 'PNS' ELSE 'PDT' END,
       CASE WHEN m.is_lecturer THEN 'CVC' ELSE 'CV' END,
       greatest(m.hire_date, date '2024-09-01'), NULL, false, 'ACTIVE'
FROM main_asg m
WHERE m.status = 'ACTIVE' AND ((m.is_lecturer AND m.h3 % 5 = 0) OR (NOT m.is_lecturer AND m.h3 % 11 = 0));

CREATE TEMP TABLE seeded_assignment ON COMMIT DROP AS
WITH ins AS (
  INSERT INTO app.assignment (employee_id, department_id, position_id, start_date, end_date, is_primary, assignment_status)
  SELECT p.employee_id, d.department_id, po.position_id, p.start_date, p.end_date, p.is_primary, p.status
  FROM plan p
  JOIN app.department d ON d.department_code = p.dept_code
  JOIN app.position po ON po.position_code = p.pos_code
  ORDER BY p.employee_id, p.start_date
  RETURNING assignment_id
)
SELECT * FROM ins;

-- 7. Văn bằng, chứng chỉ.
CREATE TEMP TABLE seeded_qualification ON COMMIT DROP AS
WITH ins AS (
  INSERT INTO app.qualification (qualification_name, qualification_type) VALUES
    ('Cử nhân', 'Bachelor'),
    ('Kỹ sư', 'Bachelor'),
    ('Thạc sĩ', 'Master'),
    ('Tiến sĩ', 'Doctorate'),
    ('Chứng chỉ ngoại ngữ B2', 'Certificate'),
    ('Chứng chỉ tin học ứng dụng', 'Certificate'),
    ('Chứng chỉ nghiệp vụ sư phạm', 'Certificate')
  RETURNING qualification_id, qualification_name
)
SELECT * FROM ins;

CREATE TEMP TABLE eq_plan ON COMMIT DROP AS
WITH base AS (
  SELECT t.*,
         least(2025, coalesce(extract(year FROM t.dob)::int + 22, extract(year FROM t.hire_date)::int - 1)) AS y0,
         (ARRAY['Trường ĐH Bách khoa Hà Nội', 'Trường ĐH Kinh tế TP.HCM', 'Trường ĐH Bách khoa - ĐH Đà Nẵng',
                'Trường ĐH Khoa học Tự nhiên - ĐHQG TP.HCM', 'Trường ĐH Ngoại ngữ - ĐH Đà Nẵng',
                'Trường ĐH Duy Tân'])[1 + t.h3 % 6] AS school
  FROM t
  -- Khoảng 7 nhân viên chưa có văn bằng nào được ghi nhận.
  WHERE t.is_lecturer OR t.h1 % 14 <> 0
)
SELECT employee_id, CASE WHEN h2 % 3 = 0 THEN 'Kỹ sư' ELSE 'Cử nhân' END AS q, school, y0 AS y FROM base
UNION ALL
SELECT employee_id, 'Thạc sĩ', school, least(2025, y0 + 3) FROM base WHERE is_lecturer OR h3 % 4 = 0
UNION ALL
SELECT employee_id, 'Tiến sĩ', 'Trường ĐH Bách khoa Hà Nội', least(2025, y0 + 8)
FROM base WHERE is_lecturer AND upper(degree) IN ('PH.D.', 'PHD', 'TS')
UNION ALL
SELECT employee_id, 'Chứng chỉ ngoại ngữ B2', 'Trung tâm Ngoại ngữ ĐH Duy Tân', least(2025, y0 + 2)
FROM base WHERE h1 % 5 < 2
UNION ALL
SELECT employee_id, 'Chứng chỉ tin học ứng dụng', 'Trung tâm Tin học ĐH Duy Tân', least(2025, y0 + 1)
FROM base WHERE NOT is_lecturer AND h2 % 5 < 2
UNION ALL
SELECT employee_id, 'Chứng chỉ nghiệp vụ sư phạm', 'Trường ĐH Sư phạm - ĐH Đà Nẵng', least(2025, y0 + 4)
FROM base WHERE is_lecturer AND h3 % 2 = 0;

INSERT INTO app.employee_qualification (employee_id, qualification_id, institution, year_obtained)
SELECT p.employee_id, q.qualification_id, p.school, p.y
FROM eq_plan p JOIN seeded_qualification q ON q.qualification_name = p.q;

-- 8. Dấu vết Gold cho các dòng mới.
INSERT INTO app.gold_record_identity
  (namespace, entity, source_key, target_key, target_fingerprint, last_gold_job_id)
SELECT 'seed-hr-demo', x.entity,
       jsonb_build_object('natural', jsonb_build_array(x.natural))::text,
       x.target_key,
       encode(sha256(convert_to(x.target_key::text, 'UTF8')), 'hex'),
       (SELECT job_id FROM seed_job)
FROM (
  SELECT 'position' AS entity, position_code AS natural, jsonb_build_object('position_id', position_id) AS target_key
  FROM seeded_position
  UNION ALL
  SELECT 'qualification', qualification_name, jsonb_build_object('qualification_id', qualification_id)
  FROM seeded_qualification
  UNION ALL
  SELECT 'assignment', 'seed-asg-' || assignment_id, jsonb_build_object('assignment_id', assignment_id)
  FROM seeded_assignment
  UNION ALL
  SELECT 'employee_qualification', 'seed-eq-' || eq.employee_id || '-' || eq.qualification_id,
         jsonb_build_object('employee_id', eq.employee_id, 'qualification_id', eq.qualification_id)
  FROM app.employee_qualification eq JOIN seeded_qualification q USING (qualification_id)
) x;

-- Tóm tắt.
SELECT 'chức vụ' AS muc, count(*) FROM seeded_position
UNION ALL SELECT 'phân công', count(*) FROM seeded_assignment
UNION ALL SELECT 'văn bằng (danh mục)', count(*) FROM seeded_qualification
UNION ALL SELECT 'văn bằng của nhân sự', count(*) FROM eq_plan
UNION ALL SELECT 'dấu vết Gold', count(*) FROM app.gold_record_identity WHERE namespace = 'seed-hr-demo';

COMMIT;
