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
| Entrada | gRPC | `50053` | `SyncRule`/`DeleteRule` do `control_api` (#98/#418); sobe só com `APP_SERVICE_TOKEN` derivado da `APP_ID`. |
| Saída | PostgreSQL/TimescaleDB | `5432` | Pool `asyncpg` (`DB_*`). |

No `client/docker-compose.yml` a porta interna `8000` é publicada em
`127.0.0.1:8011`; o frontend acessa o WebSocket por `WS_BACKEND_URL`.

## Fluxo

```
Mosquitto → routing → RabbitMQ (exchange "linx.telemetry.<app_id>")
          → telemetry_consumer → TimescaleDB
                               ├→ WebSocket (fan-out em memória)
                               └→ motor de regras (tabela `rules`, #94)
```

1. `RabbitConsumer` declara exchange topic, fila e binding
   `application.<APP_ID>.#`, além de DLX/DLQ do tenant.
2. Cada entrega é parseada e validada; envelopes válidos são processados com
   retry e timeout. Envelope com `app_id` diferente do `APP_ID` do pod é
   rejeitado antes de tocar o banco (retry → DLQ do tenant).
3. O handler grava no TimescaleDB via `INSERT ... ON CONFLICT DO NOTHING`
   (idempotente) e, se a linha for nova, difunde o evento aos WebSockets e
   avalia as regras da aplicação.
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
  "ws_connections": 0,
  "rules_evaluated": 0,
  "violations": 0,
  "rule_errors": 0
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
- índice único `(app_id, dev_eui, time, event_type)` que desduplica eventos;
- tabela `rules` (`id`, `app_id`, `sensor_field`, `operator`, `threshold`,
  `action_type`, `created_at`) e índice `(app_id)` para o motor de regras.

`insert_event` retorna `False` para duplicata e não difunde o evento. A leitura
sempre filtra por `app_id`, isolando tenants que compartilhem o banco.

## Motor de regras (#94)

A cada telemetria **inserida** (duplicatas não são reavaliadas), o serviço
avalia as regras da tabela `rules` do banco do tenant e registra cada violação
em log estruturado (`event="rule_violated"`).

Não há `eval` nativo: a expressão avaliada é sempre `value <op> threshold`, com
o operador validado contra a whitelist (`==`, `!=`, `>=`, `<=`, `>`, `<`) e
`value`/`threshold` entregues como símbolos do `asteval.Interpreter`. O payload
nunca é interpolado no código da expressão.

- `sensor_field` é uma **chave direta** do payload (sem caminho aninhado).
- Valores ausentes, `bool`, texto não numérico, `NaN` e `inf` não disparam
  regras; strings numéricas (`"41.5"`) são convertidas.
- A avaliação é **best-effort**: falha de leitura ou de avaliação não derruba a
  ingestão e não envia a mensagem para a DLQ.
- As regras são cacheadas por `RULES_REFRESH_SECONDS`; em falha de banco o
  cache anterior continua valendo e a próxima tentativa respeita
  `RULES_FAILURE_BACKOFF_SECONDS`.
- Regras de outro `app_id` são descartadas (defesa em profundidade).
- Violações aparecem no `/health` (`rules_evaluated`, `violations`,
  `rule_errors`, `alerts_reported`, `alerts_report_failed`) e no log.
- O receptor gRPC (`SyncRule`/`DeleteRule`, #98/#418) valida o Bearer contra
  o `APP_SERVICE_TOKEN` derivado da própria `APP_ID`, faz upsert/delete na
  tabela `rules` do próprio `APP_ID` e invalida o cache, então a mudança vale
  na próxima telemetria sem esperar o TTL. O upsert nunca altera `app_id` e
  rejeita um `rule_id` que pertença a outra aplicação.

## ReportViolation (#419)

Cada violação detectada é enviada ao `ReportViolation` do `control_api`, que
persiste o `Alert` e dispara `email`/`telegram`. O caminho é:

```
telemetria (RabbitMQ) → insert_event → RulesEngine.evaluate_all
  → ReportViolation (gRPC, AGENT_REPORT_TOKEN) → Alert no control_api
```

- O `violation_id` é um UUIDv5 determinístico da mesma chave de deduplicação
  da telemetria (`app_id`, `dev_eui`, `timestamp`, `event_type`) mais a regra.
  Retry/reentrega reenvia o mesmo id e o `control_api` não duplica o alerta.
- O envio é **best-effort**: falha de gRPC ou `Ack(ok=False)` só incrementa
  `alerts_report_failed` e é logado; a ingestão nunca vai para a DLQ por isso.
- Sem `CONTROL_API_GRPC_TARGET` **e** `AGENT_REPORT_TOKEN` o reporter fica
  desligado. Sem mTLS configurado, o token só trafega em plaintext quando
  `CONTROL_API_GRPC_ALLOW_INSECURE=true` (fail closed por default).
- Idempotência e notificação (`Alert.notified`) são responsabilidade do
  `control_api`; ver `linx_core/services/control_api/README.md`.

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
| `RULES_ENABLED` | `true` | Liga o motor de regras (#94). |
| `RULES_REFRESH_SECONDS` | `30.0` | TTL do cache de regras; precisa ser > 0. |
| `RULES_FAILURE_BACKOFF_SECONDS` | `5.0` | Espera antes de nova leitura após falha. |
| `CONTROL_API_GRPC_TARGET` | vazio | `host:porta` do gRPC do `control_api`; vazio desliga o `ReportViolation`. |
| `AGENT_REPORT_TOKEN` | vazio | Token do `ReportViolation` (>= 32 chars, igual ao do `control_api`). |
| `CONTROL_API_GRPC_TIMEOUT_SECONDS` | `5.0` | Timeout de cada `ReportViolation`; precisa ser > 0. |
| `CONTROL_API_GRPC_ALLOW_INSECURE` | `false` | Permite token em canal plaintext (só dev sem mTLS). |
| `CONTROL_API_GRPC_CA_CERT_PATH` | vazio | CA do servidor para mTLS (os três caminhos juntos). |
| `CONTROL_API_GRPC_CERT_CHAIN_PATH` | vazio | Certificado de cliente para mTLS. |
| `CONTROL_API_GRPC_PRIVATE_KEY_PATH` | vazio | Chave privada do cliente para mTLS. |
| `APP_SERVICE_TOKEN` | vazio | Token do receptor gRPC derivado de `APP_ID` + `APP_SERVICE_TOKEN_PEPPER` (`>= 32` chars, sem placeholder); vazio desabilita o servidor (#98/#418/#437). |
| `TENANT_AGENT_GRPC_HOST` | `127.0.0.1` | Bind do receptor gRPC. Use `0.0.0.0` explicitamente em rede interna controlada (Compose). |
| `TENANT_AGENT_GRPC_PORT` | `50053` | Porta do receptor gRPC (`0` escolhe uma porta efêmera). |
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
(insert idempotente, cursor, probe), broadcaster, rotas REST/WS, redação de
ticket, motor de regras (operadores, tipos inválidos, payload hostil,
isolamento por `app_id`, cache/refresh) e a integração do motor no handler
(avalia só quando insere, falha não quebra o `ack`). O teste
`test_isolation_integration.py` (marker `integration`) exige um RabbitMQ real e
é pulado sem as variáveis de ambiente correspondentes.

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
| `src/telemetry_consumer/rules_engine.py` | Motor `asteval` (`Rule`, `RuleViolation`, `RulesEngine`) sem `eval` nativo. |
| `src/telemetry_consumer/rules_repository.py` | Leitura da tabela `rules` por `app_id`, cache TTL e backoff. |
| `src/telemetry_consumer/broadcaster.py` | Fan-out WebSocket em memória. |
| `src/telemetry_consumer/routers/telemetry.py` | Rotas REST `/telemetry` e WS `/ws/telemetry/{app_id}`. |
| `src/telemetry_consumer/log_redaction.py` | Redação do ticket `?ticket=` nos logs. |
| `src/telemetry_consumer/pika_compat.py` | Camada de compatibilidade AMQP sobre Pika. |
