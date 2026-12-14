BEGIN;

CREATE TABLE IF NOT EXISTS app.faculty (
    faculty_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    faculty_code VARCHAR(30) NOT NULL UNIQUE,
    faculty_name VARCHAR(200) NOT NULL,
    faculty_type VARCHAR(50) NOT NULL DEFAULT 'Faculty',
    status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    CONSTRAINT ck_faculty_type CHECK (faculty_type = 'Faculty'),
    CONSTRAINT ck_faculty_not_system_department CHECK (upper(btrim(faculty_code)) NOT IN ('PDT', 'PNS', 'PTS'))
);

ALTER TABLE app.major ADD COLUMN IF NOT EXISTS faculty_id BIGINT REFERENCES app.faculty(faculty_id);
ALTER TABLE app.major ALTER COLUMN department_id DROP NOT NULL;
CREATE INDEX IF NOT EXISTS ix_major_faculty_id ON app.major(faculty_id);

COMMENT ON TABLE app.department IS 'Phòng ban hệ thống phục vụ phân quyền và phạm vi quản lý';
COMMENT ON COLUMN app.major.department_id IS 'Liên kết phòng ban lịch sử. Luồng mới sử dụng faculty_id cho khoa quản lý.';
COMMENT ON COLUMN app.major.faculty_id IS 'Khoa quản lý ngành. NULL cho hồ sơ cũ chưa được đối chiếu.';

COMMIT;
