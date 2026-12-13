# Linx Core

Backend do SaaS **LINX**, organizado como um conjunto de **microserviços de
plano de controle**. Cada serviço tem seu próprio pacote, `pyproject.toml`,
Dockerfile e processo — podendo ser implantado e escalado de forma
independente. O código comum fica na biblioteca compartilhada `linx_shared`.

## Estrutura

```
linx_core/
├── services/
│   ├── identity_api/          # microserviço REST (FastAPI)     → :8000
│   │   ├── pyproject.toml
│   │   ├── Dockerfile
│   │   ├── docker-entrypoint.sh
│   │   ├── migrations/        # Alembic (dono: identity_api)
│   │   ├── src/identity_api/  # main.py + routes/ + security.py + cognito/auth0
│   │   └── tests/
│   ├── control_api/          # plano de controle → :8002, gRPC :50051 (interno)
│   │   ├── pyproject.toml
│   │   ├── Dockerfile
│   │   ├── docker-entrypoint.sh
│   │   ├── alembic.ini
│   │   ├── migrations/        # Alembic (dono: control_api)
│   │   ├── src/control_api/  # main.py + routes/ + sync.py + grpc_server.py
│   │   └── tests/
│   ├── docker_provisioner/    # microserviço gRPC (DockerProvisioner) → :50052
│   │   ├── pyproject.toml
│   │   ├── Dockerfile
│   │   ├── src/docker_provisioner/  # server.py + docker_service.py
│   │   └── tests/
│   ├── jobs_worker/           # worker assíncrono (RabbitMQ) — sem porta HTTP
│   │   ├── pyproject.toml
│   │   ├── Dockerfile
│   │   ├── src/jobs_worker/   # main.py + processor.py + handlers/
│   │   └── tests/
│   ├── jobs_status_worker/    # consumidor de status (RabbitMQ) — sem porta HTTP
│   │   ├── pyproject.toml
│   │   ├── Dockerfile
│   │   ├── src/jobs_status_worker/  # main.py + status.py
│   │   └── tests/
│   ├── notifications_api/     # serviço interno de alertas → :8000 (expose)
│   │   ├── pyproject.toml
│   │   ├── Dockerfile
│   │   ├── src/notifications_api/  # main.py + telegram.py + email.py + dispatch.py
│   │   └── tests/
│   ├── integration_edge/      # borda da API externa headless → :8000 (expose)
│   │   ├── pyproject.toml
│   │   ├── Dockerfile
│   │   ├── src/integration_edge/  # main.py + proxy.py + auth.py + audit.py
│   │   └── tests/
│   └── telemetry_edge/        # telemetria central + SSE + webhooks → :8000 (expose)
│       ├── pyproject.toml
│       ├── Dockerfile
│       ├── migrations/
│       ├── src/telemetry_edge/  # main.py + consumer.py + store.py + stream.py
│       └── tests/
│
├── gateway/                   # nginx da borda (/:8000 no host)
│   ├── nginx.conf
│   └── proxy_common.conf
│
├── shared/                    # biblioteca compartilhada (linx_shared)
│   ├── pyproject.toml
│   └── src/linx_shared/
│       ├── core/config.py     # Settings + require_secret/require_connection_string
│       ├── db/                # engine, SessionLocal, get_db, Base, wait/migration lock
│       ├── models/            # tenant, application(_instance), user, tenant_user, device,
│       │                      # job, job_outbox, api_credential, webhook_*
│       ├── schemas/           # schemas Pydantic da API
│       ├── grpc/              # stubs dos contratos AgentBridge/DockerProvisioner
│       ├── jobs/              # envelope, outbox, repository, consumer, handlers
│       ├── messaging/         # pika adapter, topology, connection manager
│       ├── crypto.py          # AES-256-GCM de devices.app_key
│       ├── api_keys.py        # hash/validação de API keys externas
│       └── app_service_token.py  # deriva o APP_SERVICE_TOKEN por aplicação
│
├── alembic.ini
├── docker-compose.yml         # db + redis + gateway + 6 serviços + workers (RabbitMQ/Timescale externos)
├── scripts/deploy.sh
└── .env.example
```

> Cada serviço e a biblioteca `shared/` têm seu próprio `README.md` na pasta
> correspondente (escopo, rotas/RPCs, configuração, execução e testes).

Arquitetura do fluxo assíncrono de provisionamento:

```
control_api ──(job + outbox)──> Postgres
      │                              │
      │                              └── outbox relay ──> RabbitMQ (linx.jobs.provisioning)
      │                                                        │
      │                                                        └── jobs_worker ──> gRPC ──> docker_provisioner ──> Docker
      │                                                                │
      │                                                                └── status events ──> RabbitMQ (linx.jobs.events → linx.jobs.status)
      │                                                                                      │
      └── GET /jobs/{id} <── Postgres <── estado final <── jobs_status_worker <──────────────┘
```

O `control_api` responde `202 Accepted` sem esperar o container. O
`jobs_worker` consome a fila de comandos, executa o handler e publica eventos
de status na exchange `linx.jobs.events`, que os roteia para a fila
`linx.jobs.status`. O `jobs_status_worker` consome essa fila e persiste o
estado final no Postgres. Mensagens carregam apenas IDs e payload
mínimo — nunca senhas ou tokens.

> O código que antes ficava em `src/linx/` foi redistribuído: o que era comum
> virou `linx_shared`, o REST virou `identity_api` e o plano de controle de
> regras/alertas virou `control_api`. Nenhum serviço importa código do outro.

