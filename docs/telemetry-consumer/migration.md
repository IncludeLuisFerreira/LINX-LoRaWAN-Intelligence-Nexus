# Migração do banco — `telemetry_consumer`

Documento de migração para bancos TimescaleDB já existentes que rodavam o antigo
`tenant_app`. O `telemetry_consumer` grava na hypertable `telemetry` com as
colunas `app_id` e `event_type` e um índice único de deduplicação; bancos criados
antes dessa mudança precisam ser migrados **uma vez** antes de subir o serviço.

O esquema canônico é único: `client/db/schema.sql` (os composes que sobem o
TimescaleDB montam esse arquivo). Bancos novos já nascem migrados; o
procedimento abaixo é apenas para bancos existentes.

## Ordem de deploy

1. **Aplicar a migração** no TimescaleDB do tenant (SQL abaixo).
2. **Subir o `telemetry_consumer`** (`client/docker-compose.yml` ou a montagem
   de teste em `tests/integration/telemetry/docker-compose.stack.yml`).

A migração precisa vir antes do serviço: o `insert_event` usa
`ON CONFLICT (app_id, dev_eui, time, event_type)` e falha se o índice único não
existir. Mantenha a fila de auditoria `linx.telemetry.audit` do `routing` ativa
durante a transição para não perder telemetria.

## SQL de migração

O `time` está contido na chave única — requisito do TimescaleDB para índice único
em hypertable. O `app_id` entra na chave para não descartar eventos de
aplicações diferentes que compartilhem `dev_eui`, `time` e `event_type`.

```sql
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS app_id TEXT;
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS event_type TEXT;
UPDATE telemetry SET event_type = 'up' WHERE event_type IS NULL;
ALTER TABLE telemetry ALTER COLUMN event_type SET NOT NULL;

-- Índice antigo (sem app_id), caso exista de uma migração anterior:
DROP INDEX IF EXISTS telemetry_dedup_idx;

-- Se já houver duplicatas (app_id, dev_eui, time, event_type), deduplicar antes:
DELETE FROM telemetry a USING telemetry b
 WHERE a.ctid < b.ctid
   AND a.app_id IS NOT DISTINCT FROM b.app_id
   AND a.dev_eui = b.dev_eui
   AND a.time = b.time
   AND a.event_type = b.event_type;

CREATE UNIQUE INDEX IF NOT EXISTS telemetry_dedup_idx
    ON telemetry (app_id, dev_eui, time, event_type);
```

Índices de leitura (idempotentes, seguros repetir):

```sql
CREATE INDEX IF NOT EXISTS telemetry_dev_eui_time_idx
    ON telemetry (dev_eui, time DESC);

-- Filtro dominante da leitura REST/WS: WHERE app_id = $2 ORDER BY time DESC.
CREATE INDEX IF NOT EXISTS telemetry_app_id_time_idx
    ON telemetry (app_id, time DESC);
```

## Motor de regras (#94)

A partir do motor de regras, o `telemetry_consumer` lê a tabela `rules` do
banco do tenant a cada telemetria inserida (com cache TTL). Bancos existentes
precisam da tabela antes de subir a versão com o motor: sem ela o serviço
**não falha** — a avaliação é best-effort e registra `warning` —, mas nenhuma
regra é avaliada.

```sql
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
```

Verificação:

```sql
SELECT column_name, data_type, is_nullable
FROM information_schema.columns
WHERE table_name = 'rules'
ORDER BY ordinal_position;

SELECT id, app_id, sensor_field, operator, threshold
FROM rules
WHERE app_id = '<APP_ID>';
```

Reversão: `DROP TABLE IF EXISTS rules;` — o motor volta a não avaliar nada e a
ingestão continua funcionando.

> A tabela `rules` pertence ao banco do tenant. A tabela `rule` do plano de
> controle (Postgres do `control_api`) é outra e **não** é lida por este
> serviço; o envio de violações via gRPC é a #95.

## Verificação

```sql
-- colunas esperadas
SELECT column_name, data_type, is_nullable
FROM information_schema.columns
WHERE table_name = 'telemetry'
ORDER BY ordinal_position;

-- índices esperados
SELECT indexname FROM pg_indexes WHERE tablename = 'telemetry';

-- contagem de duplicatas restantes (deve ser 0)
SELECT app_id, dev_eui, time, event_type, count(*)
FROM telemetry
GROUP BY app_id, dev_eui, time, event_type
HAVING count(*) > 1;
```

## Reversão

A migração é aditiva (`app_id`, `event_type`, índice único). Reverter significa
remover as colunas e o índice — não recomendado, pois o `telemetry_consumer`
depende deles:

