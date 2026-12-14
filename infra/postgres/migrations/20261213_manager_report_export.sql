-- Lịch sử xuất báo cáo của trưởng phòng: ai xuất gì, lúc nào, với bộ lọc nào.
-- Chỉ lưu tham số để tạo lại tệp (không lưu nội dung tệp hay dữ liệu cá nhân trong tệp).
BEGIN;
CREATE TABLE IF NOT EXISTS app.manager_report_export (
    export_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    app_user_id bigint NOT NULL REFERENCES app.app_user(app_user_id),
    domain varchar(30) NOT NULL,
    export_kind varchar(20) NOT NULL CHECK (export_kind IN ('report','list')),
    code varchar(60) NOT NULL,
    title varchar(200) NOT NULL,
    file_format varchar(10) NOT NULL CHECK (file_format IN ('pdf','xlsx')),
    params jsonb NOT NULL DEFAULT '{}',
    scope_label varchar(300),
    row_count integer,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_manager_report_export_domain
    ON app.manager_report_export(domain, created_at DESC);
COMMIT;
