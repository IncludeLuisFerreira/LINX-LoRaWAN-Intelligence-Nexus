# API externa headless + telemetria push (issue #367)

Status: proposta para aprovação (v2 — escopo ampliado)
Data: 2026-12-12
Issue: #367

## 1. Intenção e por quê

Permitir que o cliente opere a LINX **sem o painel próprio**: ele mantém o
próprio ERP/painel (feito por terceiro ou por programador próprio) e usa a LINX
como camada de gestão de aplicações, devices, alertas, downlinks **e
telemetria**.

Duas entregas encadeadas:

1. **Fase 1 (base)** — API Key vinculada à aplicação, autenticação na API
   externa e operações de leitura/escrita por escopo (apps, devices, alertas,
   downlinks), sem depender do frontend. A chave é criada/rotacionada por JWT na
   tela da aplicação e exibida **uma única vez**.
2. **Telemetria push** — o integrador **recebe** telemetria, em vez de puxar.
   Motivos decididos: (i) evitar *busy-wait*/polling no serviço do terceiro;
   (ii) reduzir o delay entre a medição e a chegada ao dashboard do cliente.
   Mecanismos: **webhooks** (server-to-server) e **stream SSE** (dashboard),
   além de **consulta histórica** para backfill/replay.

Esta entrega também remove a dívida do `TENANT_SERVICE_TOKEN` global,
substituindo-o por credencial interna derivada por aplicação.

## 2. Escopo

### 2.1 Goals

- API Key por aplicação (prefixo de lookup, HMAC-SHA256 + pepper, comparação em
  tempo constante).
- Gestão de credenciais (criar/listar/rotacionar/revogar) exclusivamente por
  JWT de admin do tenant.
- API externa: aplicação, devices (read/write), alertas, downlinks.
- Caminho central de telemetria (abordagem B) alimentando webhooks, stream e
  consulta histórica.
- Webhooks com assinatura HMAC, retry e log de entregas.
- Stream SSE autenticado por API Key (com alternativa de ticket para browser).
- Consulta histórica de telemetria (`from`/`to`/`limit`) servida do store
  central.
- Serviço `integration-edge` (request/response) e serviço `telemetry-edge`
  (consumidor central + fan-out) independentes do `docker-provisioner`.
- Auditoria de requisições externas sem corpo, query string, headers completos
  ou chave.
- Documentação de integração em padrão de mercado (OpenAPI + quickstart +
  exemplos de código), entrega final.
- Remoção do `TENANT_SERVICE_TOKEN` global.

### 2.2 Non-goals (desta fase)

- **Gateways LoRaWAN**: não expostos ao externo **nem ao cliente interno** por
  enquanto (decisão explícita do responsável).
- OAuth2 Authorization Code / client credentials dinâmico; somente API Keys
  estáticas.
- WebSocket para o stream externo (escolhido SSE); o WS interno do dashboard
  LINX permanece como está.
- Device profile CRUD (hoje list-only); apenas leitura.
- Dashboard externo, billing, faturamento por requisição ou medição de uso
  comercial.
- Alterações no motor de regras ou no fluxo MQTT → RabbitMQ (a não ser o
  consumo central novo, §4.7).
- Sidecar do edge no `docker-provisioner`.

### 2.3 Anti-goals

- Chave de API em `localStorage`, `sessionStorage`, IndexedDB ou cookie.
- Chave em logs, listagens, corpo de auditoria ou query string.
- Expor `/internal/*` pelo gateway.
- Edge/telemetry-edge confiarem em escopo/identidade enviados pelo cliente.
- Polling como mecanismo primário de telemetria (a consulta histórica existe
  para backfill/replay, não para espera ocupada).

## 3. Abordagens consideradas

1. **PR único** com todas as camadas — review e rollback ruins; alto risco de
   regressão cruzada. Descartada.
2. **Fatias verticais em PRs** (escolhida) — base compartilhada → control_api →
   edge → infra → frontend → dívida do token → telemetria central → webhooks →
   stream → docs. Cada fatia testada e revertível isoladamente.
