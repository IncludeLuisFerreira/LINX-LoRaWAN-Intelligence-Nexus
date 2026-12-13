# telemetry_edge

Caminho central de **telemetria**: consome o stream agregado do RabbitMQ,
persiste no store central (TimescaleDB), faz fan-out por aplicação para SSE e
entrega webhooks assinados. Serve histórico e emite tickets efêmeros de stream.

## Transporte e porta

| Item | Valor |
| ---- | ----- |
| Framework | FastAPI + Uvicorn (async) |
| Porta interna | `8000` |
| Porta publicada no host (Compose) | `127.0.0.1:8013:8000` |
| Prefixos | `/internal/v1` (borda) e `/api/v1/ext/v1` (alias público direto) |
| Health | `GET /healthz`; readiness `GET /readyz` |

## Responsabilidades

- Consumir a fila central `CENTRAL_QUEUE_NAME` do RabbitMQ.
- Decodificar envelopes com `app_id` **exclusivamente** da routing key.
- Gravar no store central com deduplicação por
  `(app_id, dev_eui, time, event_type)`.
- Publicar no Redis por app: canal SSE e fila de webhooks.
- Servir SSE ao vivo, histórico paginado e tickets efêmeros.
- Entregar webhooks com assinatura HMAC e retry exponencial.
- Persistir configuração/entregas de webhook no Postgres principal.

## Endpoints

