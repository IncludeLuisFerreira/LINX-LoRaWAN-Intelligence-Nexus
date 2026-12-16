# Endpoint de leitura por tenant e isolamento do telemetry_edge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expor um `GET /ext/telemetry` por aplicação, autenticado por token dedicado, lendo o TimescaleDB do tenant, e remover o fluxo outbound do ThingsBoard e o `telemetry_edge`/`timescaledb-central`.

**Architecture:** `telemetry_consumer` continua gravando a telemetria no TimescaleDB local do tenant; o `telemetry_edge` passa a rodar em `client/services/telemetry_edge`, lê esse mesmo banco, serve histórico/SSE/webhooks e expõe o endpoint externo. A credencial de leitura é gerida pelo `control_api` e sincronizada por pull/cache no edge do tenant. O pipeline outbound de boards e o serviço central de telemetria são removidos.

**Tech Stack:** Python 3.12, FastAPI, asyncpg, SQLAlchemy/Alembic, Pika/AMQP, Redis, PostgreSQL/TimescaleDB, React 19 + TypeScript + Vitest, Docker Compose, Nginx.

**Spec:** `docs/superpowers/specs/2026-12-14-tenant-telemetry-read-endpoint-design.md`

## Global Constraints

- Cada stack `client/` = uma aplicação (`APP_ID`); endpoint é por aplicação e filtra `dev_eui` opcionalmente.
- Endpoint interno do edge: `GET /api/v1/ext/v1/telemetry`; URL pública: `https://<FRONTEND_DOMAIN>/ext/telemetry`, via location nginx `/ext/`.
- Header de autenticação externa: `Authorization: Bearer <token>`; token opaco exibido uma única vez, armazenado só como hash SHA-256 + prefixo.
- Cache/estado da integração no edge do tenant com TTL de 30s; validação local por requisição; falha de sync mantém último estado conhecido; sem credencial ativa/revogada → `401`, desabilitada → `403`.
- Nenhuma escrita na tabela `telemetry` pelo `telemetry_edge`; apenas o `telemetry_consumer` grava.
- Nenhum uso do `timescaledb-central` ou do `telemetry_edge` central no caminho ativo; webhooks no banco do tenant.
- Segredos nunca em logs/listagens; tokens só na resposta de criação/rotação. Commits Conventional Commits com referência à issue.
- Comandos de validação: `poetry -C linx_core/services/telemetry_edge run pytest -q`, `poetry -C linx_core/services/control_api run pytest -q`, `poetry -C linx_core/services/identity_api run pytest -q`, `poetry -C client/services/telemetry_consumer run pytest -q`, `poetry -C client/services/telemetry_edge run pytest -q`, `cd client/frontend && npm run test && npm run lint`.

## Review Focus

- Token revogado/rotacionado continua sendo aceito além do TTL se o cache local não expirar corretamente; deve falhar após 30s.
- `dev_eui` de outra aplicação ou inexistente não pode vazar dados de outro tenant; deve retornar lista vazia, nunca telemetria de outro app.
- `/ext/` no nginx do tenant precisa preservar `Authorization` e caminho, sem cair no proxy `/api/` nem no fallback SPA.
- Webhook configurado por um tenant não pode ser lido/entregue a partir de outro tenant, mesmo com `app_id` forjado.
- Migração de `board_integrations` existentes deve deixar as linhas desabilitadas e sem `device_tokens`, sem apagar integrações nem expor endpoint sem nova credencial.

---

### Task 1: Limpeza inicial do fluxo outbound ThingsBoard