3. **Spike do edge primeiro** — validaria cache/rate-limit cedo, mas o contrato
   de validação no `control_api` seria inventado sem base. Descartada.

Para **telemetria**:

- **A — Proxy até o pod do tenant (DinD)** — atravessa o isolamento DinD e exige
  service discovery por-app. Descartada.
- **B — Caminho central** (escolhida) — consumidor central assina o stream
  agregado e alimenta store central + fan-out.
- **C — Endpoint externo no stack do tenant** — empurra complexidade pro DinD.
  Descartada.

Para **entrega de telemetria**: push (webhooks + SSE) em vez de pull, pelos
motivos da §1. Para **stream**: SSE em vez de WebSocket (uma via, auto-reconnect
de `EventSource`, padrão Stripe/OpenAI).

## 4. Arquitetura

### 4.1 Fluxo request/response (Fase 1, inalterado)

```text
Cliente -> https://.../api/v1/ext/v1/... -> api-gateway (nginx)
        -> integration-edge:8000
            1. Authorization: Bearer linx_live_...
            2. valida formato e extrai key_prefix
            3. cache Redis ext:cred:{prefix} (TTL 30s)
            4. miss -> POST control_api /internal/v1/api-credentials/validate
            5. app_id do path != credential.application_id -> 404
            6. rate limit por credential_id -> 429 + Retry-After + X-RateLimit-*
            7. escopo exigido -> 403
            8. proxy para backend (control_api ou telemetry-edge, §4.6)
            9. auditoria em lote best-effort
```

Headers internos edge → backend:

```text
X-Edge-Service-Token: <EDGE_SERVICE_TOKEN>
X-Linx-Credential-Id: <uuid>
X-Linx-App-Id: <uuid>
X-Linx-Request-Id: <uuid>
X-Linx-Client-IP: <ip>
```

O backend **não confia** nos escopos do edge: recarrega a credencial e revalida
`credential_id`, `application_id`, `revoked_at`, `expires_at` e escopos.

### 4.2 Chave de API (inalterado)

```text
linx_live_<base64url(32 bytes aleatórios, sem padding)>   # 43 chars aleatórios
```

- `key_prefix`: `linx_live_` + primeiros 8 chars do segmento aleatório
  (**18 chars** no total; coluna `varchar(24)`).
- `key_hash`: `HMAC-SHA256(API_KEY_PEPPER, chave_completa)` em `bytea`.
- Lookup por `key_prefix`; verificação com `hmac.compare_digest`.
- `hash_version = 1` nesta fase (permite rotação futura de pepper).
- Colisão de prefixo na criação: regenerar (limite de tentativas).
- A chave completa só existe na resposta de criação/rotação.

### 4.3 Escopos

Allowlist imutável:

| Escopo | Rotas |
|---|---|
| `apps:read` | `GET /apps/{app_id}` |
| `devices:read` | `GET /apps/{app_id}/devices` |
| `devices:write` | `POST /apps/{app_id}/devices`, `DELETE /apps/{app_id}/devices/{dev_eui}` |
| `alerts:read` | `GET /apps/{app_id}/alerts` |
| `downlinks:write` | `POST /apps/{app_id}/devices/{dev_eui}/downlinks` |
| `telemetry:read` | `GET /apps/{app_id}/devices/{dev_eui}/telemetry`, `GET /apps/{app_id}/telemetry`, `GET /apps/{app_id}/stream` |
| `webhooks:write` | `POST/PATCH/DELETE /apps/{app_id}/webhooks` |
| `webhooks:read` | `GET /apps/{app_id}/webhooks`, `GET /apps/{app_id}/webhooks/{id}/deliveries` |

- Escopo desconhecido na criação → `422`.
- Defaults de UI: `apps:read`, `devices:read`, `alerts:read`, `telemetry:read`.
- `devices:write`, `downlinks:write` e `webhooks:write` exigem seleção explícita.
- Ausência do escopo na rota → `403`.
- API Key nunca gerencia credenciais.