Fluxo da **API externa headless** (#367):

```
cliente (API key) ──> gateway (:8000) ──> integration_edge
                                              │  auth/escopo/rate limit/auditoria
                                              ├──> control_api (/internal/v1)  REST
                                              └──> telemetry_edge (/internal/v1) história + SSE
                                                         │
                                                         └──RabbitMQ central ──> TimescaleDB (store) ──> fan-out ──> webhooks
```

O `integration_edge` autentica a API key no `control_api`, isola o `app_id`,
aplica escopo e rate limit por credencial e faz proxy para os backends. A
telemetria é consumida pelo `telemetry_edge`, gravada no store central e
entregue por SSE e webhooks (com retry).

## Serviços

### `identity_api` (REST — porta 8000)

Serviço FastAPI com os recursos de identidade/catálogo:

| Método  | Rota                       | Descrição                                          |
| :-----: | -------------------------- | -------------------------------------------------- |
|  `GET`  | `/`                        | Página inicial "Em Construção" (HTML).             |
|  `GET`  | `/health`                  | Health check do banco (`200`/`503`).               |
|  `GET`  | `/docs`                    | Swagger UI.                                        |
|  `GET`  | `/redoc`                   | ReDoc.                                             |
| `POST`  | `/api/v1/tenant/{tenant_id}/invite`         | Gera convite admin-only (TTL 48h).    |

> **Migração #334:** `device-profile` (Fase A), `/api/v1/devices` (Fase B),
> applications/status (Fase C), jobs (Fase D) e tenant/members (Fase E) já
> foram movidos para o `control_api`. O `identity_api` mantém apenas
> identidade (auth/JWT/RBAC, users) e o convite.

### Rate limiting (#79)

O `identity_api` aplica `100/minute` por IP em todas as rotas HTTP e
`10/minute` compartilhado entre `POST /api/v1/auth/login` e
`POST /api/v1/auth/token`. O `/health` é isento para não afetar probes.

- `RATE_LIMIT_STORAGE_URI`: `memory://` em dev/teste; Redis no Compose e no
  K8s. Em produção, `memory://` é rejeitado no startup.
- `RATE_LIMIT_DEFAULT` e `RATE_LIMIT_LOGIN`: limites no formato do `limits`;
  valores inválidos impedem o startup.
- `IDENTITY_API_BIND_IP`: interface de bind da porta 8000 no host. O default
  é `127.0.0.1` (loopback). Só altere se um proxy realmente precisar alcançar
  a API pelo host; nesse caso, mantenha `FORWARDED_ALLOW_IPS` restrito à rede
  do proxy.
- `FORWARDED_ALLOW_IPS`: redes de proxies confiáveis; no Compose o default é
  `172.16.0.0/12` (redes bridge do Docker). Nunca use `*` e não inclua redes
  de clientes.

Verificação rápida:

```bash
for i in $(seq 1 11); do
  curl -s -o /dev/null -w '%{http_code}\n' \
    -X POST http://localhost:8000/api/v1/auth/login \
    -H 'Content-Type: application/json' \
    -d '{"email":"naoexiste@example.com","password":"errada"}'
done
# dez 401 e o 11º 429
```

### Convites de usuário (#80)

`POST /api/v1/tenant/{tenant_id}/invite` exige admin global (JWT) ou
`X-Service-Token`. Gera `invite:{token}` no Redis (`REDIS_URL`, DB 1) com
`{tenant_id, email, role}` e TTL de 48h. A resposta é `{"invite_token": "..."}`;
o frontend monta o link de convite.

### Login federado e sessões

- **Local**: `POST /api/v1/auth/login` (`email`/`password`) emite access JWT
  RS256 e seta o refresh em cookie httpOnly; `/token`, `/refresh` e `/logout`
  completam o ciclo (rotas que usam cookie exigem o header anti-CSRF
  `X-Requested-With`).
- **Cognito** (#347): `/api/auth/login`, `/callback`, `/me` e `/logout` fazem o
  OIDC do site institucional; o signup provisiona o tenant no `control_api`.
  Sem `COGNITO_DOMAIN`/`COGNITO_CLIENT_ID`/`COGNITO_USER_POOL_ID` as rotas
  respondem `503`.
- **Auth0** (#370): a SPA faz Authorization Code + PKCE e troca o `code` em
  `POST /api/v1/auth/auth0/exchange`; o `identity_api` valida o `id_token` e
  devolve um access JWT da plataforma. Sem `AUTH0_*` completo a rota responde
  `503`.
- `POST /api/v1/auth/ws-ticket` emite um ticket efêmero para o browser abrir o
  WebSocket/SSE de telemetria.
- `GET/POST/PATCH/DELETE /api/v1/user[/{user_id}]` é o CRUD de usuários
  (admin JWT ou `X-Service-Token` interno).

### `control_api` (REST — porta 8000 interna, atrás do gateway)

Serviço novo de plano de controle (issue #90). O gateway publica `8000` no
host e roteia `/api/v1/rules`, `/api/v1/device-profile`, `/api/v1/devices`,
`/api/v1/tenant` (CRUD e members), `/api/v1/tenant/{id}/applications` e
`/api/v1/tenant/{id}/jobs` para cá; `/api/v1/auth` e
`/api/v1/tenant/{id}/invite` continuam no `identity_api`.

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `/api/v1/rules` | Persiste a regra no PostgreSQL global e replica ao tenant via gRPC `SyncRule`. |
| `POST` | `/api/v1/tenant/` | Cria o tenant no ChirpStack e no banco (#334 Fase E). |
| `GET`  | `/api/v1/tenant` | Lista os tenants visíveis ao principal. |
| `GET`  | `/api/v1/tenant/{tenant_id}` | Busca um tenant (`404` se não existir). |
| `PATCH` | `/api/v1/tenant/{tenant_id}` | Atualiza parcialmente o tenant. |
| `DELETE` | `/api/v1/tenant/{tenant_id}` | Remove o tenant e o apaga no ChirpStack. |
| `POST` | `/api/v1/tenant/{tenant_id}/members` | Cria/atualiza o vínculo usuário/tenant (admin-only). |
| `GET` | `/api/v1/tenant/{tenant_id}/members` | Lista os vínculos do tenant (admin-only). |
| `DELETE` | `/api/v1/tenant/{tenant_id}/members/{user_id}` | Remove o vínculo (admin-only). |
| `GET`  | `/api/v1/device-profile/` | Lista os device profiles do tenant no ChirpStack (#334 Fase A). |
| `GET`  | `/api/v1/devices?app_id={id}` | Lista os devices de uma application. |
| `POST` | `/api/v1/devices` | Cria um device, criptografa o `app_key` e provisiona no ChirpStack (#334 Fase B). |
| `PATCH` | `/api/v1/devices/{device_id}` | Atualiza o nickname do device. |
| `DELETE` | `/api/v1/devices/{device_id}` | Remove o device e o deleta no ChirpStack. |
| `POST` | `/api/v1/tenant/{tenant_id}/applications` | Cria a application, provisiona RabbitMQ e enfileira o job (#334 Fase C). |
| `GET` | `/api/v1/tenant/{tenant_id}/applications` | Lista as applications do tenant. |
| `GET` | `/api/v1/tenant/{tenant_id}/applications/{application_id}` | Busca uma application. |
| `PATCH` | `/api/v1/tenant/{tenant_id}/applications/{application_id}` | Atualiza a application e replica no ChirpStack. |
| `DELETE` | `/api/v1/tenant/{tenant_id}/applications/{application_id}` | Remove a application, container/rede e credencial RabbitMQ. |
| `POST` | `/api/v1/tenant/{tenant_id}/applications/{application_id}/provision` | Enfileira/reaproveita o job de provisionamento. |
| `GET` | `/api/v1/tenant/{tenant_id}/applications/{application_id}/status` | Consulta o status da instância. |
| `GET` | `/api/v1/tenant/{tenant_id}/jobs/{job_id}` | Consulta o status do job de provisionamento (#334 Fase D). |
| `GET` | `/api/v1/alerts` | Consulta os alertas persistidos. |
| `POST` | `/api/v1/downlinks` | Enfileira um downlink para um device (#376). |
| `POST`/`GET` | `/api/v1/tenant/{id}/applications/{app_id}/api-keys` | Cria/lista credenciais da API externa (#375). |
| `POST` | `.../api-keys/{credential_id}/rotate` | Rotaciona a chave da credencial. |
| `DELETE` | `.../api-keys/{credential_id}` | Revoga a credencial. |
| `POST`/`GET`/`PATCH`/`DELETE` | `/api/v1/tenant/{id}/applications/{app_id}/webhooks[/...]` | Config de webhooks e log de entregas (#367). |
| `POST`/`GET`/`DELETE` | `/api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections` (`DELETE .../{connection_id}`, `POST .../{connection_id}/rotate-ingest-token`) | Conexões southbound (#376). O espelho `/api/v1/ext/v1/apps/{app_id}/network-connections` (scopes `network:read`/`network:write`) existe no `control_api`, mas o gateway **não** o roteia (só acesso direto ao `control_api`). |
| `*` | `/internal/v1/...` | Rotas internas chamadas pelo `integration_edge` via `X-Edge-Service-Token` (apps, devices, alerts, downlinks, webhooks, credenciais). |
| `*` | `/api/v1/ext/v1/...` | API externa headless; OpenAPI público dedicado em `/api/v1/ext/v1/openapi.json`. |
| `GET`  | `/health` | Health check do banco (público, interno). |

- JWT RS256 validado com `JWT_PUBLIC_KEY` (sem consultar tabelas de usuário).
- Autorização por tenant via claims `tenant:<id>:read`/`tenant:<id>:admin`;
  `X-Service-Token` continua aceito nas rotas de serviço legadas, mas **não**
  em `/internal/v1` (que exige `X-Edge-Service-Token`).
- `tenant_id` é derivado da aplicação; se enviado, precisa coincidir.
- Falha de `SyncRule` mantém a regra `pending`, grava erro/tentativa e o loop
  de retry reenvia com backoff; após `RULE_SYNC_MAX_ATTEMPTS`, marca `failed`.
- O receptor `SyncRule` no tenant é a issue #98.

### `control_api` — gRPC (:50051 interno)

Servidor gRPC hospedado no mesmo processo do REST:

| RPC               | Direção            | Uso                                        |
| ----------------- | ------------------ | ------------------------------------------ |
| `ReportViolation` | Client Agent → control_api | Persiste violação como `Alert` (#93); exige `AGENT_REPORT_TOKEN`. |
| `GetAppConfig`, `IngestTelemetry` | — | **Depreciados**; respondem `UNIMPLEMENTED`. Nenhum RPC devolve `db_password`. |
| `SyncRule`        | control_api → tenant (cliente) | Emissão de regras para o tenant (#98). É chamada **de saída**; o servidor responde `UNIMPLEMENTED` se receber `SyncRule`. |

> A porta `50051` é `expose` no Compose — nunca `ports`. O `control_api`
> consulta o Postgres via `linx_shared`.

### `notifications_api` (REST interno — porta 8000, `expose`)

Serviço interno de alertas (issue #92). O `control_api` chama o endpoint
autenticado depois de persistir um `Alert`; o serviço resolve o destino por
aplicação e dispara Telegram e/ou e-mail.

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET`  | `/health` | Health check sem dependências externas. |
| `POST` | `/api/v1/notifications/application` | Dispara o canal do `action_type` (`telegram`/`email`). |

- Auth obrigatória: `Authorization: Bearer $NOTIFICATIONS_SERVICE_TOKEN`.
- `Rule.action_type` manda no canal; `downlink` não notifica.
- `NOTIFICATION_APPS` (JSON) define `channels` (allow-list), `telegram_chat_id`
  e `email_to` por `application_id`; campos ausentes caem no destino global.
- Telegram e e-mail são disparados em paralelo, com timeout de 8 s por canal.
  Falha de um canal não impede o outro e retorna `ok=false` no resultado.
- Entrega é best-effort: o `Alert` persistido não é perdido se o serviço estiver
  indisponível; `Alert.notified` só vira `true` quando há entrega.
- A chamada do `control_api` é síncrona, com timeout de 10 s. Com o pool gRPC
  de 4 workers, um `notifications_api` lento pode enfileirar `ReportViolation`;
  retry durável/assíncrono fica para issue futura.
- No SMTP, `SMTP_TIMEOUT_SECONDS` vale por operação de socket (DNS, connect,
  STARTTLS, login, envio). Um envio completo pode ultrapassar 8 s; o
  `control_api` pode desistir em 10 s e o e-mail ainda ser entregue.

Teste manual do serviço (com o `.env` preenchido e o serviço rodando em
`:8001`):

```bash
TOKEN=$(grep '^NOTIFICATIONS_SERVICE_TOKEN=' .env | cut -d= -f2-)
curl -sS -X POST http://localhost:8001/api/v1/notifications/application \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"application_id":"<app-uuid>","action_type":"telegram","message":"teste"}'
```

Para o teste real, configure `TELEGRAM_BOT_TOKEN`/`TELEGRAM_DEFAULT_CHAT_ID`
ou `SMTP_*` e `NOTIFICATION_APPS` no `.env`, crie uma regra com
`action_type=telegram`/`email`, dispare um `ReportViolation` pelo tenant e
confira `alert.notified=true` no Postgres. O endpoint retorna `delivered` e um
resultado por canal; falha de um canal não impede o outro.

### `integration_edge` (REST interno — porta 8000, `expose`, atrás do gateway)

Borda da **API externa headless** (#367). O gateway encaminha `/api/v1/ext/`
para cá; o serviço autentica a API key no `control_api`, isola o `app_id`,
aplica escopo, rate limit por credencial e auditoria, e faz proxy das rotas
`/api/v1/ext/v1/*` para o `control_api` (REST) ou o `telemetry_edge`
(telemetria/SSE). Não fala com banco nem com o broker — só URLs internas e um
Redis dedicado (`EXT_REDIS_URL`).

| Grupo | Rotas (prefixo `/api/v1/ext/v1`) | Backend |
| ----- | -------------------------------- | ------- |
| Apps/Devices/Alerts/Downlinks/Webhooks | `/apps/{app_id}/...` | control_api (`/internal/v1`) |
| Telemetry | `/apps/{app_id}/telemetry`, `/apps/{app_id}/devices/{dev_eui}/telemetry`, `/apps/{app_id}/stream` | telemetry_edge |
| Metadados | `/health`, `/ready` (root) e `/api/v1/ext/v1/openapi.json` | público |

> Todas as rotas de recurso ficam sob `/api/v1/ext/v1/apps/{app_id}/...`.
> `/health` e `/ready` são root-level; só o `openapi.json` fica sob o prefixo.

- A API key só é aceita no header `Authorization`; nunca na query string.
- `app_id` da URL precisa casar com a credencial, senão `404`.
- O SSE aceita `?ticket=` (browser) ou Bearer (server-to-server).
- A auditoria (método, path sem query, status, latência, IP/UA) é enviada em
  lote ao `control_api`; falha de auditoria nunca derruba a resposta.

### `telemetry_edge` (REST interno — porta 8000, `expose`)

Caminho central de **telemetria** (#367). Consome o stream agregado do
RabbitMQ central, grava no store central (TimescaleDB), faz fan-out por
aplicação (SSE) e entrega webhooks com retry. Expõe o mesmo contrato em
`/internal/v1` (via proxy do edge) e `/api/v1/ext/v1` (alias público).

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET` | `/apps/{app_id}/stream` | Stream SSE (ticket ou Bearer). |
| `POST` | `/apps/{app_id}/stream/tickets` | Emite ticket efêmero (browser). |
| `GET` | `/apps/{app_id}/telemetry` | Consulta histórica da aplicação. |
| `GET` | `/apps/{app_id}/devices/{dev_eui}/telemetry` | Histórico por device. |
| `GET` | `/healthz` / `/readyz` | Liveness / readiness (store). |

- Usa o TimescaleDB central (`TELEMETRY_STORE_URL`) e um Postgres principal
  (`WEBHOOK_DB_URL`) só para endpoints/entregas de webhook.
- Os endpoints SSE e o worker de webhooks rodam no mesmo processo (lifespan).

### `docker_provisioner` (gRPC — porta 50052)

Serviço interno que cria e reaproveita containers Docker por aplicação. É o
único serviço do plano de controle com acesso ao `/var/run/docker.sock`.

| RPC | Direção | Uso |
| --- | ------- | --- |
| `ProvisionApplication` | jobs_worker → docker_provisioner | Cria/reaproveita o container da aplicação e devolve porta/rede. |
| `DeprovisionApplication` | control_api → docker_provisioner | Remove o container e a rede dedicada no delete da aplicação. |

Contrato em `proto/linx_docker_provisioner.proto`. A chamada exige o metadado
`authorization: Bearer <PROVISIONER_SERVICE_TOKEN>` e a porta não é publicada no host.

## Provisionamento assíncrono (issues #58 e #60)

A criação de uma aplicação (`POST /api/v1/tenant/{id}/applications`) grava, na
mesma transação, a `Application`, uma `ApplicationInstance` com status
`PENDING` e o job de provisionamento com sua linha de `job_outbox`. A resposta
`201 Created` não espera o container. O endpoint `POST .../provision` continua
disponível para reenfileirar ou reaproveitar o job ativo da aplicação.

Quando o endpoint manual precisa criar um job novo, ele grava o **job
durável** e a linha de **outbox** na mesma transação, responde `202 Accepted`
com `Location` e deixa a execução para o `jobs_worker`.

Fluxo:

1. `control_api` valida o `tenant_id` e a `application_id` no Postgres.
2. Cria (ou reaproveita um job ativo com a mesma `deduplication_key`) e grava a
   mensagem na tabela `job_outbox`.
3. O relay da outbox publica o comando em `linx.jobs.provisioning` no RabbitMQ.
4. O `jobs_worker` faz o claim do job com lease, chama o
   `docker_provisioner` por gRPC e grava eventos de status na outbox.
5. O `jobs_status_worker` consome `linx.jobs.status` e persiste o estado final
   no Postgres. O cliente consulta `GET /api/v1/tenant/{id}/jobs/{job_id}`.

Máquina de estados:

```
pending ──claim──> running ──sucesso──> succeeded
   ^                  │
   └──retry (5s/30s/120s)──┘
                      │
                      └──falha permanente/max_attempts──> failed
```

- `pending`: aguardando consumo (ou agendado para retry).
- `running`: job com lease ativo; o reaper devolve leases expirados para
  `pending` e agenda retry.
- `succeeded`: resultado gravado em `result`.
- `failed`: erro estruturado em `error` (`code`, `message`, `retryable`,
  `grpc_code`); a mensagem vai para a DLQ.

O `jobs_worker` também mantém o status da `ApplicationInstance`: `PENDING`
enquanto o job está na fila, `PROVISIONING` durante a execução, `RUNNING` no
sucesso (com `container_id`, `port` e `provisioned_at`) e `ERROR` em falha
terminal. Falhas transitórias mantêm `PROVISIONING` até a próxima tentativa.

O provisioner:

- reutiliza o container se já existir label `linx.application.id`;
- cria/reutiliza a rede bridge `linx-app-<app_id>`;
- sorteia uma porta no range `8100–9100` (`secrets.SystemRandom`), consulta
  portas publicadas no Docker e re-tenta se o daemon rejeitar uma porta já
  alocada;
- sobe a imagem `PROVISION_IMAGE` em `0.0.0.0:<porta>`;
- injeta `APP_ID`, `APP_SERVICE_TOKEN` (derivado do `app_id`),
  `DB_PASSWORD` e `MQTT_TOPIC` (nunca o `SERVICE_TOKEN` do plano de
  controle).

### Deprovisionamento e isolamento de rede

Cada aplicação tem uma rede bridge exclusiva (`linx-app-<app_id>`) com labels
`linx.managed-by=linx-core` e `linx.application.id=<app_id>`. O
`DELETE /api/v1/tenant/{tenant_id}/applications/{application_id}` chama
`DeprovisionApplication` antes de remover a aplicação do Postgres:

1. remove os containers com label `linx.application.id=<app_id>`;
2. remove a rede dedicada somente se ela pertence à mesma aplicação e não tem
   outros endpoints conectados;
3. responde `409` se houver job de provisionamento ativo;
4. se o provisioner estiver configurado e a limpeza falhar, responde com o
   status já traduzido pelo cliente (`503` indisponível/esgotado, `504` timeout,
   `409` conflito, `502` erro interno/contrato);
5. se o provisioner for antigo e não implementar `DeprovisionApplication`
   (`UNIMPLEMENTED`), a limpeza Docker é ignorada com aviso e o delete continua,
   para não bloquear a remoção durante o skew de deploy.

O deprovisionamento é habilitado quando `PROVISIONER_GRPC_HOST` aponta para o
provisioner (o Compose do `linx_core` usa `docker_provisioner:50052`). Em stacks
sem esse serviço, deixe a variável vazia para preservar o delete sem Docker.

Ordem de upgrade obrigatória: **suba o `docker_provisioner` (com
`DeprovisionApplication`) antes do `control_api`**. Um `control_api` novo
chamando um provisioner antigo degrada para "limpeza ignorada" (item 5), mas o
container/rede da aplicação ficam órfãos até o provisioner ser atualizado.

### Cutover do `PROVISIONER_SERVICE_TOKEN`

O provisioner novo aceita apenas `PROVISIONER_SERVICE_TOKEN` no gRPC; clientes
antigos ainda enviam `SERVICE_TOKEN`. Durante o rollout, qualquer combinação
mista (cliente antigo × provisioner novo, ou vice-versa) falha com
`UNAUTHENTICATED`: o `jobs_worker` marca o job como falha permanente e o
`DELETE` de aplicação responde `502`.

Antes de subir a nova versão:

1. defina `PROVISIONER_SERVICE_TOKEN` (mín. 32 caracteres, diferente de
   `SERVICE_TOKEN`) no `.env` do Compose ou recrie o Secret do Kubernetes;
2. drene o `jobs_worker` (pare o consumo) para não perder jobs em voo;
3. suba `docker_provisioner`, `control_api` e `jobs_worker` juntos com o mesmo
   token; o Compose falha no startup se a chave nova faltar (`:?`);
4. reprocesse os jobs que falharam durante a janela.

Em Kubernetes, o `docker_provisioner` não roda no cluster: atualize também o
provisioner externo com o token novo na mesma janela. Um Secret existente não
ganha a chave nova sozinho — recrie-o antes do rollout.

Verificação manual:

```bash
docker network ls | grep 'linx-app-'
docker exec <container-app-a> python -c \
  "import socket; socket.create_connection(('<host-db-b>', 5432), 2)"
```

O segundo comando deve falhar quando o destino pertence à rede de outra
aplicação, comprovando que não há rota direta entre as bridges.

Request de exemplo:

```bash
TOKEN="$(grep '^SERVICE_TOKEN=' .env | cut -d= -f2-)"
curl -i -X POST \
  "http://localhost:8000/api/v1/tenant/$TENANT_ID/applications/$APP_ID/provision" \
  -H "X-Service-Token: $TOKEN"
```

Resposta (`202 Accepted`):

```json
{
  "job_id": "0f8f...",
  "application_id": "3f1c...",
  "status": "pending",
  "created_at": "2026-10-24T12:00:00Z"
}
```

Consulta de status:

```bash
curl "http://localhost:8000/api/v1/tenant/$TENANT_ID/jobs/$JOB_ID" \
  -H "X-Service-Token: $TOKEN"
```

Códigos de erro do endpoint: `401` sem token, `404` tenant/app inexistente.
Falhas do worker aparecem como `status: "failed"` e no campo `error`; o
provisioner pode devolver `409` (estado inconsistente), `503` (indisponível ou
sem porta livre) e `504` (timeout gRPC), que o worker classifica como
transitório ou permanente.

### Segurança do socket Docker e das mensagens

O `docker_provisioner` é o **único** serviço que monta `/var/run/docker.sock`,
o que dá poder equivalente a root no host. Use apenas em ambiente controlado.
O `DOCKER_GID` deve ser o GID do grupo dono do socket:

```bash
stat -c '%g' /var/run/docker.sock
```

Preencha `DOCKER_GID` no `.env` do `linx_core/`. O `identity_api` **não** monta
o socket. O `jobs_worker` também **não** monta o socket: ele só fala com o
provisioner via gRPC autenticado por `PROVISIONER_SERVICE_TOKEN`.

As mensagens do RabbitMQ carregam apenas IDs, tipo de job e payload mínimo.
Nunca incluem senhas, tokens ou credenciais de banco. O
`PROVISIONER_SERVICE_TOKEN` é lido do ambiente do worker, não da mensagem.

## Desenvolvimento local

Cada serviço é um projeto Poetry independente que depende de `linx_shared` por
caminho (`../../shared`). A raiz do `linx_core/` é um projeto Poetry
(`package-mode = false`) só com os atalhos `task`.

```bash
# Instalar dependências (uma vez por serviço + task runner da raiz)
poetry install                       # task runner (taskipy)
poetry -C shared install
poetry -C services/identity_api install
poetry -C services/control_api install
poetry -C services/docker_provisioner install
poetry -C services/jobs_worker install
poetry -C services/jobs_status_worker install
poetry -C services/notifications_api install
poetry -C services/integration_edge install
poetry -C services/telemetry_edge install
```

Antes de subir os workers em modo host, inicie um RabbitMQ acessível em
`RABBITMQ_AMQP_URL` (a stack de infra — não o `docker-compose.yml` do
`linx_core` — sobe o broker; a UI de gestão fica em
`http://localhost:15672`). O `run.sh` também exige `control_api.env`:

```bash
cp control_api.env.example control_api.env
# preencha JWT_PUBLIC_KEY e AGENT_REPORT_TOKEN (openssl rand -hex 32)
```

Subir os serviços de uma vez (carrega o `.env` da raiz, aplica as migrations
e sobe REST, os dois servidores gRPC e os dois workers; `Ctrl+C` encerra todos):

```bash
poetry run task run
```

Ou individualmente:

```bash
poetry -C services/identity_api run uvicorn identity_api.main:app --reload
poetry -C services/control_api run uvicorn control_api.main:app --port 8002
poetry -C services/docker_provisioner run python -m docker_provisioner.server
poetry -C services/jobs_worker run python -m jobs_worker.main
poetry -C services/jobs_status_worker run python -m jobs_status_worker.main
poetry -C services/notifications_api run uvicorn notifications_api.main:app --port 8001
poetry -C services/integration_edge run uvicorn integration_edge.main:app --port 8012
poetry -C services/telemetry_edge run uvicorn telemetry_edge.main:app --port 8013
```

> `integration_edge`/`telemetry_edge` precisam de `EDGE_SERVICE_TOKEN` (e demais
> segredos da API externa), que ficam em `control_api.env`, não no `.env`. Em
> modo host, carregue-o antes de subir os dois:
>
> ```bash
> set -a; . ./control_api.env; set +a
> ```

> `poetry -C <serviço>` executa o comando com o diretório de trabalho do
> serviço; por isso o `task run` carrega o `.env` da raiz antes de subir os
> processos.

### Atalhos (`task`)

| Task         | Ação                                                          |
| ------------ | ------------------------------------------------------------- |
| `run`        | Sobe `identity_api` + `control_api` + `docker_provisioner` + `jobs_worker` + `jobs_status_worker`. |
| `run-docker` | `docker compose up --build` (foreground).                     |
| `up`         | `docker compose up -d --build`.                               |
| `down`       | `docker compose down`.                                        |
| `migrate`    | Aplica as migrations do Alembic (`upgrade head`).             |
| `migration`  | Gera nova migration (`revision --autogenerate -m "<msg>"`).   |
| `test`       | Roda os testes de `shared` e dos serviços (não inclui `integration_edge`/`telemetry_edge`). |

> `poetry run task test` cobre somente os pacotes listados no `pyproject.toml`
> da raiz; `integration_edge` e `telemetry_edge` precisam ser rodados à mão
> (comando abaixo).

### Testes

```bash
poetry run task test

# ou por serviço
poetry -C shared run pytest
poetry -C services/identity_api run pytest   # exige Postgres em localhost:5432
poetry -C services/control_api run pytest   # exige Postgres com as duas cadeias de migration
poetry -C services/docker_provisioner run pytest  # não exige Docker real
poetry -C services/jobs_worker run pytest    # exige Postgres; RabbitMQ é fake nos testes
poetry -C services/jobs_status_worker run pytest  # exige Postgres; RabbitMQ é fake nos testes
poetry -C services/notifications_api run pytest  # sem Postgres; HTTP/SMTP são fakes
poetry -C services/integration_edge run pytest   # sem Postgres; backends são fakes
poetry -C services/telemetry_edge run pytest     # sem Postgres; broker/store são fakes
```

## Banco de dados e migrações

O schema é versionado com **Alembic** em duas cadeias:
`services/identity_api/migrations/` (tabelas de identidade e catálogo) e
`services/control_api/migrations/` (tabela `rule`, com
`version_table=alembic_version_control_api`). Cada serviço roda sua cadeia no
startup; o `control_api` tenta novamente até as tabelas de `tenant`/
`application` existirem. O `telemetry_edge` tem ainda uma migration SQL
(`services/telemetry_edge/migrations/0001_telemetry.sql`) para o store de
telemetria, que também é criado em runtime por `init_schema()`.

| Comando                                              | Descrição                                  |
| ---------------------------------------------------- | ------------------------------------------ |
| `poetry run task migrate`                            | Aplica todas as migrações pendentes.       |
| `poetry -C services/identity_api run alembic -c ../../alembic.ini downgrade -1` | Reverte a última migração.    |
| `poetry -C services/control_api run alembic -c alembic.ini upgrade head` | Aplica a migration da tabela `rule`. |
| `poetry run task migration "<msg>"`                  | Gera nova migração a partir dos models.    |

> O `alembic.ini` fica na raiz do `linx_core/`; como
> `poetry -C services/identity_api` muda o diretório de trabalho para
> `services/identity_api/`, é preciso apontar o config com `-c ../../alembic.ini`
> (os atalhos `task migrate`/`task migration` já fazem isso).

> Os models ficam em `linx_shared.models`; o `migrations/env.py` importa de lá.

### Tabela `application_instances`

Registra o container Docker provisionado para cada aplicação e é a fonte da
verdade do estado de provisionamento. O model fica em
`shared/src/linx_shared/models/application_instance.py` e a migration em
`services/identity_api/migrations/versions/f6a7b8c9d0e1_add_application_instances_table.py`.

| Coluna           | Tipo                     | Regras                                              |
| ---------------- | ------------------------ | --------------------------------------------------- |
| `id`             | `uuid`                   | PK, gerado por `uuid.uuid4`                         |
| `app_id`         | `uuid`                   | FK `application.id`, `ON DELETE CASCADE`, `UNIQUE`  |
| `container_id`   | `varchar(64)`            | Nulo até o container ser criado                     |
| `host`           | `varchar(255)`           | Nulo até o container ser criado                     |
| `port`           | `integer`                | Nulo até o container ser criado                     |
| `status`         | `varchar(20)`            | `NOT NULL`, default `PENDING`                       |
| `provisioned_at` | `timestamptz`            | Nulo até o provisionamento concluir                 |

O `UNIQUE (app_id)` garante no máximo uma instância por aplicação. O
`CHECK` aceita apenas os estados `PENDING`, `PROVISIONING`, `RUNNING` e
`ERROR`. O default `PENDING` é aplicado pelo banco e também pelo ORM. A linha
é criada pelo `control_api` na criação da aplicação e atualizada pelo
`jobs_worker` conforme o ciclo do job de provisionamento.

## Contratos gRPC

Os contratos ficam em `proto/`:
- `linx_agent.proto` — `AgentBridge` (`:50051`);
- `linx_docker_provisioner.proto` — `DockerProvisioner` (`:50052`).

Os stubs Python são gerados em um único lugar:
`shared/src/linx_shared/grpc/` (pacote `linx_shared`). `identity_api`,
`control_api`, `docker_provisioner` e `client_agent` consomem esse pacote via
path dependency, sem cópia local (#215).

```bash
bash scripts/gen_proto.sh
```

## Docker / Deploy

O `docker-compose.yml` sobe onze serviços: `db` (Postgres), `redis`,
`identity_api`, `control_api`, `notifications_api`, `integration_edge`,
`telemetry_edge`, `gateway` (nginx), `docker_provisioner`, `jobs_worker` e
`jobs_status_worker`. O RabbitMQ e o TimescaleDB central vivem na stack de
infra (fora deste Compose). O `jobs_worker` depende do Postgres saudável e do
provisioner iniciado; o `jobs_status_worker` depende do Postgres; o
`identity_api` depende do Postgres e do Redis saudáveis; o `integration_edge`
depende de `control_api`, `telemetry_edge` e Redis; o `telemetry_edge` depende
de `control_api`, do Postgres (webhooks) e Redis.

```bash
# a partir da raiz: builda a imagem mínima usada no provisionamento
make build-tenant-image

cd linx_core
cp .env.example .env   # ajuste POSTGRES_PASSWORD, RABBITMQ_ADMIN_PASSWORD, SERVICE_TOKEN, PROVISIONER_SERVICE_TOKEN e DOCKER_GID
cp identity_api.env.example identity_api.env   # JWT_PRIVATE_KEY e APP_KEY_ENCRYPTION_KEY (chave privada)
cp control_api.env.example control_api.env     # JWT_PUBLIC_KEY, AGENT_REPORT_TOKEN e a mesma APP_KEY_ENCRYPTION_KEY
# preencha também NOTIFICATIONS_SERVICE_TOKEN, TELEGRAM_* e SMTP_* no .env
# o Compose falha sem NOTIFICATIONS_SERVICE_TOKEN (interpolação obrigatória)
docker compose up -d --build
curl -i http://localhost:8000/health
```

A UI de gestão do RabbitMQ fica em `http://localhost:15672` (usuário
`RABBITMQ_ADMIN_USER`). Não publique as portas `5672`/`15672` na internet.

Resposta esperada (`200`):

```json
{"status":"ok","db":true}
```

### Variáveis de ambiente

| Variável             | Descrição                                                        | Default no exemplo              |
| -------------------- | ---------------------------------------------------------------- | ------------------------------- |
| `POSTGRES_USER`      | Usuário do Postgres.                                             | `linx`                          |
| `POSTGRES_PASSWORD`  | Senha do Postgres (troque em produção).                          | `change-me-in-production`       |
| `POSTGRES_DB`        | Banco do Postgres.                                               | `linx`                          |
| `DATABASE_URL`       | URL SQLAlchemy (o Compose sobrescreve o host para `db`).         | `postgresql+psycopg://linx:...@localhost:5432/linx` |
| `DB_CONNECT_TIMEOUT` | Timeout de conexão com o banco (segundos).                       | `5`                             |
| `IDENTITY_API_BIND_IP` | Interface de bind da porta 8000 do `identity_api` no host.      | `127.0.0.1`                     |
| `RATE_LIMIT_STORAGE_URI` | Storage do rate limit; `memory://` só em dev/teste.          | `memory://`                     |
| `RATE_LIMIT_DEFAULT` | Limite global por IP (formato do `limits`).                      | `100/minute`                    |
| `RATE_LIMIT_LOGIN`   | Limite compartilhado de login/token por IP.                      | `10/minute`                     |
| `REDIS_URL`          | Redis de convites no DB 1 (TTL 48h). O Compose aponta para `redis://redis:6379/1`; o default `localhost` exige um Redis acessível pelo host (o do Compose é `expose`-only). | `redis://localhost:6379/1` |
| `COGNITO_DOMAIN`     | Domínio da Hosted UI (output `cognito_domain`). Vazio desabilita `/api/auth/*`. | *(vazio)* |
| `COGNITO_CLIENT_ID`  | Client ID público do app Cognito (output `cognito_client_id`).  | *(vazio)* |
| `COGNITO_USER_POOL_ID` | ID do user pool (output `cognito_user_pool_id`).               | *(vazio)* |
| `COGNITO_REGION`     | Região do user pool.                                             | `us-east-2`                     |
| `SITE_URL`           | URL pública do site (callback/logout e cookie Secure).           | `http://localhost:4321`         |
| `ALLOWED_ORIGINS`    | Origens extras da SPA, separadas por vírgula (o site é same-origin). | `http://localhost:5173` |
| `PLATFORM_APP_URL`   | Origem da SPA para o redirect de login Cognito.                  | `http://localhost:5173`         |
| `FORWARDED_ALLOW_IPS` | Redes de proxies confiáveis para `X-Forwarded-For`.             | `172.16.0.0/12`                 |
| `AGENT_REPORT_TOKEN` | Token Bearer do `ReportViolation` (mín. 32 chars, distinto dos demais). Fica em `control_api.env`, não no `.env` compartilhado. | *(obrigatório com GRPC_ENABLED=true)* |
| `NOTIFICATIONS_SERVICE_TOKEN` | Token Bearer do endpoint interno de notificações (mín. 32 chars). O `control_api` envia e o `notifications_api` valida. | `change-me-in-production` |
| `NOTIFICATIONS_API_URL` | URL interna do `notifications_api`. Vazio desabilita o wiring no `control_api`. O Compose usa `http://notifications_api:8000`. | *(vazio no host)* |
| `NOTIFICATIONS_TIMEOUT_SECONDS` | Timeout do client HTTP do `control_api` para notificações. | `10` |
| `TELEGRAM_BOT_TOKEN` | Token do bot do Telegram. Sem ele, o canal Telegram falha em runtime. | *(vazio)* |
| `TELEGRAM_DEFAULT_CHAT_ID` | Chat de fallback quando a aplicação não define `telegram_chat_id`. | *(vazio)* |
| `SMTP_HOST` / `SMTP_PORT` | Servidor SMTP e porta. | *(vazio)* / `587` |
| `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_FROM` | Credenciais e remetente do e-mail. | *(vazio)* |
| `SMTP_USE_TLS` / `SMTP_USE_SSL` | STARTTLS (587) ou TLS implícito (465). | `true` / `false` |
| `NOTIFICATION_APPS` | JSON por `application_id` com `channels`, `telegram_chat_id` e `email_to`. | `{}` |
| `EDGE_SERVICE_TOKEN` | Token de serviço compartilhado entre `integration_edge`, `control_api` (`X-Edge-Service-Token`) e `telemetry_edge`; vem de `control_api.env`. | *(obrigatório)* |
| `EXT_REDIS_URL` | Redis da API externa: DB 2 (edge), DB 3 (telemetria no Compose; default local `localhost:6379/0`). | `redis://redis:6379/2` / `.../3` |
| `LINX_KEY_PEPPER` / `LINX_ENCRYPTION_KEY` | Pepper de hash e chave de criptografia das API keys externas (#375). | *(obrigatório)* |
| `EXT_CACHE_TTL_SECONDS` / `EXT_API_RATE_LIMIT_DEFAULT` / `EXT_RATE_LIMIT_FAIL_OPEN` | Cache e limite por credencial da API externa. | `30` / `60/minute` / `false` |
| `RABBIT_URL` | Broker central consumido pelo `telemetry_edge`. | *(obrigatório)* |
| `RABBIT_EXCHANGE_PREFIX` / `CENTRAL_QUEUE_NAME` | Exchanges/fila central de telemetria. | `linx.telemetry` / `linx.telemetry.central` |
| `TELEMETRY_STORE_URL` / `TELEMETRY_STORE_SCHEMA` | TimescaleDB central do store de telemetria. | *(obrigatório)* / `public` |
| `WEBHOOK_DB_URL` | Postgres principal para endpoints/entregas de webhook. | *(obrigatório)* |
| `STREAM_TICKET_SECRET` / `STREAM_TICKET_TTL_SECONDS` | Assinatura e TTL do ticket efêmero do SSE (se `STREAM_TICKET_SECRET` vazio, cai em `EDGE_SERVICE_TOKEN`). | *(recomendado)* / `60` |
| `GRPC_HOST`          | Endereço de bind do `control_api` (gRPC).                        | `0.0.0.0`                       |
| `GRPC_PORT`          | Porta do `control_api` (gRPC).                                   | `50051`                         |
| `CHIRPSTACK_HOST`    | Endereço gRPC do ChirpStack.                                     | `localhost:8080`                |
| `CHIRPSTACK_API_TOKEN` | Token Bearer de acesso à API do ChirpStack.                    | *(obrigatório)*                 |
| `CHIRPSTACK_USE_TLS` | Exige TLS na conexão gRPC com o ChirpStack (falha em produção se `false`). | `true`             |
| `CHIRPSTACK_CA_CERT` | CA usada para validar o certificado do ChirpStack.              | *(vazio)*                       |
| `SERVICE_TOKEN`      | Token do plano de controle (REST interno do `identity_api`; mín. 32 chars). | *(obrigatório)*                 |
| `APP_SERVICE_TOKEN_PEPPER` | Pepper HMAC que deriva o `APP_SERVICE_TOKEN` de cada aplicação (mín. 32 chars). Distinto de `SERVICE_TOKEN`, `PROVISIONER_SERVICE_TOKEN` e `AGENT_REPORT_TOKEN`; o token derivado não abre o plano de controle. | *(obrigatório)* |
| `PROVISIONER_SERVICE_TOKEN` | Token que autentica a chamada gRPC ao `docker_provisioner` (mín. 32 chars). Nunca é injetado no container do tenant. | *(obrigatório)* |
| `JWT_PRIVATE_KEY` | Chave privada RSA PEM (mín. 2048 bits) que assina access/refresh/ws JWT RS256. Obrigatória; o placeholder é rejeitado. Fica em `identity_api.env`, nunca no `.env` compartilhado. | *(obrigatório)* |
| `APP_KEY_ENCRYPTION_KEY` | Chave mestra de 32 bytes (base64 ou 64 hex) para criptografar `devices.app_key` com AES-256-GCM. Obrigatória no `identity_api` (migration/backfill) e no `control_api` (create device); use o mesmo valor nos dois. Fica em `identity_api.env`/`control_api.env`/`linx-app-key-secret`, nunca no `.env` compartilhado. | *(obrigatório)* |
| `DOCKER_GID`         | GID do grupo dono de `/var/run/docker.sock`.                     | `990`                           |
| `RABBITMQ_ADMIN_USER` | Usuário admin do broker (Compose).                              | `linx`                          |
| `RABBITMQ_ADMIN_PASSWORD` | Senha admin do broker (obrigatória no Compose).             | `change-me-in-production`       |
| `RABBITMQ_AMQP_URL`  | URL AMQP consumida pelo `jobs_worker` e pelo `jobs_status_worker`. | `amqp://linx:...@localhost:5672/` |
| `WORKER_QUEUE`       | Fila de comandos de provisionamento.                             | `linx.jobs.provisioning`        |
| `WORKER_CONCURRENCY` | Threads de consumo do worker.                                    | `4`                             |
| `WORKER_PREFETCH`    | Prefetch QoS por consumidor.                                     | `4`                             |
| `STATUS_QUEUE`       | Fila de eventos de status consumida pelo `jobs_status_worker`.    | `linx.jobs.status`              |
| `STATUS_CONCURRENCY` | Threads de consumo do `jobs_status_worker`.                       | `2`                             |
| `STATUS_PREFETCH`    | Prefetch QoS por consumidor do `jobs_status_worker`.              | `4`                             |
| `JOB_MAX_ATTEMPTS`   | Tentativas máximas gravadas no job pelo `identity_api`.          | `3`                             |
| `OUTBOX_MAX_ATTEMPTS` | Tentativas de publicação antes da quarentena da outbox.         | `10`                            |
| `JOB_LOCK_SECONDS`   | Duração do lease de um job em execução.                          | `60`                            |
| `JOB_REAPER_INTERVAL_SECONDS` | Intervalo de varredura de leases expirados.             | `60`                            |
| `PROVISIONER_GRPC_HOST` | Endereço gRPC usado pelo worker e pelo delete da aplicação. Vazio desabilita o deprovisionamento. | `docker_provisioner:50052` |
| `PROVISIONER_GRPC_TIMEOUT_SECONDS` | Timeout das chamadas gRPC ao provisioner.            | `10`                            |
| `PROVISION_IMAGE`    | Imagem Docker provisionada por aplicação.                        | `linx-tenant-app:latest`        |
| `PROVISION_PORT_MIN` | Início do range de portas publicado no host.                     | `8100`                          |
| `PROVISION_PORT_MAX` | Fim do range de portas publicado no host.                        | `9100`                          |
| `PROVISION_BIND_HOST` | Interface de bind da porta publicada.                          | `0.0.0.0`                       |
| `PROVISION_NETWORK_PREFIX` | Prefixo da rede Docker por aplicação.                      | `linx-app`                      |
| `PROVISION_CONTAINER_PORT` | Porta interna do container do tenant.                      | `8000`                          |

> **JWT (#74):** gere um par RSA por ambiente com
> `openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out jwt_private.pem`
> e `openssl pkey -in jwt_private.pem -pubout -out jwt_public.pem`. A privada
> fica em `JWT_PRIVATE_KEY` no `identity_api`, via `identity_api.env` (Compose)
> ou `linx-jwt-secret` (Kubernetes) — nunca no `.env`/`linx-secrets`
> compartilhado. A pública vai em `JWT_PUBLIC_KEY` no `client_agent` (ambas em
> uma linha, com `\n` literal se necessário). O `identity_api` não sobe sem a
> chave privada. Ao trocar o par, faça rollout coordenado dos dois serviços;
> tokens antigos deixam de valer.

> **`app_key` em repouso (#85):** gere `APP_KEY_ENCRYPTION_KEY` com
> `openssl rand -base64 32`. O `control_api` grava em `devices.app_key` um
> blob AES-256-GCM versionado (formato v2: versão + key-id de 4 bytes +
> nonce + ciphertext/tag; blobs v1 sem key-id continuam legíveis) e a
> migration do `identity_api` faz o backfill dos dispositivos antigos; sem a
> chave, migrar um banco com dispositivos falha de forma explícita. Use o
> mesmo valor no `identity_api` e no `control_api`. O key-id identifica a
> chave que gerou cada blob, mas trocar a chave exige reencriptar as linhas
> existentes: guarde a chave atual até concluir a rotação. Perder a chave
> torna os `app_key` irrecuperáveis, então guarde-a no backup de segredos. No
> Kubernetes, use o Secret dedicado `linx-app-key-secret` (injetado no
> migration e nos containers que criam/decifram devices).

> **Segurança (mTLS):** o gRPC entre o tenant e o `control_api` (`ReportViolation`)
> usa `AGENT_REPORT_TOKEN` obrigatório; mTLS é obrigatório em produção
> (o startup recusa subir sem os três caminhos) e exige certificado de
> cliente assinado pela CA configurada em `GRPC_CA_CERT_PATH`
> (`require_client_auth=True`). Gere os arquivos com
> `bash scripts/gen-grpc-certs.sh` e configure também
> `GRPC_CERT_CHAIN_PATH` e `GRPC_PRIVATE_KEY_PATH` no servidor. Nenhum RPC do
> plano de controle devolve credencial de banco; a porta `50051` não é
> publicada no host (`expose`, nunca `ports`).

### Runbook — EC2 `t3.small`

1. **Security Group (inbound):** `22` (SSH, restrito), `8000` (REST, apenas
   se houver proxy/cliente externo), `50051` (gRPC, **somente** o IP do Client
   Agent). O bind default do `identity_api` é `127.0.0.1`; a porta só fica
   acessível externamente com `IDENTITY_API_BIND_IP` ajustado.
2. Instale Docker e o plugin Compose, clone o repositório.
3. `cd linx_core && cp .env.example .env` e defina uma senha forte.
4. `./scripts/deploy.sh`.
5. Verifique no host (`curl -i http://localhost:8000/health`) ou pelo proxy.
   Expor a porta 8000 direto na internet exige
   `IDENTITY_API_BIND_IP=0.0.0.0` e não é o default seguro.
6. **Ordem de upgrade:** ao atualizar, suba o `docker_provisioner` (com
   `DeprovisionApplication`) **antes** do `control_api`. Um `control_api` novo
   contra um provisioner antigo apenas ignora a limpeza Docker no delete (ver
   *Deprovisionamento e isolamento de rede*), deixando container/rede órfãos.
7. **Cutover de credencial:** ao introduzir `PROVISIONER_SERVICE_TOKEN`, siga a
   janela coordenada acima; subir só um dos lados deixa provisionamento e delete
   falhando com `UNAUTHENTICATED`.