**Files:**
- Delete: `linx_core/services/telemetry_edge/src/telemetry_edge/boards/__init__.py`, `boards/contract.py`, `boards/base.py`, `boards/thingsboard.py`, `boards/registry.py`, `board_delivery.py`, `board_dispatch.py`, `board_repository.py`, `board_retry.py`.
- Delete: `linx_core/services/telemetry_edge/tests/test_board_contract.py`, `test_board_delivery.py`, `test_board_dispatch.py`, `test_board_thingsboard.py`, `test_board_wiring.py`.
- Modify: `linx_core/services/telemetry_edge/src/telemetry_edge/main.py`, `config.py`.
- Delete: `linx_core/shared/src/linx_shared/models/board_delivery.py`; modify `linx_core/shared/tests/test_board_models.py`.
- Modify: `linx_core/services/control_api/src/control_api/routes/board_integrations.py`; `linx_core/services/control_api/tests/test_board_integrations.py`.
- Create: `linx_core/services/identity_api/migrations/versions/b1c2d3e4f5a6_drop_board_deliveries.py` (revision `b1c2d3e4f5a6`, down_revision `a9b8c7d6e5f4`).
- Modify: `client/frontend/src/services/boardIntegration.ts`, `BoardIntegrationCard.tsx`, `BoardIntegrationCard.test.tsx`, `boardIntegration.test.ts`, `linx_core/shared/src/linx_shared/models/board_integration.py` (docstring only).
- Modify: `docs/integracoes/thingsboard.md`, `docs/runbooks/thingsboard-ui.md` (remover instruções outbound vigentes).
- Test: `linx_core/services/telemetry_edge/tests/test_main.py` (edições/novo caso de ausência de workers de board).

**Interfaces:**
- Produces: `BoardIntegrationCreate { kind: "thingsboard"; enabled?: bool }`; `BoardIntegrationUpdate { enabled?: bool }`; `BoardIntegrationResponse { id; application_id; kind; enabled; config; created_at; updated_at }`.
- Produces: tabela `board_deliveries` removida; linhas existentes de `board_integrations` com `enabled=false`, `config='{}'`, `credentials_encrypted=NULL`.

- [ ] **Step 1: Remover os arquivos outbound e ajustar imports/workers**
  Apague os arquivos de boards e `board_*` listados; em `main.py` remova imports, criação de `board_repository`, `board_delivery_service`, retry/worker e tasks `board_*`; em `config.py` remova campos `linx_encryption_key`, `board_*` e seeds de teste equivalentes.
- [ ] **Step 2: Ajustar modelos e migration**
  Remova `board_delivery.py` e referências em `test_board_models.py`. Crie migration que faça `UPDATE board_integrations SET enabled=false, config='{}'::jsonb, credentials_encrypted=NULL;` e `DROP TABLE IF EXISTS board_deliveries;` (reversão recria a estrutura anterior).
- [ ] **Step 3: Simplificar contrato do control_api**
  Remova `BoardCredentials`, `BoardDeliveryResponse`, `_encrypt_credentials`, `_decrypt_credentials`, `remove_device_euis`, a rota `/deliveries` e a importação de `BoardDelivery`; mantenha apenas create/list/patch(enabled)/delete com o contrato de Interfaces.
- [ ] **Step 4: Simplificar UI e docs**
  Em `boardIntegration.ts`, remova `BoardDelivery`, `DeviceTokens`, `listDeliveries`, `base_url`/`device_tokens`; em `BoardIntegrationCard.tsx` deixe apenas estado vazio, criar integração, habilitar/desabilitar, excluir e confirmação; atualize testes para o novo contrato e remova das docs/runbook as instruções ativas de `base_url`/`device_tokens`/entregas.
- [ ] **Step 5: Rodar testes e lint focados**
  Run: `poetry -C linx_core/services/telemetry_edge run pytest -q && poetry -C linx_core/services/control_api run pytest tests/test_board_integrations.py -q`
  Expected: PASS; `cd client/frontend && npm run test -- BoardIntegrationCard boardIntegration` PASS.
- [ ] **Step 6: Commit inicial somente da limpeza**
  ```bash
  git add linx_core/services/telemetry_edge linx_core/shared linx_core/services/control_api linx_core/services/identity_api/migrations client/frontend/src/services/boardIntegration.ts client/frontend/src/pages/applications/BoardIntegrationCard.tsx client/frontend/src/pages/applications/BoardIntegrationCard.test.tsx docs/integracoes/thingsboard.md docs/runbooks/thingsboard-ui.md
  git commit -m "refactor(board): remove legacy ThingsBoard outbound pipeline (#ISSUE)"
  ```

---

### Task 2: Scaffold do `telemetry_edge` por tenant lendo o TimescaleDB local