As rotas abaixo são montadas nos dois prefixos (`/internal/v1` e
`/api/v1/ext/v1`).

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET` | `/apps/{app_id}/stream` | SSE ao vivo; `Last-Event-ID` faz backfill curto. |
| `POST` | `/apps/{app_id}/stream/tickets` | Emite ticket JWT HS256 (`{ticket, expires_in}`). |
| `GET` | `/apps/{app_id}/telemetry` | Histórico de todos os devices da app. |
| `GET` | `/apps/{app_id}/devices/{dev_eui}/telemetry` | Histórico de um device. |

Parâmetros do histórico: `from`, `to` (ISO-8601), `limit` (máx. 100) e
`before` (cursor `time|dev_eui|event_type`). A resposta traz `items`,
`next_before` e `has_more`.

SSE: `event:` é o `event_type`, `id:` é o cursor
`time|dev_eui|event_type`, e um heartbeat `: ping` mantém a conexão.

## Autenticação

Aceita três caminhos, nesta ordem:

1. **Ticket** (`?ticket=`): JWT HS256 `type=stream`, curto
   (`STREAM_TICKET_TTL_SECONDS`), com escopo da app. Usado pelo browser, que
   não envia header. Assinado com `STREAM_TICKET_SECRET` ou, se vazio,
   `EDGE_SERVICE_TOKEN`.
2. **Headers do `integration_edge`**: `X-Edge-Service-Token` comparado em
   tempo constante + `X-Linx-App-Id` precisa bater com o `app_id` da rota
   (senão `404`).
3. **API key direta**: `Authorization: Bearer linx_live_...` revalidada no
   `control_api` (`/internal/v1/api-credentials/validate`), exigindo
   `telemetry:read`.

A API key nunca é aceita na query string. App divergente responde `404` sem
revelar a existência de outra aplicação.

## Ingestão e store

Routing key esperada:
`application.{app_id}.device.{dev_eui}.{event_type}`. Envelope:

```json
{
  "app_id": "opcional, precisa bater com a routing key",
  "dev_eui": "...",
  "event_type": "up",
  "timestamp": "2026-01-01T00:00:00Z",
  "payload": {},
  "rssi": -90,
  "snr": 7.5,
  "envelope_id": "..."
}
```

O store cria schema/tabela/hypertable de forma idempotente
(`migrations/0001_telemetry.sql`). Duplicatas de entrega são ignoradas
(`ON CONFLICT DO NOTHING`) e só itens novos são publicados no fan-out. A
retenção de 90 dias é documentada na migration, mas aplicada por operação
(`add_retention_policy`).

O fan-out usa Redis:

- canal pub/sub `linx.telemetry.stream.{app_id}` (SSE);
- lista `linx.telemetry.webhooks.{app_id}` (entrega de webhooks).

## Webhooks

- Configuração/entregas ficam no **Postgres principal** (`WEBHOOK_DB_URL`),
  não no TimescaleDB.
- Worker dedicado drena as listas Redis por app e consulta endpoints ativos.
- Filtro por `events` (`*` ou tipo do evento) e `enabled`.
- Assinatura `X-Linx-Signature: t=<unix>,v1=<HMAC-SHA256>` sobre
  `t + "." + corpo`, além de `X-Linx-Event`, `X-Linx-Event-Id` e
  `X-Linx-Delivery`.
- Idempotente por `(webhook_id, event_id)`; retry com backoff
  `5s, 25s, 2m, 10m, 30m, 1h...` até 8 tentativas (`dead` ao esgotar).
- Retries pendentes vivem em sorted set Redis
  `linx.telemetry.webhook.retries` (payload + `next_attempt_at`).
- Falha de webhook nunca interrompe SSE nem o consumidor central.

## Configuração principal

| Variável | Descrição | Default |
| -------- | --------- | ------- |
| `RABBIT_URL` | Broker central. | obrigatório |
| `RABBIT_EXCHANGE_PREFIX` | Prefixo dos exchanges por app. | `linx.telemetry` |
| `CENTRAL_QUEUE_NAME` | Fila central durável. | `linx.telemetry.central` |
| `CENTRAL_EXCHANGES` | CSV de exchanges para bind `#`; vazio confia nas declarações do middleware. | vazio |
| `RABBIT_PREFETCH_COUNT` | Prefetch do consumidor. | `50` |
| `TELEMETRY_STORE_URL` | DSN do TimescaleDB central. | obrigatório |
| `TELEMETRY_STORE_SCHEMA` | Schema do store. | `public` |
| `TELEMETRY_STORE_MIN_SIZE` / `MAX_SIZE` | Pool asyncpg. | `1` / `10` |
| `EXT_REDIS_URL` | Redis de fan-out, retries e tickets. | `redis://localhost:6379/0` |
| `WEBHOOK_DB_URL` | Postgres principal para webhooks. | obrigatório |
| `WEBHOOK_HTTP_TIMEOUT_SECONDS` | Timeout de entrega. | `10` |
| `WEBHOOK_WORKER_POLL_SECONDS` / `BATCH_SIZE` | Worker de despacho. | `1` / `50` |
| `WEBHOOK_RETRY_POLL_SECONDS` / `BATCH_SIZE` | Executor de retry. | `1` / `50` |
| `EDGE_SERVICE_TOKEN` | Token aceito do `integration_edge` e fallback do ticket. | — |
| `STREAM_TICKET_SECRET` | Segredo HMAC do ticket. | fallback `EDGE_SERVICE_TOKEN` |
| `STREAM_TICKET_TTL_SECONDS` | TTL do ticket. | `60` |
| `STREAM_HEARTBEAT_SECONDS` | Intervalo do `: ping`. | `20` |
| `STREAM_RESUME_LIMIT` | Máximo de eventos no backfill. | `50` |
| `CONTROL_API_URL` | Validação de API key no acesso direto. | `http://control_api:8000` |
| `HTTP_HOST` / `HTTP_PORT` | Bind HTTP. | `0.0.0.0` / `8000` |

## Como rodar e testar

```bash
poetry -C services/telemetry_edge install
poetry -C services/telemetry_edge run uvicorn telemetry_edge.main:app --port 8013

docker compose up -d telemetry_edge

poetry -C services/telemetry_edge run pytest
```

No Compose, `TELEMETRY_STORE_URL` aponta para `timescaledb-central`, que vive
na stack de infra fora deste Compose; `WEBHOOK_DB_URL` aponta para o Postgres
local.

## Relações com outros serviços

- **middleware/telemetria**: publica nos exchanges `linx.telemetry.{app_id}`.
- **integration_edge**: proxy de histórico/SSE e das rotas de webhook.
- **control_api**: valida API keys e armazena endpoints/entregas de webhook.
- **RabbitMQ, TimescaleDB, Redis, Postgres**: transporte, store, fan-out e
  configuração de webhooks.