### 4.4 Modelo de dados

Migration nova no `identity_api`; modelos em `linx_shared.models`.

#### `api_credentials` (inalterado da Fase 1)

| Coluna | Tipo | Regra |
|---|---|---|
| `id` | UUID PK | Python `uuid4` |
| `application_id` | UUID FK `application.id` | `ON DELETE CASCADE`, index |
| `name` | varchar(100) | obrigatório |
| `key_prefix` | varchar(24) | único, index |
| `key_hash` | bytea | HMAC-SHA256, obrigatório |
| `hash_version` | smallint | default 1 |
| `scopes` | JSONB | default `[]`; check `jsonb_typeof = 'array'` |
| `expires_at` | timestamptz | nullable; futuro na criação |
| `revoked_at` | timestamptz | nullable |
| `last_used_at` | timestamptz | nullable; throttle 1x/min |
| `rotated_from_id` | UUID FK `api_credentials.id` | nullable, `ON DELETE SET NULL` |
| `created_by` | UUID FK `user.id` | nullable, `ON DELETE SET NULL` |
| `created_at` | timestamptz | default `now()` |

Índices: `UNIQUE(key_prefix)`, `(application_id, revoked_at)`.

#### `api_request_log` (inalterado)

| Coluna | Tipo | Regra |
|---|---|---|
| `id` | bigserial PK | alto volume |
| `credential_id` | UUID FK `api_credentials.id` | `ON DELETE SET NULL` |
| `application_id` | UUID FK `application.id` | `ON DELETE SET NULL` |
| `method` | varchar(10) | obrigatório |
| `path` | text | só path, sem query string |
| `status_code` | integer | obrigatório |
| `latency_ms` | integer | obrigatório |
| `client_ip` | inet | nullable |
| `user_agent` | text | nullable, truncado 512 |
| `request_id` | UUID | correlação |
| `created_at` | timestamptz | default `now()`, index |

Índices: `(application_id, created_at desc)`, `(credential_id, created_at desc)`.
Retenção documentada de 90 dias.

#### `webhook_endpoints` (novo)

| Coluna | Tipo | Regra |
|---|---|---|
| `id` | UUID PK | Python `uuid4` |
| `application_id` | UUID FK `application.id` | `ON DELETE CASCADE`, index |
| `credential_id` | UUID FK `api_credentials.id` | `ON DELETE SET NULL` (dono da criação) |
| `url` | text | obrigatório; validação `https://` em produção |
| `secret` | bytea | HMAC do cliente; nunca devolvido em listagem |
| `events` | JSONB | allowlist de tipos (ex.: `["up", "join"]`); default `["up"]` |
| `enabled` | boolean | default `true` |
| `created_at` | timestamptz | default `now()` |
| `updated_at` | timestamptz | default `now()` |

Índice: `(application_id, enabled)`.

#### `webhook_deliveries` (novo)

| Coluna | Tipo | Regra |
|---|---|---|
| `id` | bigserial PK | alto volume |
| `webhook_id` | UUID FK `webhook_endpoints.id` | `ON DELETE CASCADE` |
| `application_id` | UUID FK `application.id` | `ON DELETE CASCADE` |
| `event_id` | UUID | idempotência; correlaciona o evento |
| `event_type` | varchar(32) | obrigatório |
| `status` | varchar(16) | `pending`/`success`/`failed`/`dead` |
| `attempts` | smallint | default 0 |
| `last_status_code` | integer | nullable |
| `last_error` | text | nullable, truncado 512 |
| `next_attempt_at` | timestamptz | nullable |
| `created_at` | timestamptz | default `now()`, index |
| `completed_at` | timestamptz | nullable |

Índices: `(webhook_id, created_at desc)`, `(next_attempt_at) WHERE status IN
('pending','failed')` (fila de retry), `(application_id, created_at desc)`.

#### Store central de telemetria (novo, TimescaleDB)

