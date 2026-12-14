-- Phase 2: Gold Course Performance Data Mart (versioned, atomic publication, least-privilege).
-- Only the published active view `gold.course_performance` is granted to `ai_gold_reader`.
-- Staging/history table `gold.course_performance_history` and control tables in `app.*`
-- are explicitly NOT accessible to `ai_gold_reader`.

CREATE TABLE IF NOT EXISTS app.gold_mart_snapshot (
    mart_snapshot_id VARCHAR(36) PRIMARY KEY,
    mart_name VARCHAR(100) NOT NULL,
    domain VARCHAR(50) NOT NULL CHECK (domain IN ('hr', 'academic', 'admissions')),
    owner_department_id BIGINT NOT NULL,
    recipe_version VARCHAR(50) NOT NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('BUILDING', 'PUBLISHED', 'FAILED', 'SUPERSEDED')),
    source_gold_snapshot_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_dataset_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_manifest_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
    row_count BIGINT NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    quality_limitations JSONB NOT NULL DEFAULT '[]'::jsonb,
    error_code VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    published_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS app.gold_mart_active (
    mart_name VARCHAR(100) NOT NULL,
    owner_department_id BIGINT NOT NULL,
    active_mart_snapshot_id VARCHAR(36) NOT NULL REFERENCES app.gold_mart_snapshot(mart_snapshot_id),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (mart_name, owner_department_id)
);

CREATE TABLE IF NOT EXISTS gold.course_performance_history (
    mart_snapshot_id VARCHAR(36) NOT NULL REFERENCES app.gold_mart_snapshot(mart_snapshot_id) ON DELETE CASCADE,
    owner_department_id BIGINT NOT NULL,
    course_code VARCHAR(50) NOT NULL,
    course_name VARCHAR(250) NOT NULL,
    semester_code VARCHAR(50) NOT NULL,
    academic_year VARCHAR(30) NOT NULL,
    total_enrollments BIGINT NOT NULL CHECK (total_enrollments >= 0),
    graded_count BIGINT NOT NULL CHECK (graded_count >= 0),
    passed_count BIGINT NOT NULL CHECK (passed_count >= 0),
    failed_count BIGINT NOT NULL CHECK (failed_count >= 0),
    pending_count BIGINT NOT NULL CHECK (pending_count >= 0),
    pass_rate NUMERIC(5,2),
    failure_rate NUMERIC(5,2),
    grade_completion_rate NUMERIC(5,2),
    PRIMARY KEY (mart_snapshot_id, owner_department_id, academic_year, semester_code, course_code)
);

CREATE INDEX IF NOT EXISTS ix_gold_course_perf_hist_lookup
    ON gold.course_performance_history (mart_snapshot_id, owner_department_id, academic_year, semester_code);

CREATE OR REPLACE VIEW gold.course_performance AS
SELECT
    h.owner_department_id,
    h.course_code,
    h.course_name,
    h.semester_code,
    h.academic_year,
    h.total_enrollments,
    h.graded_count,
    h.passed_count,
    h.failed_count,
    h.pending_count,
    h.pass_rate,
    h.failure_rate,
    h.grade_completion_rate,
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
JOIN gold.course_performance_history h
  ON h.mart_snapshot_id = s.mart_snapshot_id
 AND h.owner_department_id = s.owner_department_id
WHERE a.mart_name = 'gold.course_performance';

-- Least-privilege enforcement for ai_gold_reader (if role already exists).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ai_gold_reader') THEN
        REVOKE ALL PRIVILEGES ON TABLE gold.course_performance_history FROM ai_gold_reader;
        REVOKE ALL PRIVILEGES ON TABLE app.gold_mart_snapshot FROM ai_gold_reader;
        REVOKE ALL PRIVILEGES ON TABLE app.gold_mart_active FROM ai_gold_reader;
        GRANT USAGE ON SCHEMA gold TO ai_gold_reader;
        GRANT SELECT ON gold.course_performance TO ai_gold_reader;
    END IF;
END
$$;
