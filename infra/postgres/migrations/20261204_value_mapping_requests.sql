BEGIN;

CREATE TABLE IF NOT EXISTS app.value_mapping_request (
    request_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id BIGINT NOT NULL REFERENCES app.dataset(dataset_id),
    source_type VARCHAR(20) NOT NULL CHECK (source_type IN ('CSV', 'EXCEL')),
    workflow VARCHAR(100) NOT NULL,
    scope JSONB NOT NULL,
    field VARCHAR(100) NOT NULL,
    value_key TEXT NOT NULL,
    source_value VARCHAR(500) NOT NULL,
    target_value VARCHAR(500) NOT NULL,
    requested_by VARCHAR(100) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    status VARCHAR(20) NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
    reviewed_by VARCHAR(100),
    reviewed_at TIMESTAMPTZ,
    review_note VARCHAR(300),
    revision INTEGER
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_value_mapping_request_pending
ON app.value_mapping_request (dataset_id, source_type, workflow, scope, field, md5(value_key), requested_by)
WHERE status = 'PENDING';

COMMIT;