**Files:**
- Create: `client/services/telemetry_edge/pyproject.toml`, `Dockerfile`, `src/telemetry_edge/__init__.py`, `src/telemetry_edge/config.py`, `models.py`, `store.py`, `auth.py`, `history.py`, `main.py`.
- Create: `client/services/telemetry_edge/tests/conftest.py`, `test_config.py`, `test_history.py`.
- Modify: `client/docker-compose.yml` (serviço `telemetry_edge` + `depends_on` timescaledb).
- Test: `client/services/telemetry_edge/tests/test_history.py`.

**Interfaces:**
- Produces: `ConsumerSettings` com `app_id: str`, `db_host/db_port/db_user/db_password/db_name`, `store_schema="public"`, `edge_service_token`, `control_api_url`, `stream_ticket_secret`, `stream_ticket_ttl_seconds=60`; propriedade `store_dsn -> str`.
- Produces: `TelemetryStore(dsn: str, *, schema: str = "public")` com `connect()`, `close()`, `query(...)` (sem `init_schema`/`write` chamados pelo edge).
- Produces: `GET /internal/v1/apps/{app_id}/devices/{dev_eui}/telemetry` e `GET /internal/v1/apps/{app_id}/telemetry` retornando o mesmo contrato de histórico (`items`, `next_before`, `has_more`), lendo o banco local.

- [ ] **Step 1: Escrever testes de config e histórico**
  Em `test_config.py`, assertar `store_dsn` construído de `DB_*` e que `app_id` vazio falha; em `test_history.py`, usar `create_app(with_lifespan=False)` com `FakeStore.query` e assertar `app_id` do path, filtro `dev_eui` e erro `404` para app divergente do `X-Linx-App-Id`.
- [ ] **Step 2: Rodar e ver falhar**
  Run: `poetry -C client/services/telemetry_edge run pytest tests/test_config.py tests/test_history.py -q`
  Expected: FAIL (módulo ausente).
- [ ] **Step 3: Criar o pacote mínimo**
  Implemente `config.py`, `models.py` (parse de timestamp), `store.py` (pool asyncpg + `query` SQL igual ao store atual sem `write`/`init_schema`), `auth.py` (reaproveite validação de `X-Edge-Service-Token`+`X-Linx-App-Id`, ticket e API key) e `history.py` (rotas de leitura). `main.py::create_app(*, with_lifespan=True)` inclui os routers em `/internal/v1` e `/api/v1/ext/v1` e monta `/healthz` e `/readyz` (`SELECT 1` no pool local).
- [ ] **Step 4: Adicionar serviço ao compose do client**
  Em `client/docker-compose.yml`, serviço `telemetry_edge` com build `dockerfile: client/services/telemetry_edge/Dockerfile`, `APP_ID`, `DB_HOST=timescaledb`, `DB_USER/PASSWORD/NAME`, `EDGE_SERVICE_TOKEN`, `CONTROL_API_URL`, rede `linx-network`, `ports: 127.0.0.1:8014:8000`, dependendo do healthcheck do timescaledb.
- [ ] **Step 5: Rodar testes**
  Run: `poetry -C client/services/telemetry_edge run pytest -q`
  Expected: PASS.
- [ ] **Step 6: Commit**
  ```bash
  git add client/services/telemetry_edge client/docker-compose.yml
  git commit -m "feat(telemetry-edge): add per-tenant read service on local TimescaleDB (#ISSUE)"
  ```

---

### Task 3: Consumo/fanout ao vivo por tenant sem gravar no store

**Files:**
- Create: `client/services/telemetry_edge/src/telemetry_edge/consumer.py`, `fanout.py`, `stream.py`, `tests/test_consumer.py`, `tests/test_sse.py`, `tests/test_stream_ticket.py`.
- Modify: `client/services/telemetry_edge/src/telemetry_edge/main.py`, `config.py`.
- Modify: `client/docker-compose.yml` (adicionar serviço `redis` local do tenant e `EXT_REDIS_URL` no edge).