Schema equivalente ao `client/db/schema.sql`, mas central (tabela `telemetry`
com coluna `app_id` já presente) e particionado por tempo:

```sql
CREATE TABLE telemetry (
    time TIMESTAMPTZ NOT NULL,
    app_id TEXT NOT NULL,
    dev_eui TEXT NOT NULL,
    payload JSONB NOT NULL,
    rssi INT, snr FLOAT,
    event_type TEXT NOT NULL
);
SELECT create_hypertable('telemetry', 'time', if_not_exists => TRUE);
CREATE INDEX telemetry_app_dev_time_idx ON telemetry (app_id, dev_eui, time DESC);
CREATE INDEX telemetry_app_time_idx ON telemetry (app_id, time DESC);
```

- Retenção via política de drop/compressão documentada (ex.: 90 dias).
- É o que alimenta a consulta histórica e o replay do stream.

### 4.5 `control_api` (Fase 1 + webhook config)

Config nova: `api_key_pepper`, `ext_redis_url`, `ext_cache_ttl_seconds`,
`ext_api_rate_limit_default`, `ext_rate_limit_fail_open`, `edge_service_token`.

Módulos/routers (Fase 1, §4.1–4.3 já descritos):

- `api_credentials.py` + `routes/api_credentials.py` (JWT): CRUD/rotate/revoke.
- `routes/external.py` (`/internal/v1/...`, `X-Edge-Service-Token`): apps,
  devices, alerts, downlinks.
- `routes/internal_credentials.py`: `POST /internal/v1/api-credentials/validate`
  e `POST /internal/v1/api-request-logs`.

Novo (webhooks):

- `routes/webhooks.py` (JWT ou API Key via edge): CRUD de `webhook_endpoints`;
  `secret` gerado/rotacionado pelo cliente, exibido uma vez; nunca em listagem.
- `routes/internal_webhooks.py` (`/internal/v1/webhooks`): entrega — consulta
  endpoints ativos por `application_id` e registra `webhook_deliveries`; usado
  pelo `telemetry-edge` para persistir estado de entrega.
- Rotas internas de telemetria (`/internal/v1/telemetry`): delegação de consulta
  histórica ao `telemetry-edge` quando o edge não a serve diretamente
  (decisão de roteamento na §4.6).

Semântica já definida: `app_id` sempre derivado da credencial (divergente →
`404`); paginação `limit`/`offset` (máx 100); erros `{"detail": "..."}`.

### 4.6 `integration-edge` (Fase 1 + roteamento de telemetria)

- Rotas externas públicas em `/api/v1/ext/v1/...` + `openapi.json` dedicado.
- Auth/cache/rate-limit/auditoria como na §4.1.
- Roteamento por caminho:
  - `apps/{id}`, `devices`, `alerts`, `downlinks`, `webhooks` (config) →
    `control_api /internal/v1/...`.
  - `telemetry` (histórico) e `stream` → `telemetry-edge` (que valida o header
    interno `X-Edge-Service-Token` da mesma forma).
- SSE: o edge **não** pode bufferizar o stream; para `/stream` o edge faz
  *pass-through* (proxy de stream) mantendo a conexão longa.

### 4.7 Caminho central de telemetria (novo — abordagem B)

Topologia atual (confirmada no código):

- Broker RabbitMQ **central**; exchange **topic por app** `linx.telemetry.{app_id}`.
- Routing key `application.{app_id}.device.{dev_eui}.{event_type}`.
- O middleware `routing` declara a fila **`linx.telemetry.audit`** ligada com
  binding `#` a todos os exchanges de app — **agrega toda a plataforma e hoje
  não tem consumidor**.

Novo serviço **`telemetry-edge`**:

1. Consome o stream agregado: fila dedicada `linx.telemetry.central` (binding
   `#`) — ou reusa `linx.telemetry.audit`; decisão do construtor (§11).
2. Grava no **store central** TimescaleDB (§4.4) com dedup por
   `(app_id, dev_eui, time, event_type)`.
