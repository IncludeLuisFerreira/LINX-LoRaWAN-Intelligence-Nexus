# Telemetry Consumer — AMQP → TimescaleDB + REST/WebSocket

Serviço do ambiente isolado do cliente. Consome a telemetria do tenant no
RabbitMQ, persiste no TimescaleDB e expõe leitura por REST e WebSocket. É o
substituto do antigo `tenant_app` no runtime completo do tenant.

Cada instância atende **uma única aplicação** (`APP_ID`): a fila, o exchange, a
DLQ e o escopo das consultas são derivados desse valor, garantindo isolamento
por pod.

## Transporte e portas

| Direção | Transporte | Porta | Uso |
| ------- | ---------- | ----- | --- |
| Entrada | AMQP 0-9-1 | `5672` | Consumo da fila `linx.telemetry.<APP_ID>` (`RABBIT_URL`). |
| Entrada | HTTP/REST | `8000` | `GET /health`, `GET /telemetry` (`HTTP_PORT`). |
| Entrada | WebSocket | `8000` | `WS /ws/telemetry/{app_id}`. |
| Saída | PostgreSQL/TimescaleDB | `5432` | Pool `asyncpg` (`DB_*`). |

No `client/docker-compose.yml` a porta interna `8000` é publicada em
`127.0.0.1:8011`; o frontend acessa o WebSocket por `WS_BACKEND_URL`.

## Fluxo

```
Mosquitto → routing → RabbitMQ (exchange "linx.telemetry.<app_id>")
          → telemetry_consumer → TimescaleDB
                               └→ WebSocket (fan-out em memória)
```

1. `RabbitConsumer` declara exchange topic, fila e binding
   `application.<APP_ID>.#`, além de DLX/DLQ do tenant.
2. Cada entrega é parseada e validada; envelopes válidos são processados com
   retry e timeout.
3. O handler grava no TimescaleDB via `INSERT ... ON CONFLICT DO NOTHING`
   (idempotente) e, se a linha for nova, difunde o evento aos WebSockets.
4. Sucesso → `ack`. Payload inválido ou retries esgotados → publicação na DLQ
   confirmada e então `ack`. Sem confirm da DLQ, a mensagem original fica sem
   `ack` e é reentregue.

## Topologia RabbitMQ

| Recurso | Nome | Tipo |
| ------- | ---- | ---- |
| Exchange | `linx.telemetry.<APP_ID>` | `topic`, durável |
| Fila | `linx.telemetry.<APP_ID>` | durável, binding `application.<APP_ID>.#` |
| DLX | `linx.telemetry.<APP_ID>.dlx` | `direct`, durável |
| DLQ | `linx.telemetry.<APP_ID>.dlq` | durável, routing key igual ao nome |

## Endpoints

| Método | Rota | Descrição |
| ------ | ---- | --------- |
| `GET` | `/health` | Público. `200` quando banco e consumidor AMQP estão OK; caso contrário `503`. |
| `GET` | `/telemetry` | Lista telemetria do `APP_ID`. Requer `X-Service-Token`. |
| `WS` | `/ws/telemetry/{app_id}` | Stream em tempo real. Requer ticket efêmero `?ticket=`. |

### `GET /health`

Resposta:

```json
{
  "status": "ok",
  "db": true,
  "db_ok": true,
  "mqtt": true,
  "rabbitmq_connected": true,
  "processed": 0,
  "failed": 0,
  "dead_lettered": 0,
  "reconnects": 0,
  "last_processed_at": null,
  "ws_connections": 0
}
```

`mqtt`/`rabbitmq_connected` refletem a conexão AMQP (nome herdado do contrato
anterior). `db_ok` é alias de `db`. O health tenta recuperar o pool e, se o
`SELECT 1` do pool falhar, usa uma conexão dedicada (`probe_db`) para evitar
falso negativo por saturação. O `last_error` interno não é exposto.

### `GET /telemetry`

| Query | Default | Regras |
| ----- | ------- | ------ |
| `dev_eui` | — | Filtro opcional por dispositivo. |
| `limit` | `100` | Limitado ao intervalo `1..1000`. |
| `before` | — | Cursor de paginação: timestamp ISO ou token composto `time\|dev_eui\|event_type`. Valor inválido → `422`. |

Resposta: `{ "items": [...], "next_cursor": "<token>|null" }`, ordenada por
`time DESC, dev_eui, event_type`. Cada item traz `time`, `dev_eui`, `payload`,
`rssi`, `snr`, `app_id`, `event_type`.

Credencial: header `X-Service-Token` igual a `TELEMETRY_SERVICE_TOKEN`
(comparação em tempo constante). Token ausente/errado → `401`; banco
indisponível → `503`. Este token é do serviço de telemetria, **distinto** do
token do plano de controle.

### `WS /ws/telemetry/{app_id}`

O browser obtém um ticket efêmero em `POST /auth/ws-ticket` do `identity_api` e
o envia em `?ticket=`. O serviço valida localmente com `JWT_PUBLIC_KEY`:

- algoritmo `RS256`, issuer `linx-identity-api`, audience `linx-telemetry`;
- claims obrigatórias `exp`, `sub`, `type`, `iss`, `aud`, `app_id`;
- `type == "ws"` e `app_id` igual ao da URL;
- `app_id` da URL igual a `APP_ID` do pod.