**Interfaces:**
- Produces: `TelemetryConsumer(settings, handler)` com fila `linx.telemetry.edge.{app_id}` bindada a `linx.telemetry.{app_id}` (binding `application.{app_id}.#`).
- Produces: handler lifespan `async def handle(app_id: str, item) -> None` que apenas chama `fanout.publish(app_id, item)`; não referencia `store.write`.
- Produces: `Fanout(redis_url)` com `connect()`, `close()`, `publish(app_id, item)`; canais/listas existentes (`linx.telemetry.stream.{app_id}`, `linx.telemetry.webhooks.{app_id}`).

- [ ] **Step 1: Escrever teste do consumer sem escrita**
  Teste com `FakeStore` que asserta `store.write` nunca chamado e `fanout.published == [evento]`; teste de configuração da fila `linx.telemetry.edge.<app_id>`.
- [ ] **Step 2: Implementar consumer/fanout/stream**
  Porte `consumer.py`, `fanout.py` e `stream.py` do `linx_core/services/telemetry_edge` para o pacote do client, ajustando `config.py` para `edge_queue_name` e `ext_redis_url`; no `main.py` crie `Fanout`, `TelemetryConsumer` e tasks de lifespan sem store write; porte SSE e tickets com escopo do `settings.app_id`.
- [ ] **Step 3: Rodar testes**
  Run: `poetry -C client/services/telemetry_edge run pytest tests/test_consumer.py tests/test_sse.py tests/test_stream_ticket.py -q`
  Expected: PASS.
- [ ] **Step 4: Commit**
  ```bash
  git add client/services/telemetry_edge client/docker-compose.yml
  git commit -m "feat(telemetry-edge): consume tenant queue for live fanout without store writes (#ISSUE)"
  ```

---

### Task 4: Webhooks persistidos no banco do tenant

**Files:**
- Modify: `client/db/schema.sql` (tabelas `webhook_endpoints`, `webhook_deliveries` + índices).
- Create: `client/services/telemetry_edge/src/telemetry_edge/webhook_delivery.py`, `webhook_dispatch.py`, `webhook_retry.py`, `tests/test_webhook_delivery.py`, `tests/test_webhook_enqueue.py`, `tests/test_webhook_retry.py`.
- Modify: `client/services/telemetry_edge/src/telemetry_edge/main.py`, `config.py`.

**Interfaces:**
- Produces: schema local com `webhook_endpoints(id uuid pk, application_id uuid not null, credential_id uuid null, url text not null, secret bytea not null, events jsonb not null, enabled bool not null default true, created_at timestamptz, updated_at timestamptz)` e `webhook_deliveries(...)` equivalente ao modelo atual; índices por `application_id`/`enabled` e `webhook_id`/`created_at`.
- Produces: `SqlAlchemyWebhookRepository(webhook_db_url)` e `WebhookWorker`/retry rodando no edge do tenant usando `store_dsn` como banco de webhooks (sem `WEBHOOK_DB_URL` central).

- [ ] **Step 1: Escrever testes de enqueue/entrega**
  Porte os testes de webhook do `linx_core/services/telemetry_edge` para o pacote do client; asserta que endpoint de outra app é ignorado e que retry é agendado em falha transitória.
- [ ] **Step 2: Portar módulos e ajustar schema**
  Copie `webhook_delivery.py`, `webhook_dispatch.py`, `webhook_retry.py`; troque a DSN para `settings.store_dsn`; adicione as tabelas ao `client/db/schema.sql` sem FKs para tabelas do plano de controle (usar UUID soltos); crie o repositório SQLAlchemy async com `create_async_engine("postgresql+asyncpg://...")` derivado do config local.
- [ ] **Step 3: Ligar workers no lifespan**
  Crie workers de dispatch/retry em `main.py` e cancele no shutdown, sem referência a `WEBHOOK_DB_URL` central.
- [ ] **Step 4: Rodar testes**
  Run: `poetry -C client/services/telemetry_edge run pytest tests/test_webhook_*.py -q`
  Expected: PASS.
- [ ] **Step 5: Commit**
  ```bash
  git add client/db/schema.sql client/services/telemetry_edge
  git commit -m "feat(telemetry-edge): persist and deliver webhooks in tenant database (#ISSUE)"
  ```

---

### Task 5: Rotas administrativas de webhook no edge e proxy do control_api

