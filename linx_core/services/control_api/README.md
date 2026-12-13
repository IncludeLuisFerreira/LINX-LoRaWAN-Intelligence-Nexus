# control_api

Serviço do **plano de controle** do linx_core: dono do catálogo (tenants,
aplicações, dispositivos, device profiles, regras, alertas, jobs, webhooks e
credenciais de API externa). Expõe REST (FastAPI) e um servidor gRPC no mesmo
processo. Fala com ChirpStack, RabbitMQ, Mosquitto, o `notifications_api` e o
`docker_provisioner`.

- Pacote: `control_api`
- REST interna: `8000` (no Compose publicada em `127.0.0.1:8002`)
- gRPC interna: `50051` (`expose`, nunca `ports`)
- Migrations Alembic próprias: `migrations/` (`alembic_version_control_api`)

## Estrutura

```
control_api/
├── Dockerfile
├── docker-entrypoint.sh
├── alembic.ini
├── migrations/                 # tabela rule (+ demais do plano de controle)
├── src/control_api/
│   ├── main.py                 # create_app, lifespan, gRPC
│   ├── config.py               # ControleSettings (fail-closed)
│   ├── auth.py / authorization.py / require_scope.py   # JWT + RBAC + scopes
│   ├── grpc_server.py          # AgentBridge: apenas ReportViolation (SyncRule/ingest = UNIMPLEMENTED)
│   ├── grpc_client.py          # cliente DockerProvisioner (delete de app)
│   ├── chirpstack.py           # integração ChirpStack (gRPC)
│   ├── rabbitmq_client.py      # provisionamento de credencial/vhost
│   ├── mqtt_admin.py           # isolamento Mosquitto por tenant
│   ├── notifications_client.py # dispara alertas no notifications_api
│   ├── sync.py                 # loop de sincronização de regras
│   ├── services/               # regras de domínio (device, downlink, ...)
│   └── routes/
│       ├── rules.py            # /api/v1/rules
│       ├── tenant.py           # /api/v1/tenant (CRUD)
│       ├── membership.py       # vínculos usuário/tenant
│       ├── application.py      # /api/v1/tenant/{id}/applications
│       ├── application_status.py
│       ├── devices.py          # /api/v1/devices
│       ├── device_profile.py   # /api/v1/device-profile
│       ├── downlinks.py        # /api/v1/downlinks
│       ├── alerts.py           # /api/v1/alerts
│       ├── jobs.py             # /api/v1/tenant/{id}/jobs
│       ├── api_credentials.py  # api-keys (API externa #375)
│       ├── webhooks.py         # /internal/v1 (proxy do integration_edge)
│       ├── webhooks_jwt.py     # /api/v1/tenant/... (JWT)
│       ├── internal.py         # /internal/v1/apps/...
│       ├── internal_credentials.py
│       ├── network_connections.py  # conexões southbound (#376)
│       └── external/           # /api/v1/ext/v1 (API externa #367)
└── tests/
```

## REST — grupos de rotas

