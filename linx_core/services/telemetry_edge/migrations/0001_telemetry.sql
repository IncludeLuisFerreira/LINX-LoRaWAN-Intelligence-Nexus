-- Store central de telemetria do telemetry-edge (#367, spec §4.4).
-- TimescaleDB central: uma tabela para toda a plataforma, particionada por
-- tempo e isolada logicamente por app_id.

CREATE TABLE IF NOT EXISTS telemetry (
    time TIMESTAMPTZ NOT NULL,
    app_id TEXT NOT NULL,
    dev_eui TEXT NOT NULL,
    payload JSONB NOT NULL,
    rssi INT,
    snr FLOAT,
    event_type TEXT NOT NULL
);

SELECT create_hypertable('telemetry', 'time', if_not_exists => TRUE);

-- Dedup por entrega repetida do broker (a PK lógica do evento).
CREATE UNIQUE INDEX IF NOT EXISTS telemetry_dedup_idx
    ON telemetry (app_id, dev_eui, time, event_type);

CREATE INDEX IF NOT EXISTS telemetry_app_dev_time_idx
    ON telemetry (app_id, dev_eui, time DESC);

CREATE INDEX IF NOT EXISTS telemetry_app_time_idx
    ON telemetry (app_id, time DESC);

-- Retenção documentada (90 dias). Aplicar via job/migração operacional:
-- SELECT add_retention_policy('telemetry', INTERVAL '90 days');