**Files:**
- Create: `client/services/telemetry_edge/src/telemetry_edge/webhook_admin.py`, `tests/test_webhook_admin.py`.
- Modify: `client/services/telemetry_edge/src/telemetry_edge/main.py`.
- Modify: `linx_core/shared/src/linx_shared/models/application_instance.py` + migration `linx_core/services/identity_api/migrations/versions/c2d3e4f5a6b7_add_telemetry_edge_url.py` (revision `c2d3e4f5a6b7`, down_revision `b1c2d3e4f5a6`).
- Modify: `linx_core/services/control_api/src/control_api/routes/webhooks_jwt.py`, `linx_core/services/control_api/tests/test_webhooks_jwt.py`.
- Modify: `linx_core/services/control_api/src/control_api/config.py` (resolver URL do edge do tenant).

**Interfaces:**
- Produces: `ApplicationInstance.telemetry_edge_url: Mapped[str | None] = mapped_column(String(255), nullable=True)`.
- Produces: rotas internas no edge: `POST/GET/PATCH/DELETE /internal/v1/webhooks` e `GET /internal/v1/webhooks/{id}/deliveries`, autenticadas por `X-Edge-Service-Token` + `X-Linx-App-Id`; resposta de criação inclui `secret` uma vez, listagens nunca.
- Produces: `control_api._tenant_edge_base_url(db, app_id) -> str` (lê `ApplicationInstance.telemetry_edge_url`, `503` se ausente); `routes/webhooks_jwt.py` encaminha as chamadas ao edge via `httpx` com `X-Edge-Service-Token`/`X-Linx-App-Id`, mantendo o contrato JWT existente.
- Produces: `GET /internal/v1/applications/{app_id}/telemetry-edge-url` no `control_api` (auth de serviço) retornando `{"telemetry_edge_url": "..."}` para o `integration_edge`.

- [ ] **Step 1: Escrever testes de isolamento admin**
  Em `client/.../test_webhook_admin.py`, asserta CRUD no banco local, segredo só na criação, e `404` quando `X-Linx-App-Id` diverge do corpo/recurso.
- [ ] **Step 2: Implementar admin routes**
  Crie `webhook_admin.py` com SQLAlchemy async local (tabelas do Task 4) e inclua no `main.py`.
- [ ] **Step 3: Testes do proxy no control_api**
  Em `test_webhooks_jwt.py`, use um transporte fake: assertar que create/list/patch/delete/deliveries chamam `http://<edge>/internal/v1/webhooks...` com headers de serviço e `app_id`, e que ausência de `telemetry_edge_url` retorna `503`.
- [ ] **Step 4: Implementar proxy e migration**
  Adicione `telemetry_edge_url` ao modelo `ApplicationInstance` + migration; implemente `_tenant_edge_base_url`, a rota interna `GET /internal/v1/applications/{app_id}/telemetry-edge-url` e substitua queries diretas de `WebhookEndpoint`/`WebhookDelivery` em `webhooks_jwt.py` por proxy HTTP.
- [ ] **Step 5: Rodar testes**
  Run: `poetry -C client/services/telemetry_edge run pytest tests/test_webhook_admin.py -q && poetry -C linx_core/services/control_api run pytest tests/test_webhooks_jwt.py -q && poetry -C linx_core/services/identity_api run pytest -q`
  Expected: PASS.
- [ ] **Step 6: Commit**
  ```bash
  git add client/services/telemetry_edge linx_core/shared/src/linx_shared/models/application_instance.py linx_core/services/identity_api/migrations linx_core/services/control_api
  git commit -m "feat(webhooks): move webhook state to tenant edge and proxy control API (#ISSUE)"
  ```

---

### Task 6: Credencial de leitura e endpoint externo no `telemetry_edge` do tenant

**Files:**
- Create: `client/services/telemetry_edge/src/telemetry_edge/credential_cache.py`, `external_telemetry.py`, `tests/test_credential_cache.py`, `tests/test_external_telemetry.py`.
- Modify: `client/services/telemetry_edge/src/telemetry_edge/main.py`, `config.py`.
- Modify: `client/frontend/nginx.conf` (location `/ext/`) e `client/frontend/nginx-tls.conf` se necessário para passar o path pela borda.
- Modify: `client/docker-compose.yml` (expor edge na rede do frontend/nginx).

