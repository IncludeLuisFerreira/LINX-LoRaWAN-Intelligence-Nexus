# telemetry_edge

Caminho central de **telemetria** (#367): consome o stream agregado do RabbitMQ,
grava no store central (TimescaleDB), faz fan-out por aplicação (SSE) e entrega
webhooks (com retry). É o backend de telemetria por trás do `integration_edge`.

- Pacote: `telemetry_edge`
- Porta HTTP interna: `8000` (no Compose publicada em `127.0.0.1:8013`)
- Prefixos: `/internal/v1` (via proxy do edge) e `/api/v1/ext/v1` (alias público)
- Não usa o Postgres por-aplicação; usa o TimescaleDB central e um Postgres
  principal só para endpoints/entregas de webhook.

## Estrutura

```
telemetry_edge/
├── Dockerfile
├── docker-entrypoint.sh
├── migrations/
├── pyproject.toml
├── src/telemetry_edge/
│   ├── main.py             # FastAPI + lifespan (consumer, fanout, workers)
│   ├── auth.py             # valida X-Edge-Service-Token / API key / ticket
│   ├── consumer.py         # consome a fila central do RabbitMQ
│   ├── store.py            # TelemetryStore (TimescaleDB)
│   ├── fanout.py           # fan-out por app (Redis) para os streams SSE
│   ├── stream.py           # SSE + emissão de ticket
│   ├── history.py          # consultas históricas
│   ├── webhook_dispatch.py # worker de entrega de webhooks
│   ├── webhook_delivery.py # HTTP assinado
│   ├── webhook_retry.py    # executor de retries
│   ├── models.py           # modelos do store
│   └── config.py           # Settings
└── tests/
```

## Rotas

| Método | Rota (sob `/internal/v1` e `/api/v1/ext/v1`) | Descrição |
| :----: | --- | --------- |
| `GET` | `/apps/{app_id}/stream` | Stream SSE da aplicação (ticket ou Bearer). |
| `POST` | `/apps/{app_id}/stream/tickets` | Emite ticket efêmero (browser). |
| `GET` | `/apps/{app_id}/telemetry` | Consulta histórica da aplicação. |
| `GET` | `/apps/{app_id}/devices/{dev_eui}/telemetry` | Histórico por device. |

As rotas acima existem sob `/internal/v1` e `/api/v1/ext/v1`. `/healthz` e
`/readyz` são **root-level** (fora desses prefixos), usados pelos probes.
`/readyz` valida o store.

## Schema

`migrations/0001_telemetry.sql` documenta o schema do store, mas o
`TelemetryStore.init_schema()` (no lifespan) já cria as tabelas em runtime;
a migration é útil para provisionar o TimescaleDB fora do processo.

## Fluxo

1. `TelemetryConsumer` consome `CENTRAL_QUEUE_NAME` do RabbitMQ central.
2. Cada item é gravado no store (TimescaleDB); se inserido, é publicado no
   fan-out (Redis) para os streams SSE.
3. O worker de webhooks drena as listas de fan-out e entrega HTTP assinado,
   persistindo o estado no Postgres principal; retries rodam em executor
   dedicado.

## Configuração

| Variável | Default | Uso |
| -------- | ------- | --- |
| `RABBIT_URL` | — | Broker central (obrigatória). |
| `RABBIT_EXCHANGE_PREFIX` | `linx.telemetry` | Prefixo das exchanges. |
| `CENTRAL_QUEUE_NAME` | `linx.telemetry.central` | Fila central. |
| `TELEMETRY_STORE_URL` | — | TimescaleDB central (obrigatória). |
| `TELEMETRY_STORE_SCHEMA` | `public` | Schema do store. |
| `WEBHOOK_DB_URL` | — | Postgres principal para webhooks. |
| `EXT_REDIS_URL` | `redis://redis:6379/3` (Compose) | Redis de fan-out/tickets. Compose usa DB 3; o default local do código é `localhost:6379/0` — defina explicitamente. |
| `EDGE_SERVICE_TOKEN` | — | Revalida a identidade vinda do edge (vem de `control_api.env`; o Compose o injeta aqui). |
| `STREAM_TICKET_SECRET` / `STREAM_TICKET_TTL_SECONDS` | — / `60` | Ticket do SSE; se vazio, cai para `EDGE_SERVICE_TOKEN`. |
| `HTTP_HOST` / `HTTP_PORT` | `0.0.0.0` / `8000` | Bind HTTP. |

## Execução

```bash
poetry install
poetry run uvicorn telemetry_edge.main:app --port 8013
```

> Precisa de `EDGE_SERVICE_TOKEN` do `control_api.env` (não do `.env`):
> `set -a; . ../../control_api.env; set +a`.

## Testes

```bash
poetry run pytest
```