Falhas fecham com `4401` (ticket ausente/inválido) ou `1008` (`app_id` diverge
do pod). O socket só é registrado no broadcaster depois da autenticação. O
ticket é redigido dos logs (`log_redaction`).

## Banco de dados

Schema em [`client/db/schema.sql`](../../db/schema.sql), montado no
`/docker-entrypoint-initdb.d` do TimescaleDB:

- hypertable `telemetry` (`time`, `dev_eui`, `payload`, `rssi`, `snr`,
  `app_id`, `event_type`);
- índice `(app_id, time DESC)` para a leitura dominante;
- índice único `(app_id, dev_eui, time, event_type)` que desduplica eventos.

`insert_event` retorna `False` para duplicata e não difunde o evento. A leitura
sempre filtra por `app_id`, isolando tenants que compartilhem o banco.

## Configuração

| Variável | Default | Descrição |
| -------- | ------- | --------- |
| `APP_ID` | `app-abc123` | Aplicação atendida (exchange, fila, DLQ, escopo). |
| `RABBIT_URL` | **obrigatório** | URL AMQP. Rejeita vazio e `guest:guest`. |
| `RABBIT_PREFETCH_COUNT` | `10` | Prefetch do consumidor. |
| `RABBIT_CONNECT_MAX_ATTEMPTS` | `5` | Tentativas de conexão AMQP. |
| `RABBIT_CONNECT_BACKOFF_SECONDS` | `1.0` | Espera entre tentativas. |
| `CONSUMER_MAX_RETRIES` | `3` | Retries por mensagem antes da DLQ (total = 1 + N). |
| `CONSUMER_RETRY_BACKOFF_SECONDS` | `1.0` | Backoff inicial de processamento. |
| `CONSUMER_RETRY_BACKOFF_MAX_SECONDS` | `30.0` | Teto do backoff de processamento. |
| `CONSUMER_HANDLER_TIMEOUT_SECONDS` | `30.0` | Timeout do handler por tentativa. |
| `TELEMETRY_SERVICE_TOKEN` | **obrigatório** | Token do REST `/telemetry`; rejeita placeholders. |
| `JWT_PUBLIC_KEY` | vazio | Chave pública RS256 dos tickets WS. Vazio → WS sempre `4401`. |
| `DB_HOST` | `timescaledb` | Host do TimescaleDB. |
| `DB_PORT` | `5432` | Porta do TimescaleDB. |
| `DB_USER` | `tenant` | Usuário do banco. |
| `DB_PASSWORD` | **obrigatório** | Senha do banco; rejeita vazio/placeholder. |
| `DB_NAME` | `tenantdb` | Nome do banco. |
| `HTTP_HOST` | `0.0.0.0` | Bind do Uvicorn. |
| `HTTP_PORT` | `8000` | Porta HTTP. |

Valores de placeholder (`changeme`, `change-me`, `password`, `secret`, `todo`)
são rejeitados no startup para `DB_PASSWORD` e `TELEMETRY_SERVICE_TOKEN`.

## Como rodar

```bash
cd client/services/telemetry_consumer
poetry install
task run          # uvicorn telemetry_consumer.app:app --host 0.0.0.0 --port 8000
task run_reload   # uvicorn --reload
```

Verificação:

```bash
curl http://localhost:8000/health
```

## Como testar

```bash
task test    # lint + pytest --cov + coverage
task lint    # black + isort + mypy + flake8
```

Cobrem app/lifespan/health, consumer (retry, DLQ, reconexão, timeout), db
(insert idempotente, cursor, probe), broadcaster, rotas REST/WS e redação de
ticket. O teste `test_isolation_integration.py` (marker `integration`) exige um
RabbitMQ real e é pulado sem as variáveis de ambiente correspondentes.

## Docker

O contexto de build é a raiz do repositório (path dependency
`linx_core/shared`):

```bash
docker build -f client/services/telemetry_consumer/Dockerfile -t telemetry-consumer .
docker run --rm -p 8000:8000 --env-file .env telemetry-consumer
```

O compose local (`client/docker-compose.yml`) sobe `timescaledb` +
`telemetry_consumer` + `frontend` + borda `frontend-tls`.

## Estrutura

| Arquivo | Responsabilidade |
| ------- | ---------------- |
| `src/telemetry_consumer/app.py` | `create_app`, lifespan (pool + consumer) e `/health`. |
| `src/telemetry_consumer/config.py` | `ConsumerSettings`, validação de segredos e nomes derivados do `APP_ID`. |
| `src/telemetry_consumer/consumer.py` | `RabbitConsumer` com retry, DLQ e thread dedicada. |
| `src/telemetry_consumer/db.py` | Pool `asyncpg`, `insert_event`, `fetch_telemetry`, cursor, ping/probe. |
| `src/telemetry_consumer/broadcaster.py` | Fan-out WebSocket em memória. |
| `src/telemetry_consumer/routers/telemetry.py` | Rotas REST `/telemetry` e WS `/ws/telemetry/{app_id}`. |
| `src/telemetry_consumer/log_redaction.py` | Redação do ticket `?ticket=` nos logs. |
| `src/telemetry_consumer/pika_compat.py` | Camada de compatibilidade AMQP sobre Pika. |