**Interfaces:**
- Produces: `CredentialCache` com `refresh()` chamando `GET {control_api_url}/internal/v1/applications/{app_id}/telemetry-read-credential` com `X-Edge-Service-Token`/`X-Linx-App-Id`, retornando `{enabled: bool, token_hash: str | None, token_prefix: str | None}`; `is_authorized(token: str) -> tuple[int, str | None]` comparando `sha256(token)` com hash em cache (constante) e retornando status (`200`/`401`/`403`); last-known em falha de refresh.
- Produces: `GET /api/v1/ext/v1/telemetry` com params `dev_eui`, `from`, `to`, `limit` (1..1000 default 100), `before`; resposta `{items, next_cursor}`; `401`/`403`/`422`/`503` conforme spec.
- Produces: nginx `location /ext/ { proxy_pass http://telemetry_edge:8000/api/v1/ext/v1/; }` preservando `Authorization`.

- [ ] **Step 1: Escrever testes do cache e endpoint**
  `test_credential_cache.py`: cache aceita hash ativo, rejeita revogado/desabilitado, mantém último estado em erro de refresh, expira após TTL com fake clock. `test_external_telemetry.py`: token válido retorna `{items,next_cursor}` filtrado por `dev_eui`; sem token/ inválido `401`; integração desabilitada `403`; cursor inválido `422`; store indisponível `503`; outro app nunca consultado.
- [ ] **Step 2: Implementar `credential_cache.py` e `external_telemetry.py`**
  Implemente cache com TTL 30s via `asyncio`/timestamp e task de refresh periódico (sem chamar control_api por requisição); endpoint reutiliza `serialize`/`cursor` e `store.query`, mas monta `{items, next_cursor}` no contrato novo e usa `settings.app_id` como escopo.
- [ ] **Step 3: Configurar nginx e compose**
  Adicione location `/ext/` em `client/frontend/nginx.conf` com `proxy_http_version 1.1`, preservando `Authorization` e sem injetar token; garanta que `telemetry_edge` esteja acessível pelo nginx (`WS_BACKEND_URL` pattern/extra env ou mesma rede).
- [ ] **Step 4: Rodar testes**
  Run: `poetry -C client/services/telemetry_edge run pytest tests/test_credential_cache.py tests/test_external_telemetry.py -q`
  Expected: PASS.
- [ ] **Step 5: Commit**
  ```bash
  git add client/services/telemetry_edge client/frontend/nginx.conf client/docker-compose.yml
  git commit -m "feat(telemetry-edge): expose authenticated external telemetry read endpoint (#ISSUE)"
  ```

---

