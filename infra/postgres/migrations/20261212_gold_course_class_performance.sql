-- Gold mart: kết quả học tập theo LỚP HỌC PHẦN (versioned, atomic publication, least-privilege).
-- Bổ sung cho `gold.course_performance` (cấp học phần) để chẩn đoán so sánh được các lớp của cùng
-- học phần, giảng viên phụ trách và điểm giữa kỳ/cuối kỳ. Nguồn: các artifact Gold chi tiết
-- `import_academic_class_lecturer_v1` và `import_academic_enrollment_grade_v1`.
-- Chỉ view đã công bố `gold.course_class_performance` được cấp cho `ai_gold_reader`.

CREATE TABLE IF NOT EXISTS gold.course_class_performance_history (
    mart_snapshot_id VARCHAR(36) NOT NULL REFERENCES app.gold_mart_snapshot(mart_snapshot_id) ON DELETE CASCADE,
    owner_department_id BIGINT NOT NULL,
    course_code VARCHAR(50) NOT NULL,
    course_name VARCHAR(250) NOT NULL,
    semester_code VARCHAR(50) NOT NULL,
    academic_year VARCHAR(30) NOT NULL,
    class_code VARCHAR(50) NOT NULL,
    primary_lecturer_code VARCHAR(50),
    lecturer_codes JSONB NOT NULL DEFAULT '[]'::jsonb,
    total_enrollments BIGINT NOT NULL CHECK (total_enrollments >= 0),
    graded_count BIGINT NOT NULL CHECK (graded_count >= 0),
    passed_count BIGINT NOT NULL CHECK (passed_count >= 0),
    failed_count BIGINT NOT NULL CHECK (failed_count >= 0),
    pending_count BIGINT NOT NULL CHECK (pending_count >= 0),
    failure_rate NUMERIC(5,2),
    grade_completion_rate NUMERIC(5,2),
    midterm_count BIGINT NOT NULL CHECK (midterm_count >= 0),
    avg_midterm_score NUMERIC(4,2),
    final_count BIGINT NOT NULL CHECK (final_count >= 0),
    avg_final_score NUMERIC(4,2),
    avg_total_score NUMERIC(4,2),
    PRIMARY KEY (mart_snapshot_id, owner_department_id, academic_year, semester_code, course_code, class_code)
);

CREATE INDEX IF NOT EXISTS ix_gold_course_class_perf_hist_lookup
    ON gold.course_class_performance_history (
        mart_snapshot_id, owner_department_id, academic_year, semester_code, course_code
    );

CREATE OR REPLACE VIEW gold.course_class_performance AS
SELECT
    h.owner_department_id,
    h.course_code,
    h.course_name,
    h.semester_code,
    h.academic_year,
    h.class_code,
    h.primary_lecturer_code,
    h.lecturer_codes,
    h.total_enrollments,
    h.graded_count,
    h.passed_count,
    h.failed_count,
    h.pending_count,
    h.failure_rate,
    h.grade_completion_rate,
    h.midterm_count,
    h.avg_midterm_score,
    h.final_count,
    h.avg_final_score,
    h.avg_total_score,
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
JOIN gold.course_class_performance_history h
  ON h.mart_snapshot_id = s.mart_snapshot_id
 AND h.owner_department_id = s.owner_department_id
WHERE a.mart_name = 'gold.course_class_performance';

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ai_gold_reader') THEN
        REVOKE ALL PRIVILEGES ON TABLE gold.course_class_performance_history FROM ai_gold_reader;
        GRANT USAGE ON SCHEMA gold TO ai_gold_reader;
        GRANT SELECT ON gold.course_class_performance TO ai_gold_reader;
    END IF;
END
$$;
