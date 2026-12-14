-- Dedicated least-privilege read-only role for AI Decision Support (Gold-only).
-- Compatible with both fresh and existing databases.
-- Password is NOT stored in source code; enable LOGIN + password via
-- infra/postgres/provision_ai_gold_reader.sh using AI_GOLD_DB_PASSWORD.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ai_gold_reader') THEN
        CREATE ROLE ai_gold_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION;
    END IF;
END
$$;

-- Revoke any inherited or default privileges across schemas and database objects.
REVOKE ALL PRIVILEGES ON SCHEMA public FROM ai_gold_reader;
REVOKE ALL PRIVILEGES ON SCHEMA app FROM ai_gold_reader;
REVOKE ALL PRIVILEGES ON SCHEMA gold FROM ai_gold_reader;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA app FROM ai_gold_reader;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA app FROM ai_gold_reader;
REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA app FROM ai_gold_reader;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA gold FROM ai_gold_reader;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA gold FROM ai_gold_reader;
REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA gold FROM ai_gold_reader;
REVOKE CREATE ON SCHEMA public FROM ai_gold_reader;

-- Grant strictly scoped read-only access ONLY to approved published Gold views.
-- Explicitly excludes gold.aggregate and all app.* tables.
GRANT USAGE ON SCHEMA gold TO ai_gold_reader;
GRANT SELECT ON gold.academic_summary TO ai_gold_reader;
GRANT SELECT ON gold.admissions_summary TO ai_gold_reader;
GRANT SELECT ON gold.hr_summary TO ai_gold_reader;
GRANT SELECT ON gold.current_metrics TO ai_gold_reader;

-- Mart views được tạo ở migration sau; cấp lại nếu đã tồn tại để chạy lại script này
-- (vd provision_ai_gold_reader.sh) không làm mất quyền đọc mart.
DO $$
BEGIN
    IF to_regclass('gold.course_performance') IS NOT NULL THEN
        GRANT SELECT ON gold.course_performance TO ai_gold_reader;
    END IF;
    IF to_regclass('gold.academic_entity_counts') IS NOT NULL THEN
        GRANT SELECT ON gold.academic_entity_counts TO ai_gold_reader;
    END IF;
    IF to_regclass('gold.course_class_performance') IS NOT NULL THEN
        GRANT SELECT ON gold.course_class_performance TO ai_gold_reader;
    END IF;
END
$$;

-- Defense-in-depth session defaults (not the sole security control).
ALTER ROLE ai_gold_reader SET default_transaction_read_only = on;
ALTER ROLE ai_gold_reader SET statement_timeout = '5000ms';
ALTER ROLE ai_gold_reader SET search_path = gold;
