-- Phase 4: Dedicated least-privilege read-only role `ai_governance_reader`
-- and projected, zero-PII, zero-raw-payload metadata views in schema `gov_meta`.
-- Does NOT expand `ai_gold_reader` privileges and does NOT grant access to `app.*`.

CREATE SCHEMA IF NOT EXISTS gov_meta;

-- 1. Data Quality Issue Summary (aggregated counts only; excludes user-entered title/description)
CREATE OR REPLACE VIEW gov_meta.data_quality_summary AS
SELECT
    dqi.dataset_id,
    dqi.department_id,
    dqi.domain,
    dqi.status,
    COUNT(*)::BIGINT AS issue_count,
    MAX(dqi.updated_at) AS latest_updated_at
FROM app.data_quality_issue dqi
GROUP BY dqi.dataset_id, dqi.department_id, dqi.domain, dqi.status;

-- 2. Quarantine Summary (aggregated by error_code only; excludes raw `issues` payload & `locator`)
CREATE OR REPLACE VIEW gov_meta.quarantine_summary AS
SELECT
    cr.dataset_id,
    cr.domain,
    cr.run_id AS cleaning_run_id,
    cr.publication_status,
    ec.error_code,
    COUNT(*)::BIGINT AS quarantined_record_count,
    MAX(cr.finished_at) AS observed_at
FROM app.quarantine_record qr
JOIN app.cleaning_run cr ON cr.run_id = qr.cleaning_run_id
CROSS JOIN LATERAL jsonb_array_elements_text(qr.error_codes) AS ec(error_code)
GROUP BY cr.dataset_id, cr.domain, cr.run_id, cr.publication_status, ec.error_code;

-- 3. Dataset Publication Status (projected cleaning_run + gold_job + gold_sync_job statuses)
CREATE OR REPLACE VIEW gov_meta.dataset_publication_status AS
SELECT
    cr.dataset_id,
    cr.domain,
    cr.entity,
    cr.run_id AS cleaning_run_id,
    cr.cleaning_status,
    cr.publication_status,
    cr.records_read,
    cr.records_passed,
    cr.records_quarantined,
    cr.records_published,
    cr.silver_snapshot_id,
    cr.error_code AS cleaning_error_code,
    gj.job_id AS gold_job_id,
    gj.status AS gold_job_status,
    gsj.status AS gold_sync_status,
    COALESCE(gj.finished_at, cr.finished_at, cr.started_at) AS observed_at
FROM app.cleaning_run cr
LEFT JOIN app.gold_job gj
  ON gj.dataset_id = cr.dataset_id
 AND gj.silver_snapshot_id = cr.silver_snapshot_id
LEFT JOIN app.gold_sync_job gsj
  ON gsj.gold_job_id = gj.job_id;

-- 4. Pipeline Lineage (projected edges only; excludes raw metadata JSON blob)
CREATE OR REPLACE VIEW gov_meta.pipeline_lineage AS
SELECT
    pl.lineage_id,
    pl.source_layer,
    pl.source_name,
    pl.target_layer,
    pl.target_name,
    NULLIF(pl.metadata->>'dataset_id', '')::BIGINT AS dataset_id,
    pl.metadata->>'domain' AS domain,
    pl.created_at AS observed_at
FROM app.pipeline_lineage pl;

-- 5. Worker Health (technical heartbeat only)
CREATE OR REPLACE VIEW gov_meta.worker_health AS
SELECT
    gw.worker_id,
    gw.heartbeat_at,
    EXTRACT(EPOCH FROM (NOW() - gw.heartbeat_at))::BIGINT AS seconds_since_heartbeat
FROM app.gold_worker gw;

-- 6. Pipeline & Failed Jobs Summary (projected status & error_code only; excludes error_report)
CREATE OR REPLACE VIEW gov_meta.pipeline_jobs_summary AS
SELECT
    gj.job_id,
    gj.dataset_id,
    gj.domain,
    gj.scope,
    gj.status,
    gj.attempt_number,
    gj.error_code,
    gj.created_at,
    gj.finished_at
FROM app.gold_job gj;

-- Create dedicated least-privilege role `ai_governance_reader` (no password in source)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ai_governance_reader') THEN
        CREATE ROLE ai_governance_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION;
    END IF;
END
$$;

-- Revoke all privileges across public, app, gold, gov_meta
REVOKE ALL PRIVILEGES ON SCHEMA public FROM ai_governance_reader;
REVOKE ALL PRIVILEGES ON SCHEMA app FROM ai_governance_reader;
REVOKE ALL PRIVILEGES ON SCHEMA gold FROM ai_governance_reader;
REVOKE ALL PRIVILEGES ON SCHEMA gov_meta FROM ai_governance_reader;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA app FROM ai_governance_reader;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA gold FROM ai_governance_reader;
REVOKE CREATE ON SCHEMA public FROM ai_governance_reader;

-- Grant strictly scoped SELECT ONLY on the 6 approved views in `gov_meta`
GRANT USAGE ON SCHEMA gov_meta TO ai_governance_reader;
GRANT SELECT ON gov_meta.data_quality_summary TO ai_governance_reader;
GRANT SELECT ON gov_meta.quarantine_summary TO ai_governance_reader;
GRANT SELECT ON gov_meta.dataset_publication_status TO ai_governance_reader;
GRANT SELECT ON gov_meta.pipeline_lineage TO ai_governance_reader;
GRANT SELECT ON gov_meta.worker_health TO ai_governance_reader;
GRANT SELECT ON gov_meta.pipeline_jobs_summary TO ai_governance_reader;

-- Ensure ai_gold_reader does NOT have access to gov_meta
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ai_gold_reader') THEN
        REVOKE ALL PRIVILEGES ON SCHEMA gov_meta FROM ai_gold_reader;
        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA gov_meta FROM ai_gold_reader;
    END IF;
END
$$;

ALTER ROLE ai_governance_reader SET default_transaction_read_only = on;
ALTER ROLE ai_governance_reader SET statement_timeout = '5000ms';
ALTER ROLE ai_governance_reader SET search_path = gov_meta;
