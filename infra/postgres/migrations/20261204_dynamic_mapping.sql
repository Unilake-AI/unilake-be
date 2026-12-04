BEGIN;

CREATE TABLE IF NOT EXISTS app.import_mapping_revision (
    dataset_id BIGINT NOT NULL REFERENCES app.dataset(dataset_id),
    department_id BIGINT REFERENCES app.department(department_id),
    domain VARCHAR(50) NOT NULL,
    source_system_id BIGINT NOT NULL REFERENCES app.source_system(source_system_id),
    source_type VARCHAR(20) NOT NULL CHECK (source_type IN ('CSV', 'EXCEL')),
    workflow VARCHAR(100) NOT NULL,
    contract_fingerprint CHAR(64) NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    configuration JSONB NOT NULL CHECK (jsonb_typeof(configuration) = 'object'),
    changed_by VARCHAR(100) NOT NULL,
    change_reason VARCHAR(300) NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (dataset_id, source_type, workflow, contract_fingerprint, revision)
);

COMMIT;