3. Fan-out em memória/Redis por `app_id` para:
   - **broadcast SSE** (conexões ativas daquela aplicação);
   - **enfileiramento de webhook** (entrega com retry, §4.8).

O `telemetry-edge` **não** acessa o banco por-app nem os containers DinD.

### 4.8 Webhooks (novo)

- **Registro** via API Key (`webhooks:write`) na UI ou na API: URL, eventos,
  segredo (exibido uma vez). `enabled` default `true`.
- **Assinatura** (padrão Stripe):
  - Header `X-Linx-Signature: t=<unix>,v1=<hex>`.
  - `v1 = HMAC-SHA256(secret, t + "." + corpo)`; comparação em tempo constante.
  - Headers extras: `X-Linx-Event` (tipo), `X-Linx-Event-Id` (uuid), `X-Linx-Delivery` (uuid).
- **Retry**: reusa a infra de outbox/jobs existente (`linx_shared/jobs/outbox.py`,
  `jobs_worker`) ou um worker dedicado `webhook_worker`; backoff exponencial
  (ex.: 5s, 25s, 2m, 10m, 30m, 1h…, máx 8 tentativas), depois `dead`.
- **Idempotência**: `X-Linx-Event-Id` permite dedup no integrador.
- **Log de entregas**: `webhook_deliveries` consultável via `webhooks:read`.
- Falha de entrega **não** afeta o stream nem a requisição de origem.

### 4.9 Stream SSE (novo)

- Endpoint `GET /api/v1/ext/v1/apps/{app_id}/stream` (`telemetry:read`).
- Eventos como `data:` JSON (mesmo envelope do `TelemetryItem`), com `id` e
  `event: <type>`.
- **Autenticação**:
  - server-to-server: header `Authorization: Bearer linx_live_...` (clientes
    HTTP conseguem).
  - browser (`EventSource` não envia header): **ticket efêmero assinado**
    (`type=stream`), obtido via `POST /apps/{app_id}/stream/tickets` (com a API
    Key) e passado como `?ticket=` — **nunca** a chave crua na query string.
- **Heartbeat** `: ping` a cada ~15–30s para manter a conexão e detectar queda.
- **Resume/replay**: `Last-Event-ID` + `id` dos eventos permitem re-assinar do
  store central após reconexão (backfill curto, janela documentada).

### 4.10 Consulta histórica (novo)

- `GET /apps/{app_id}/devices/{dev_eui}/telemetry?from&to&limit` (`telemetry:read`).
- `GET /apps/{app_id}/telemetry?from&to&limit` (todos os devices da app).
- Paginação cursor-based (`before`, compatível com o `telemetry_consumer`).
- Servida do **store central** pelo `telemetry-edge` (ou delegada via
  `control_api`; decisão de roteamento na §4.6). Não é polling para tempo real;
  é backfill/replay.

### 4.11 Gateway e Kubernetes (Fase 1 + telemetry-edge)

- `integration-edge` como na Fase 1 (Deployment/Service próprio, sem sidecar).
- Novo `infra/kubernetes/base/telemetry-edge.yaml` (Deployment, Service
  `telemetry-edge:8000`, readiness/liveness, `envFrom`).
- `api-gateway.yaml` e `linx_core/gateway/nginx.conf`: rota `^~ /api/v1/ext/`
  → `integration-edge`; o stream SSE exige `proxy_buffering off` e timeouts
  longos no gateway (documentar).
- Compose: serviço `telemetry_edge` com `depends_on: control_api, redis,
  rabbitmq, timescaledb-central`.
- CI: matriz de `integration_edge` + `telemetry_edge`; novo
  `publish-telemetry-edge.yml`.
- O gateway **não** roteia `/internal/*`.

### 4.12 Frontend

- Card/aba **Integrações** (API Keys) como na Fase 1.
- Novo card/aba **Webhooks**: listar/criar/editar/desativar endpoints, exibir
  segredo uma vez, listar entregas (`deliveries`).