```sql
DROP INDEX IF EXISTS telemetry_dedup_idx;
ALTER TABLE telemetry DROP COLUMN IF EXISTS event_type;
ALTER TABLE telemetry DROP COLUMN IF EXISTS app_id;
```

> Referência completa do fluxo: `docs/superpowers/specs/2026-10-08-telemetry-consumer-design.md`.

## Retenção, compressão e purge de webhooks (#449)

`client/db/schema.sql` (volume novo) e `telemetry_edge.schema` (startup em
bancos já existentes) aplicam o mesmo DDL na hypertable `telemetry`:

```sql
ALTER TABLE telemetry SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'app_id,dev_eui',
    timescaledb.compress_orderby = 'time DESC'
);
SELECT add_compression_policy('telemetry', compress_after => INTERVAL '7 days', if_not_exists => TRUE);
SELECT add_retention_policy('telemetry', drop_after => INTERVAL '30 days', if_not_exists => TRUE);
```

O plano vem de `Tenant.tags["plan"]` (whitelist fechada: `free`, `standard`,
`pro`; ausente/desconhecido usa o fallback conservador `30/7/7` ou os envs
`RETENTION_DEFAULT_*_DAYS`). O provisionamento injeta `TENANT_PLAN` no
container e o `telemetry_edge` sincroniza mudanças periodicamente via
`GET /internal/v1/applications/{app_id}/retention-policy` (erro preserva o
último plano aplicado). O startup/worker aplica os valores com `alter_job`
idempotente (sem recriar hypertable ou policies).

Para banco existente sem subir o edge, rode o script idempotente:

```bash
python scripts/apply_retention_policy.py --dsn "$TELEMETRY_STORE_URL" \
    --plan standard   # ou TENANT_PLAN=...
```

### Purge de `webhook_deliveries`

O worker do `telemetry_edge` purga em lotes somente entregas terminais
(`status IN ('success','dead')`) com `created_at` além da janela
`webhook_delivery_retention_days` do plano e sem `next_attempt_at` futuro;
`pending`/`failed` e retries agendados nunca são apagados. O ciclo usa uma
conexão dedicada com `pg_try_advisory_lock` por database (e libera em
`finally`), então réplicas concorrentes não duplicam trabalho.

### Impacto em histórico, replay e consultas

- A retenção do TimescaleDB remove **chunks inteiros** antigos: consultas
  REST/SSE/`history` e dashboards fora da janela retornam vazio (não erro).
  Ajuste a janela do plano conforme a necessidade de histórico.
- `app_id` e `dev_eui` continuam nos índices e na chave de segmentação da
  compressão; filtros por `app_id`/`dev_eui` permanecem suportados, com custo
  de descompressão em chunks comprimidos.
- Retenção de chunks e purge de `webhook_deliveries` são **independentes**:
  `webhook_deliveries` é tabela comum (não hypertable/comprimida), então o
  purge não depende de DML em chunk comprimido. Na versão testada
  (`timescaledb:2.13.1-pg14`), compressão tem custo de CPU e chunks
  comprimidos têm restrições de UPDATE/DELETE; por isso o purge só toca a
  tabela comum de webhooks.
- Replay de webhook só funciona para entregas ainda existentes dentro da
  janela de purge; downlinks e telemetria ao vivo não dependem do histórico.
- Compressão/retention policies são catálogo global do TimescaleDB: em testes
  com schemas isolados, remova as policies antes de dropar o schema.

## Migração do broker — isolamento por tenant

A partir do isolamento por tenant, cada aplicação consome do seu próprio exchange
`linx.telemetry.{app_id}` (antes havia um exchange único `linx.telemetry`) com um
usuário RabbitMQ dedicado. Para um tenant que já estava rodando:

1. Provisionar a credencial do tenant (criando a aplicação no `identity_api`,
   que já faz o provisionamento via management API).
2. Criar o exchange `linx.telemetry.{app_id}` (o `routing` o declara sob demanda na
   primeira publicação, e o `telemetry_consumer` também o declara).
3. Re-bindar a fila `linx.telemetry.{app_id}` ao novo exchange
   (`application.{app_id}.#`).
4. Drenar as mensagens em voo da binding antiga e removê-la do exchange único.
5. Trocar o `RABBIT_URL` do `telemetry_consumer` pela URL do tenant
   (`amqp://tenant.{app_id}:{senha}@host:5672/%2f`).

Mantenha a fila de auditoria `linx.telemetry.audit` ativa durante a transição. O
`routing` passa a ligá-la a todos os exchanges de tenant. Detalhes:
`docs/telemetry-consumer/rabbitmq-isolation.md`.
