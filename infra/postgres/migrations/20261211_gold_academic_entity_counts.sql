-- Gold mart: số lượng thực thể Đào tạo theo mã nghiệp vụ KHÔNG TRÙNG, theo phòng sở hữu.
-- Mỗi file Đào tạo là một scope Gold riêng nên cộng `record_count` giữa các scope sẽ đếm trùng
-- khi cùng danh sách được tải nhiều lần. Mart này gộp bản ghi của mọi scope đang active và đếm
-- mã không trùng (sinh viên, học phần, lớp, học kỳ, lượt đăng ký, khoa, ngành, chương trình).
-- Chỉ view đã công bố `gold.academic_entity_counts` được cấp cho `ai_gold_reader`.

CREATE TABLE IF NOT EXISTS gold.academic_entity_count_history (
    mart_snapshot_id VARCHAR(36) NOT NULL REFERENCES app.gold_mart_snapshot(mart_snapshot_id) ON DELETE CASCADE,
    owner_department_id BIGINT NOT NULL,
    entity VARCHAR(50) NOT NULL,
    distinct_count BIGINT NOT NULL CHECK (distinct_count >= 0),
    source_upload_count INTEGER NOT NULL CHECK (source_upload_count >= 0),
    PRIMARY KEY (mart_snapshot_id, owner_department_id, entity)
);

CREATE OR REPLACE VIEW gold.academic_entity_counts AS
SELECT
    h.owner_department_id,
    h.entity,
    h.distinct_count,
    h.source_upload_count,
    s.mart_snapshot_id,
    s.source_gold_snapshot_ids,
    s.source_dataset_ids,
    s.recipe_version,
    s.published_at,
    s.quality_limitations
FROM app.gold_mart_active a
JOIN app.gold_mart_snapshot s
  ON s.mart_snapshot_id = a.active_mart_snapshot_id
 AND s.mart_name = a.mart_name
 AND s.owner_department_id = a.owner_department_id
 AND s.status = 'PUBLISHED'
JOIN gold.academic_entity_count_history h
  ON h.mart_snapshot_id = s.mart_snapshot_id
 AND h.owner_department_id = s.owner_department_id
WHERE a.mart_name = 'gold.academic_entity_counts';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ai_gold_reader') THEN
        REVOKE ALL PRIVILEGES ON TABLE gold.academic_entity_count_history FROM ai_gold_reader;
        GRANT USAGE ON SCHEMA gold TO ai_gold_reader;
        GRANT SELECT ON gold.academic_entity_counts TO ai_gold_reader;
    END IF;
END
$$;