- Regra de não persistência da chave/segredo em storage/cookie mantida para
  todos os segredos.

### 4.13 Remoção do `TENANT_SERVICE_TOKEN` global (inalterado)

Derivação por aplicação, sem coluna nova:

```text
APP_SERVICE_TOKEN = base64url(HMAC-SHA256(APP_SERVICE_TOKEN_PEPPER, app_id))
```

- `docker_provisioner` deriva por app e injeta `APP_SERVICE_TOKEN` + `APP_ID`;
  remove `TENANT_SERVICE_TOKEN`.
- `control_api/grpc_server.py` valida a credencial da aplicação contra `APP_ID`.
- `client/tenant_app` lê `APP_SERVICE_TOKEN` e compara com o header recebido.
- Remover o campo global de `shared/core/config.py`, compose, secrets,
  manifests e testes; busca no repo retorna zero `TENANT_SERVICE_TOKEN`.
- Rollout: containers antigos reprovisionados; janela documentada.

## 5. Contrato externo

Base: `/api/v1/ext/v1`

### 5.1 REST

| Método | Rota | Escopo | Resultado |
|---|---|---|---|
| GET | `/apps/{app_id}` | `apps:read` | `200` app |
| GET | `/apps/{app_id}/devices` | `devices:read` | `200` lista paginada |
| POST | `/apps/{app_id}/devices` | `devices:write` | `201` device |
| DELETE | `/apps/{app_id}/devices/{dev_eui}` | `devices:write` | `204` |
| GET | `/apps/{app_id}/alerts` | `alerts:read` | `200` lista paginada |
| POST | `/apps/{app_id}/devices/{dev_eui}/downlinks` | `downlinks:write` | `202 {"status":"queued"}` |
| GET | `/apps/{app_id}/devices/{dev_eui}/telemetry` | `telemetry:read` | `200` página + cursor |
| GET | `/apps/{app_id}/telemetry` | `telemetry:read` | `200` página + cursor |
| GET | `/apps/{app_id}/webhooks` | `webhooks:read` | `200` lista |
| POST | `/apps/{app_id}/webhooks` | `webhooks:write` | `201` endpoint + segredo uma vez |
| PATCH | `/apps/{app_id}/webhooks/{id}` | `webhooks:write` | `200` |
| DELETE | `/apps/{app_id}/webhooks/{id}` | `webhooks:write` | `204` |
| GET | `/apps/{app_id}/webhooks/{id}/deliveries` | `webhooks:read` | `200` lista |
| POST | `/apps/{app_id}/stream/tickets` | `telemetry:read` | `200 {ticket, expires_in}` |
| GET | `/openapi.json` | pública | spec só externa, rate-limited por IP |

### 5.2 Stream (SSE)

- `GET /apps/{app_id}/stream` — `Authorization: Bearer` (server) ou `?ticket=`
  (browser).
- Eventos `data:` + `event:` + `id:`; heartbeat `: ping`.

### 5.3 Webhook (push)

- `POST <url>` com `Content-Type: application/json`, corpo = envelope do evento,
  headers `X-Linx-Signature`, `X-Linx-Event`, `X-Linx-Event-Id`,
  `X-Linx-Delivery`. Retry com backoff; resposta `2xx` = sucesso.

Regras de erro comuns: chave inválida/revogada/expirada → `401`; escopo → `403`;
app divergente → `404`; rate limit → `429` + `Retry-After` + `X-RateLimit-*`;
paginação `limit` ≤ 100; erros `{"detail": "..."}`.

## 6. Segurança e auditoria

- Pepper/segredos só em env/secret; `repr=False`; nunca no banco/log.
- HMAC + `compare_digest`; nenhuma comparação de string direta.
- `X-Edge-Service-Token` obrigatório nas rotas internas; rotas internas não
  expostas pelo gateway.
