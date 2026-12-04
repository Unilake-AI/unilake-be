BEGIN;

CREATE TABLE IF NOT EXISTS app.value_mapping_request_read (
    app_user_id BIGINT NOT NULL REFERENCES app.app_user(app_user_id),
    request_id BIGINT NOT NULL REFERENCES app.value_mapping_request(request_id),
    read_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (app_user_id, request_id)
);

COMMIT;
