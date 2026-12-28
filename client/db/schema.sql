CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS telemetry (
    time TIMESTAMPTZ NOT NULL,
    dev_eui TEXT NOT NULL,
    payload JSONB NOT NULL,
    rssi INT,
    snr FLOAT,
    app_id TEXT,
    event_type TEXT NOT NULL
);

SELECT create_hypertable('telemetry', 'time', if_not_exists => TRUE);

CREATE INDEX IF NOT EXISTS telemetry_dev_eui_time_idx
    ON telemetry (dev_eui, time DESC);

-- Filtro dominante da leitura REST/WS: WHERE app_id = $2 ORDER BY time DESC.
CREATE INDEX IF NOT EXISTS telemetry_app_id_time_idx
    ON telemetry (app_id, time DESC);

DO $$
BEGIN
    IF to_regclass(
        format('%I.telemetry_dedup_idx', current_schema())
    ) IS NULL THEN
        EXECUTE format(
            'CREATE UNIQUE INDEX IF NOT EXISTS telemetry_dedup_idx '
            'ON %I.telemetry (app_id, dev_eui, time, event_type)',
            current_schema()
        );
    END IF;
END $$;

-- Motor de regras (#94): regras avaliadas a cada telemetria inserida.
-- O operador é restrito na origem; o motor ainda revalida contra a whitelist
-- antes de montar a expressão avaliada pelo asteval.
CREATE TABLE IF NOT EXISTS rules (
    id UUID PRIMARY KEY,
    app_id TEXT NOT NULL,
    sensor_field TEXT NOT NULL,
    operator TEXT NOT NULL CHECK (
        operator IN ('==', '!=', '>=', '<=', '>', '<')
    ),
    threshold DOUBLE PRECISION NOT NULL,
    action_type TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rules_app_id_idx ON rules (app_id);

-- Webhooks persistidos no banco do tenant. UUIDs soltos, sem FKs para as
-- tabelas do plano de controle (application/api_credentials).
CREATE TABLE IF NOT EXISTS webhook_endpoints (
    id UUID PRIMARY KEY,
    application_id UUID NOT NULL,
    credential_id UUID NULL,
    url TEXT NOT NULL,
    secret BYTEA NOT NULL,
    secret_key_id TEXT NULL,
    secret_provider TEXT NULL,
    secret_version INTEGER NOT NULL DEFAULT 1 CHECK (secret_version >= 1),
    previous_secret BYTEA NULL,
    previous_secret_key_id TEXT NULL,
    previous_secret_version INTEGER NULL,
    previous_secret_expires_at TIMESTAMPTZ NULL,
    events JSONB NOT NULL DEFAULT '["up"]'::jsonb,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_webhook_endpoints_previous_window CHECK (
        previous_secret IS NULL
        OR previous_secret_expires_at IS NOT NULL
    )
);

-- Expansão idempotente para bancos existentes (expand/contract).
ALTER TABLE webhook_endpoints
    ADD COLUMN IF NOT EXISTS secret_key_id TEXT NULL;
ALTER TABLE webhook_endpoints
    ADD COLUMN IF NOT EXISTS secret_provider TEXT NULL;
ALTER TABLE webhook_endpoints
    ADD COLUMN IF NOT EXISTS secret_version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE webhook_endpoints
    ADD COLUMN IF NOT EXISTS previous_secret BYTEA NULL;
ALTER TABLE webhook_endpoints
    ADD COLUMN IF NOT EXISTS previous_secret_key_id TEXT NULL;
ALTER TABLE webhook_endpoints
    ADD COLUMN IF NOT EXISTS previous_secret_version INTEGER NULL;
ALTER TABLE webhook_endpoints
    ADD COLUMN IF NOT EXISTS previous_secret_expires_at TIMESTAMPTZ NULL;

CREATE INDEX IF NOT EXISTS webhook_endpoints_application_enabled_idx
    ON webhook_endpoints (application_id, enabled);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id BIGSERIAL PRIMARY KEY,
    webhook_id UUID NOT NULL,
    application_id UUID NOT NULL,
    event_id UUID NOT NULL,
    event_type VARCHAR(32) NOT NULL,
    status VARCHAR(16) NOT NULL,
    attempts SMALLINT NOT NULL DEFAULT 0,
    last_status_code INTEGER NULL,
    last_error TEXT NULL,
    next_attempt_at TIMESTAMPTZ NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ NULL,
    payload JSONB NULL,
    replay_id UUID NULL,
    replay_of_id BIGINT NULL,
    replay_idempotency_key TEXT NULL
);

ALTER TABLE webhook_deliveries
    ADD COLUMN IF NOT EXISTS payload JSONB NULL;
ALTER TABLE webhook_deliveries
    ADD COLUMN IF NOT EXISTS replay_id UUID NULL;
ALTER TABLE webhook_deliveries
    ADD COLUMN IF NOT EXISTS replay_of_id BIGINT NULL;
ALTER TABLE webhook_deliveries
    ADD COLUMN IF NOT EXISTS replay_idempotency_key TEXT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS webhook_deliveries_replay_idempotency_uidx
    ON webhook_deliveries
        (application_id, webhook_id, replay_idempotency_key)
    WHERE replay_idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS webhook_deliveries_replay_idx
    ON webhook_deliveries (application_id, webhook_id, replay_of_id);

CREATE INDEX IF NOT EXISTS webhook_deliveries_webhook_created_idx
    ON webhook_deliveries (webhook_id, created_at DESC);

CREATE INDEX IF NOT EXISTS webhook_deliveries_application_created_idx
    ON webhook_deliveries (application_id, created_at DESC);

CREATE INDEX IF NOT EXISTS webhook_deliveries_retry_pending_idx
    ON webhook_deliveries (next_attempt_at)
    WHERE status IN ('pending', 'failed');

-- Retenção e compressão da hypertable telemetry (#449). Defaults equivalentes
-- ao plano conservador (`free`); o telemetry_edge ajusta via alter_job conforme
-- o plano do tenant. Mantenha em sincronia com
-- telemetry_edge.schema.ensure_retention_policy.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM timescaledb_information.hypertables
        WHERE hypertable_schema = current_schema()
          AND hypertable_name = 'telemetry'
          AND compression_enabled
    ) THEN
        ALTER TABLE telemetry SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = 'app_id,dev_eui',
            timescaledb.compress_orderby = 'time DESC'
        );
    END IF;
END $$;

SELECT add_compression_policy(
    'telemetry',
    compress_after => INTERVAL '7 days',
    if_not_exists => TRUE
);

SELECT add_retention_policy(
    'telemetry',
    drop_after => INTERVAL '30 days',
    if_not_exists => TRUE
);
