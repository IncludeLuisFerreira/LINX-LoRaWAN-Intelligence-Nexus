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

CREATE UNIQUE INDEX IF NOT EXISTS telemetry_dedup_idx
    ON telemetry (app_id, dev_eui, time, event_type);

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
