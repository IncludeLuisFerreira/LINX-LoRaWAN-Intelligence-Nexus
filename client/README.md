# Client — ambiente isolado do tenant

Componentes executados no lado do cliente, um ambiente por aplicação:

| Caminho | Papel | Documentação |
| ------- | ----- | ------------ |
| `frontend/` | Dashboard web React 19 + Vite + TypeScript + Tailwind. | [`frontend/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/client/frontend/README.md) |
| `services/telemetry_consumer/` | FastAPI: ingestão AMQP + leitura REST/WebSocket sobre TimescaleDB. | [`services/telemetry_consumer/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/client/services/telemetry_consumer/README.md) |
| `tenant_app/` | Imagem mínima provisionada por aplicação (validação do provisioner). | [`tenant_app/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/client/tenant_app/README.md) |
| `db/schema.sql` | Schema TimescaleDB (hypertable `telemetry`). | — |
| `docker-compose.yml` | Stack local: TimescaleDB + telemetry_consumer + frontend + borda TLS. | — |

A topologia completa (Postgres/MySQL, RabbitMQ, Mosquitto, `routing`) sobe pelo compose de `linx_core/`.

## Fluxo de telemetria

```
ChirpStack → Mosquitto → routing
           → RabbitMQ (exchange topic "linx.telemetry.<APP_ID>")
           → telemetry_consumer → TimescaleDB
                                └→ WebSocket /ws/telemetry/{app_id}
```

O `telemetry_consumer` declara o exchange, a fila `linx.telemetry.<APP_ID>`
(binding `application.<APP_ID>.#`), a exchange canônica
`linx.telemetry.<APP_ID>.events` e a fila canônica
`linx.telemetry.<APP_ID>.canonical` (binding `tenant.<APP_ID>.canonical`), a DLX
`...dlx` e a DLQ `...dlq` do tenant. Ingestão externa
(canônica) e ChirpStack convergem para o mesmo store local e fan-out.
Envelopes válidos são persistidos de forma idempotente e difundidos aos
WebSockets; payload inválido ou retries esgotados vão para a DLQ. Toda mensagem
recebe `ack` somente após sucesso ou confirmação da DLQ.

## `telemetry_consumer`

| Item | Valor |
| ---- | ----- |
| Porta HTTP/WS | `8000` (compose publica `127.0.0.1:8011`) |
| REST | `GET /health` (público) e `GET /telemetry` (`X-Service-Token`) |
| WebSocket | `WS /ws/telemetry/{app_id}` (ticket efêmero `?ticket=`, JWT `type=ws`) |
| Banco | TimescaleDB via pool `asyncpg` |
| Config | `APP_ID`, `RABBIT_URL`, `DB_*`, `TELEMETRY_SERVICE_TOKEN`, `JWT_PUBLIC_KEY`, `APP_SERVICE_TOKEN` (receptor gRPC) |

`GET /health` retorna `200` apenas com banco e consumidor AMQP OK; qualquer
componente fora responde `503`/`degraded`. `GET /telemetry` aceita `dev_eui`,
`limit` (`1..1000`, default `100`) e `before` (timestamp ou cursor composto) e
retorna `{ items, next_cursor }`.

Detalhes de endpoints, configuração, DLQ, testes e Docker:
[`services/telemetry_consumer/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/client/services/telemetry_consumer/README.md).

## `frontend`

Dashboard React que consome `GET /telemetry` (histórico) e
`WS /ws/telemetry/{app_id}` (tempo real). O access token JWT vive em memória; o
refresh token fica em cookie `httpOnly` do `identity_api`. O nginx interno faz
proxy de `/api/` para `BACKEND_URL` e de `/ws/` para `WS_BACKEND_URL`, sem
injetar token de serviço.

- Login: Auth0 Hosted UI + PKCE; login local opcional via `VITE_DEV_LOGIN`.
- Rotas principais: tenants, applications, devices, users, rules, alerts,
  history, dashboard, onboarding.
- Dev: `npm install && npm run dev` (proxy `/api` e `/ws`).
- Build/serve: `npm run build`; imagem Node → nginx na porta `80`.
- Borda HTTPS: `nginx-tls.conf` + `scripts/frontend-cert.sh` (TLS 1.3).

Detalhes de telas, autenticação, variáveis e deploy:
[`frontend/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/client/frontend/README.md).

## `tenant_app`

Imagem `linx-tenant-app:latest` usada para validar o provisionamento Docker do
Linx Core. Expõe `/health` público e `/info` protegido por `APP_SERVICE_TOKEN`;
o provisioner injeta `APP_ID`, `MQTT_TOPIC`, `DB_PASSWORD` e
`APP_SERVICE_TOKEN`. Não é o runtime completo do tenant.

```bash
make build-tenant-image
```

Detalhes: [`tenant_app/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/client/tenant_app/README.md).

## Banco de dados

Schema idempotente em `db/schema.sql`, montado em
`/docker-entrypoint-initdb.d` do TimescaleDB (volumes novos). Em bancos já
existentes o `telemetry_edge` aplica no startup uma migração idempotente das
tabelas `webhook_endpoints`/`webhook_deliveries`.

| Coluna | Tipo | Descrição |
| ------ | ---- | --------- |
| `time` | `TIMESTAMPTZ` | Timestamp da telemetria (dimensão da hypertable). |
| `dev_eui` | `TEXT` | Identificador LoRaWAN do dispositivo. |
| `payload` | `JSONB` | Payload recebido. |
| `rssi` | `INT` | Intensidade do sinal. |
| `snr` | `FLOAT` | Relação sinal-ruído. |
| `app_id` | `TEXT` | Aplicação no SaaS. |
| `event_type` | `TEXT` | Tipo de evento. |

Índices: `(app_id, time DESC)` para leitura e
`(app_id, dev_eui, time, event_type)` único para deduplicação.

## Rodar e testar

Telemetry consumer:

```bash
cd client/services/telemetry_consumer
poetry install
task run
task test    # lint + pytest --cov
```

Frontend:

```bash
cd client/frontend
npm install
npm run dev
npm test
npm run lint
```

Stack local:

```bash
cd client
cp .env.example .env
docker compose up --build
```

O compose sobe `timescaledb`, `telemetry_consumer`, `telemetry_edge`, `redis`,
`frontend` e `frontend-tls`. O `telemetry_edge` também publica o alias DNS
`telemetry-edge-<APP_ID>` na rede `linx-network`, usado pelo template padrão
`TELEMETRY_EDGE_URL_TEMPLATE=http://telemetry-edge-{app_id}:8000` do
`control_api` para rotear webhooks/API externa por aplicação (sobrescreva o
template no deploy se o DNS do edge for diferente). Variáveis obrigatórias no
`.env`: `APP_ID`, `RABBIT_URL`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`,
`TELEMETRY_SERVICE_TOKEN`, `JWT_PUBLIC_KEY`, `EDGE_SERVICE_TOKEN`,
`CONTROL_API_URL`, `EXT_REDIS_URL`, `EXT_BACKEND_URL` e `BACKEND_URL`; para
HTTPS, `FRONTEND_DOMAIN`, `LE_EMAIL` e `LE_STAGING`.

> `depends_on: condition: service_healthy` exige Docker Compose V2; não é
> compatível com `docker stack deploy` (Swarm).