### Task 7: Ciclo de vida da credencial no control_api

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/routes/board_integrations.py`, `tests/test_board_integrations.py`.
- Create: `linx_core/services/control_api/src/control_api/telemetry_read_credentials.py` (hash/prefix helpers), `tests/test_telemetry_read_credentials.py`.
- Modify: `linx_core/services/control_api/src/control_api/routes/internal.py` (rota interna de sync) e tests.

**Interfaces:**
- Produces: `generate_read_token() -> tuple[str, str, str]` retornando `(token, token_prefix, token_hash)` com `token = "linx_brd_" + secrets.token_urlsafe(32)` e `token_hash = sha256(token.encode()).hexdigest()`.
- Produces: `POST .../board-integrations` retorna `BoardIntegrationResponse` + `token: str` (uma vez), `endpoint_path="/ext/telemetry"`; `POST .../board-integrations/{id}/rotate-token` retorna `{token, token_prefix, endpoint_path}` e substitui hash/prefix; `PATCH` só `enabled`; `credentials_encrypted` guarda JSON cifrado com `{"token_hash", "token_prefix"}` via `encrypt_secret`, sem `device_tokens`.
- Produces: `GET /internal/v1/applications/{app_id}/telemetry-read-credential` (autenticada por `X-Edge-Service-Token`/`X-Linx-App-Id`) retorna `{enabled, token_hash, token_prefix}` ou 404 se app inexistente.

- [ ] **Step 1: Escrever testes**
  Assertar token criado/rotacionado retornado uma vez, prefixo estável, hash persistido cifrado, listagem sem token/hash, rotação invalida hash anterior, `GET /internal/.../telemetry-read-credential` só responde para o app do header e retorna `enabled=false` quando desabilitado.
- [ ] **Step 2: Implementar helpers e rotas**
  Crie `telemetry_read_credentials.py` reutilizando `encrypt_secret`/`decrypt_secret` e `load_secret_encryption_key`; ajuste `board_integrations.py` para o novo contrato; adicione rota interna em `internal.py` com auth de serviço existente.
- [ ] **Step 3: Rodar testes**
  Run: `poetry -C linx_core/services/control_api run pytest tests/test_board_integrations.py tests/test_telemetry_read_credentials.py -q`
  Expected: PASS.
- [ ] **Step 4: Commit**
  ```bash
  git add linx_core/services/control_api
  git commit -m "feat(board): manage dedicated telemetry read tokens and sync endpoint (#ISSUE)"
  ```

---

### Task 8: UI do card ThingsBoard para gerar/rotacionar endpoint

**Files:**
- Modify: `client/frontend/src/services/boardIntegration.ts`, `client/frontend/src/services/boardIntegration.test.ts`.
- Modify: `client/frontend/src/pages/applications/BoardIntegrationCard.tsx`, `BoardIntegrationCard.test.tsx`.

**Interfaces:**
- Produces: `BoardIntegrationService.create` retorna `BoardIntegrationCreated` com `{integration, token}` (ou campos equivalentes do backend) e `rotateToken(tenantId, appId, id)`; tipos sem `base_url`/`device_tokens`/deliveries.
- Produces: URL exibida = `window.location.origin + '/ext/telemetry'`; token visível somente no estado local após criação/rotação; botões Gerar endpoint, Copiar URL/token, Rotacionar, Desabilitar/Habilitar, Excluir.

- [ ] **Step 1: Escrever testes do componente**
  Testes: estado vazio mostra ação de gerar; criar exibe URL/token uma vez; fechar/recarregar não reexibe token; rotacionar substitui token exibido; desabilitar/ excluir chamam service correto; listagem nunca mostra token.
- [ ] **Step 2: Atualizar service e tipos**
  Ajuste `boardIntegration.ts` ao contrato do Task 7; exponha `endpoint_path` e `has_credential`/`token_prefix`; remova `DeviceTokens`, `BoardDelivery` e `listDeliveries`.
- [ ] **Step 3: Atualizar componente**
  Reescreva `BoardIntegrationCard.tsx` com o fluxo de geração/rotação/cópia/URL e ações de enabled/delete; use `window.location.origin` para montar `https://<host>/ext/telemetry` (em dev `http://...`), sem hardcode de domínio.
- [ ] **Step 4: Rodar testes/lint**
  Run: `cd client/frontend && npm run test -- BoardIntegrationCard boardIntegration && npm run lint`
  Expected: PASS.
- [ ] **Step 5: Commit**
  ```bash
  git add client/frontend/src/services/boardIntegration.ts client/frontend/src/services/boardIntegration.test.ts client/frontend/src/pages/applications/BoardIntegrationCard.tsx client/frontend/src/pages/applications/BoardIntegrationCard.test.tsx
  git commit -m "feat(frontend): generate and manage telemetry read endpoint in ThingsBoard card (#ISSUE)"
  ```

---

### Task 9: Remover `telemetry_edge`/`timescaledb-central` da implantação e atualizar proxy externo

**Files:**
- Delete: `linx_core/services/telemetry_edge/` (código/testes/docs do serviço central, após o pacote do tenant estar completo).
- Modify: `linx_core/docker-compose.yml`, `infra/docker-compose.yml`, `infra/docker-compose.base.yml`, `infra/kubernetes/base/telemetry-edge.yaml`, `infra/kubernetes/linx-secrets.example.env`, `.github/workflows/backend-ci.yml` (variáveis do central).
- Modify: `linx_core/services/integration_edge/src/integration_edge/config.py`, `proxy.py`, tests `linx_core/services/integration_edge/tests/...`.
- Modify: `docs/integracoes/thingsboard.md`, `docs/runbooks/thingsboard-ui.md`, `docs/api-externa/integration-guide.md`, `docs/arquitetura/sistema-linx.mmd`.