- Revalidação integral no backend a cada requisição (não confiar no edge).
- Auditoria de requisições: `method`, `path` sem query, status, latência, IP,
  UA truncado, request id; nunca Authorization/chave/corpo/headers completos.
- Segredo de webhook exibido uma vez; assinatura `X-Linx-Signature` verificável
  pelo integrador; `X-Linx-Event-Id` para idempotência.
- Stream: chave nunca em query string (ticket efêmero para browser); TLS
  obrigatório; `proxy_buffering off` no gateway para não reter o stream.
- `last_used_at` no máximo 1x/min por chave.
- Revogação/rotação invalida cache; propagação ≤ 30s.

## 7. Testes

- `shared`: geração/prefixo/hash/pepper/escopos/colisão.
- `identity_api`: migration up/down e constraints (credenciais + webhooks).
- `control_api`: credenciais (JWT), isolamento de app, escopos, expiração,
  revogação, rotação, auditoria, webhooks CRUD, `/internal` auth, Redis
  indisponível.
- `integration_edge`: auth, cache, invalidação, rate limit/Retry-After, proxy,
  isolamento A→B (404), auditoria best-effort, openapi só externa, pass-through
  de SSE sem bufferizar.
- `telemetry_edge`: consumo do stream central, escrita no store central, dedup,
  fan-out por app, broadcast SSE, heartbeat, resume por `Last-Event-ID`,
  enfileiramento de webhook.
- `webhook_worker` (ou outbox): assinatura HMAC, retry/backoff, dead-letter,
  idempotência por `X-Linx-Event-Id`, log de entregas, falha não derruba stream.
- Frontend: serviço, card de chaves, card de webhooks, detalhe, não persistência
  de segredos.
- Infra: compose config, kustomize build/validate, nginx syntax (incluindo
  `proxy_buffering off` no `/stream`).
- Integração E2E: subir control_api + integration-edge + telemetry-edge +
  rabbitmq + timescaledb-central; criar chave; criar device; injetar telemetria
  na fila central; confirmar SSE, webhook (assinatura válida) e consulta
  histórica; isolamento A→B; revogação → 401/403.
- Regressão global: `pytest`, `npm test/lint/build`, `mypy`, linters.

## 8. Fatias de entrega (ordem)

1. **A — shared/DB**: `api_keys.py`, modelos (credenciais, webhooks), migrations,
   testes.
2. **B — control_api**: config/segredos, serviço de credenciais, rotas JWT,
   validação interna, rotas externas internas, webhooks CRUD, auditoria, testes.
3. **C — integration-edge**: serviço, auth/cache/rate-limit/proxy/audit,
   OpenAPI, pass-through SSE, testes.
4. **D — infra/k8s/gateway/CI**: compose, nginx, manifests, kustomize,
   workflows, secrets/env examples.
5. **E — frontend**: card de chaves e card de webhooks, modais, testes.
6. **F — dívida do token**: derivação por app, remoção do global, isolamento
   A/B, busca negativa.
7. **G — telemetria central**: `telemetry-edge` consumidor + store central +
   fan-out, testes.
8. **H — webhooks**: entrega, assinatura, retry, log, testes.
9. **I — stream SSE**: broadcast, ticket para browser, resume, testes.
10. **J — docs de integração**: OpenAPI final + guia de integração (quickstart,
    exemplos de código, autenticação, assinatura, idempotência, limites), padrão
    de mercado.

C/B dependem de A. D depende de C. E depende de B. F é independente de C/D/E.
G depende de B (validação de credencial). H e I dependem de G. J depende de
C+H+I. Cada fatia é um PR com issue/follow-up e validação própria.

## 9. Riscos e mitigação

- **Chave/segredo exibido uma vez**: perda exige rotação; UI avisa.
- **Redis novo no control_api**: indisponibilidade não derruba operações JWT;
  cache/last-used best-effort; validação interna sem Redis funciona.
- **Rate limit fail-closed**: default `false` evita bypass; readiness sinaliza.
- **Stream long-lived no gateway**: `proxy_buffering off`, timeouts, heartbeat;
  testar reconexão e resume.