| Grupo | Prefixo | Destaque |
| ----- | ------- | -------- |
| Regras | `/api/v1/rules` | Persiste regra e replica aos tenants via `SyncRule` (retry com backoff). |
| Tenants | `/api/v1/tenant` | CRUD + provisionamento (ChirpStack + banco). |
| Members | `/api/v1/tenant/{id}/members` | Vínculos usuário/tenant (admin-only). |
| Applications | `/api/v1/tenant/{id}/applications` | CRUD, `provision`, `status`; enfileira job. |
| Devices | `/api/v1/devices` | CRUD; criptografa `app_key` (AES-256-GCM); provisiona no ChirpStack. |
| Device profile | `/api/v1/device-profile` | Lista device profiles do tenant. |
| Downlinks | `/api/v1/downlinks` | Enfileira downlink para um device. |
| Alerts | `/api/v1/alerts` | Consulta alertas persistidos. |
| Jobs | `/api/v1/tenant/{id}/jobs/{job_id}` | Status do job de provisionamento. |
| API keys | `/api/v1/tenant/{id}/applications/{id}/api-keys` | Cria/lista/rotaciona/remove credenciais da API externa. |
| Webhooks (JWT) | `/api/v1/tenant/{id}/applications/{id}/webhooks` | Config e log de entregas. |
| Network connections | `/api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections` (POST/GET; `DELETE .../{connection_id}`; `POST .../{connection_id}/rotate-ingest-token`) | Conexões southbound (#376). O espelho `/api/v1/ext/v1/apps/{app_id}/network-connections` (scopes `network:read`/`network:write`) existe no `control_api`, mas o gateway não o roteia. |
| Internos | `/internal/v1/...` | Chamados pelo `integration_edge` via `X-Edge-Service-Token` (apps, devices, alerts, downlinks, webhooks, credenciais). |
| Externos | `/api/v1/ext/v1/...` | API externa headless (OpenAPI público dedicado). |
| Health | `/health` | Health check do banco. |

Autorização por tenant via claims `tenant:<id>:read`/`tenant:<id>:admin`.
As rotas `/internal/v1/...` exigem `X-Edge-Service-Token` (o par de
`EDGE_SERVICE_TOKEN`, distinto do `X-Service-Token` legado); as rotas de
serviço antigas seguem aceitando `X-Service-Token`. A API externa usa scopes
(`apps:read`, `devices:write`, `telemetry:read`, ...).

## gRPC (porta 50051)

Contrato `AgentBridge` (`proto/linx_agent.proto`):

| RPC | Direção | Uso |
| --- | ------- | --- |
| `ReportViolation` | Client Agent → control_api | Persiste `Alert` e dispara notificação. Exige `AGENT_REPORT_TOKEN` e (em produção) mTLS. |
| `SyncRule` | control_api → tenant (cliente) | Emissão de regras; **não** é servida neste processo (responde `UNIMPLEMENTED`). |
| `GetAppConfig`, `IngestTelemetry` | — | Respondem `UNIMPLEMENTED` (depreciados). |

## Configuração (principais variáveis)

| Variável | Uso |
| -------- | --- |
| `DATABASE_URL` | Postgres (obrigatória). |
| `JWT_PUBLIC_KEY` | Chave pública RSA para validar access JWT. |
| `APP_KEY_ENCRYPTION_KEY` | AES-256-GCM de `devices.app_key` (mesmo valor do `identity_api`). |
| `APP_SERVICE_TOKEN_PEPPER` | Deriva o `APP_SERVICE_TOKEN` por aplicação. |
| `CHIRPSTACK_HOST` / `CHIRPSTACK_API_TOKEN` / `CHIRPSTACK_USE_TLS` | Integração ChirpStack (TLS obrigatório em produção). |
| `RABBITMQ_MANAGEMENT_URL` / `RABBITMQ_TENANT_SECRET` / `RABBITMQ_AMQP_HOST` | Credencial e vhost por tenant. |
| `MOSQUITTO_*` | Isolamento MQTT por tenant (host vazio desabilita). |
| `GRPC_ENABLED` / `GRPC_HOST` / `GRPC_PORT` | Servidor gRPC e mTLS (`GRPC_*_PATH`). |
| `AGENT_REPORT_TOKEN` | Bearer do `ReportViolation` (em `control_api.env`). |
| `PROVISIONER_GRPC_HOST` / `PROVISIONER_SERVICE_TOKEN` | Deprovisionamento no delete da aplicação. |
| `NOTIFICATIONS_API_URL` / `NOTIFICATIONS_SERVICE_TOKEN` | Wiring de alertas. |
| `LINX_KEY_PEPPER` / `LINX_ENCRYPTION_KEY` / `EXT_REDIS_URL` | API externa: hash/criptografia de chaves e cache/rate limit. |
| `EDGE_SERVICE_TOKEN` | Token de serviço do `integration_edge` (distinto dos demais). |
| `RULE_SYNC_*` | Loop de sincronização de regras (intervalo, backoff, tentativas). |

## Execução

```bash
poetry install
poetry run alembic -c alembic.ini upgrade head
poetry run uvicorn control_api.main:app --port 8002      # REST
# gRPC sobe no lifespan quando GRPC_ENABLED=true (porta 50051)
```

## Testes

```bash
poetry run pytest    # exige Postgres com as duas cadeias de migration
```