**Interfaces:**
- Produces: nenhum serviço `telemetry_edge` central nem DSN `TELEMETRY_STORE_URL`/`timescaledb-central` em compose/deploy/config ativos; `integration_edge` resolve o edge do tenant por `ApplicationInstance.telemetry_edge_url` (via `control_api` internal endpoint ou leitura compartilhada), com fallback explícito de configuração para testes.
- Produces: documentação apontando para endpoint `GET https://<FRONTEND_DOMAIN>/ext/telemetry` e remoção do outbound/entregas.

- [ ] **Step 1: Atualizar integration_edge**
  Adicione teste que asserta que proxy usa URL do tenant do app (não URL central fixa); implemente resolução via `control_api` interno/`ApplicationInstance.telemetry_edge_url` e remova/neutra `telemetry_edge_url` global obrigatória quando aplicável.
- [ ] **Step 2: Remover configs de deploy e código central**
  Retire `telemetry_edge` central e `TELEMETRY_STORE_URL`/`timescaledb-central` dos Compose/K8s/secrets/CI e apague `linx_core/services/telemetry_edge/`; mantenha apenas referências históricas em docs de migração.
- [ ] **Step 3: Atualizar docs/runbook**
  Reescreva `docs/integracoes/thingsboard.md` e runbook para o fluxo `GET /ext/telemetry` com token dedicado e isolamento por tenant; remova instruções de `device_tokens`/entregas.
- [ ] **Step 4: Rodar testes/lint**
  Run: `poetry -C linx_core/services/integration_edge run pytest -q && poetry -C linx_core/services/control_api run pytest -q`
  Expected: PASS.
- [ ] **Step 5: Commit**
  ```bash
  git rm -r linx_core/services/telemetry_edge
  git add linx_core/docker-compose.yml infra linx_core/services/integration_edge docs .github/workflows/backend-ci.yml
  git commit -m "chore(telemetry): decommission central telemetry edge and update tenant routing (#ISSUE)"
  ```

---

### Task 10: Verificação ponta a ponta e limpeza final

**Files:**
- Modify: `docs/superpowers/specs/2026-12-14-tenant-telemetry-read-endpoint-design.md` (marcar decisões implementadas, se necessário).
- Test: `tests/integration/telemetry/` (novo teste de contrato do endpoint tenant) e `client/services/telemetry_edge/tests/test_e2e_contract.py`.

**Interfaces:**
- Produces: teste de contrato que sobe `create_app(with_lifespan=False)` do tenant edge com store fake/real e verifica `GET /api/v1/ext/v1/telemetry` com `dev_eui`, paginação e erros; teste de compose/nginx que verifica `/ext/telemetry` roteando até o edge.

- [ ] **Step 1: Escrever testes de contrato**
  Assertar resposta `{items, next_cursor}`, filtro `dev_eui`, isolamento de app e status de erro; assertar que proxy `/ext/` preserva `Authorization` e não cai em `/api/`.
- [ ] **Step 2: Rodar suíte completa relevante**
  Run: `poetry -C client/services/telemetry_edge run pytest -q && poetry -C client/services/telemetry_consumer run pytest -q && poetry -C linx_core/services/control_api run pytest -q && poetry -C linx_core/services/identity_api run pytest -q && cd client/frontend && npm run test && npm run lint`
  Expected: PASS (ou registrar falhas externas de ambiente sem mascará-las).
- [ ] **Step 3: Revisar buscas por resíduos**
  Run: `rg -n "board_deliveries|device_tokens|board_worker|TELEMETRY_STORE_URL|timescaledb-central|base_url.*thingsboard" linx_core client docs`
  Expected: só referências históricas/migração explicitamente justificadas; nenhum caminho ativo quebrado.
- [ ] **Step 4: Commit final**
  ```bash
  git add tests/integration/telemetry client/services/telemetry_edge/tests docs/superpowers/specs/2026-12-14-tenant-telemetry-read-endpoint-design.md
  git commit -m "test(telemetry): verify tenant read endpoint end to end (#ISSUE)"
  ```