- **Store central novo**: volume/retenção documentados; hypertable + índices;
  dedup para tolerar redelivery do RabbitMQ.
- **Assinatura de webhook**: nunca logar segredo; teste de que o segredo não
  aparece em `deliveries` nem logs.
- **Colisão de prefixo**: regeneração com limite.
- **Remoção do token global**: reprovisionamento de containers; janela
  documentada e healthcheck.
- **Alerts sem app_id**: join com `Rule`; índice para performance.
- **Consumidor central competindo com per-app**: fila própria (`linx.telemetry.central`)
  para não roubar mensagens do `telemetry_consumer` por-app.

## 10. Critérios de aceite

1. Chave criada devolve a chave completa uma única vez; banco só `key_prefix` e
   `key_hash`; listagem nunca devolve a chave.
2. Nenhum segredo (chave ou segredo de webhook) em `localStorage`,
   `sessionStorage`, cookie, IndexedDB, logs ou corpo de auditoria.
3. Revogar chave → `401` em ≤ 30s em todas as réplicas; rotação invalida a
   anterior imediatamente.
4. Chave da app A acessando `/apps/{app_id_de_B}` → `404` (nunca dados da B).
5. `POST .../downlinks` sem `downlinks:write` → `403`; com escopo → `202` e
   enfileirado no ChirpStack.
6. Rate limit por `credential_id` → `429` + `Retry-After` + `X-RateLimit-*`.
7. Toda requisição externa gera `api_request_log` sem corpo/query/chave; falha
   de auditoria não derruba a API.
8. `GET /openapi.json` lista só as rotas externas.
9. `/internal/*` não exposto pelo gateway; `/api/v1/ext/*` funciona em Compose
   e K8s.
10. Telemetria injetada na fila central aparece no stream SSE da app correta
    (e não na de outra app) com latência compatível com tempo real.
11. Webhook disparado para o endpoint registrado com `X-Linx-Signature` válida
    (integrante consegue verificar) e `X-Linx-Event-Id`; entrega com falha é
    reenviada com backoff e registrada em `webhook_deliveries`.
12. Webhook/SSE de uma app nunca entrega telemetria de outra app.
13. Consulta histórica `from`/`to`/`limit` retorna do store central, isolada por
    app.
14. Stream browser autentica por ticket efêmero; chave nunca em query string.
15. Nenhum deploy/compose contém `TENANT_SERVICE_TOKEN`; token interno da app A
    não autentica a app B.
16. Endpoints de gestão de chave/webhook exigem a API Key correta (ou JWT para
    gestão de credenciais); chave não gerencia credenciais.
17. Guia de integração publicado (OpenAPI + quickstart + exemplos) cobrindo
    auth, assinatura, idempotência, retry e limites.
18. Testes, lint, typecheck e build verdes para `control_api`,
    `integration_edge`, `telemetry_edge`, `shared`, `identity_api`,
    `docker_provisioner`, `tenant_app` e frontend.

## 11. Decisões deixadas ao construtor

- Fila central: reusar `linx.telemetry.audit` ou criar `linx.telemetry.central`
  (binding `#`); recomendado fila dedicada para não confundir semântica de
  auditoria.
- Roteamento de histórico: edge → `telemetry-edge` direto vs edge →
  `control_api` → `telemetry-edge`; recomenda-se direto.
- Envelope exato dos eventos de webhook/SSE (reusar `TelemetryItem` do
  `telemetry_consumer`).
- Estratégia de batching/retry da auditoria e do webhook (valores iniciais na
  §4.8); reusar outbox existente vs worker dedicado.
- Biblioteca de rate limit/Redis (recomendado `redis` + Lua; sem `slowapi`).
- Formato interno dos payloads de device/downlink (reusar schemas do
  `control_api`).
- Tipo/duração do ticket de stream (janela de resume) e heartbeat.
- Detalhes visuais dos cards/modais, respeitando estados e não persistência de
  segredos.
