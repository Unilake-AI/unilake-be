BEGIN;

CREATE TABLE IF NOT EXISTS app.workbook_batch (
    batch_id UUID PRIMARY KEY,
    requested_by VARCHAR(100) NOT NULL,
    plan_digest CHAR(64) NOT NULL,
    source_filename VARCHAR(200) NOT NULL,
    source_sha256 CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.workbook_batch_step (
    batch_id UUID NOT NULL REFERENCES app.workbook_batch(batch_id),
    step_id INTEGER NOT NULL CHECK (step_id > 0),
    root_job_id BIGINT NOT NULL UNIQUE REFERENCES app.ingestion_job(ingestion_job_id),
    configuration JSONB NOT NULL,
    PRIMARY KEY (batch_id, step_id)
);

CREATE TABLE IF NOT EXISTS app.workbook_batch_dependency (
    batch_id UUID NOT NULL,
    step_id INTEGER NOT NULL,
    prerequisite_id INTEGER NOT NULL,
    PRIMARY KEY (batch_id, step_id, prerequisite_id),
    FOREIGN KEY (batch_id, step_id) REFERENCES app.workbook_batch_step(batch_id, step_id),
    FOREIGN KEY (batch_id, prerequisite_id) REFERENCES app.workbook_batch_step(batch_id, step_id),
    CHECK (step_id <> prerequisite_id)
);

CREATE INDEX IF NOT EXISTS ix_workbook_auto_job_ingestion_latest
    ON app.auto_pipeline_job(ingestion_job_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_workbook_gold_job_snapshot_latest
    ON app.gold_job(silver_snapshot_id, created_at DESC);

CREATE OR REPLACE VIEW app.workbook_batch_step_state AS
SELECT st.batch_id, st.step_id, st.root_job_id, st.configuration,
       j.ingestion_job_id AS job_id,
       CASE WHEN q.status='SYNCED' THEN 'SYNCED'
            WHEN j.status IN ('FAILED','REJECTED','CANCELED')
              OR a.status IN ('FAILED','QUARANTINED','CANCELED','EMPTY','BLOCKED')
              OR g.status IN ('FAILED','SUPERSEDED')
              OR q.status IN ('FAILED','BLOCKED','SUPERSEDED') THEN 'FAILED'
            WHEN j.status='QUEUED' THEN 'QUEUED'
            ELSE 'PROCESSING'
       END AS status,
       coalesce(q.error_code, g.error_code, a.error_code) AS error_code
FROM app.workbook_batch_step st
JOIN LATERAL (
    SELECT i.ingestion_job_id,i.status FROM app.ingestion_job i
    WHERE i.root_job_id=st.root_job_id
    ORDER BY i.ingestion_job_id DESC LIMIT 1
) j ON true
LEFT JOIN LATERAL (
    SELECT s.status,s.error_code,s.result FROM app.auto_pipeline_job s
    WHERE s.ingestion_job_id=j.ingestion_job_id ORDER BY s.created_at DESC LIMIT 1
) a ON true
LEFT JOIN LATERAL (
    SELECT gg.job_id,gg.status,gg.error_code FROM app.gold_job gg
    WHERE gg.silver_snapshot_id=a.result->'publication'->>'snapshot_id'
    ORDER BY gg.created_at DESC LIMIT 1
) g ON true
LEFT JOIN app.gold_sync_job q ON q.gold_job_id=g.job_id;

COMMIT;
