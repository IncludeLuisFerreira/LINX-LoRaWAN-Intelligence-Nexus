# Fase 1 — API externa headless (issue #367)

Status: proposta para aprovação
Data: 2026-12-12
Issue: #367

## 1. Intenção e por quê

Permitir que o cliente opere a LINX **sem o painel próprio**: ele mantém o
próprio ERP/painel e usa a LINX como camada de gestão de aplicações,
devices, alertas e downlinks.

Na Fase 1 o cliente recebe uma **API Key vinculada a uma aplicação**, autentica
com ela na API externa e executa operações de leitura/escrita permitidas por
escopo, sem depender do frontend da LINX. A chave é criada/rotacionada pelo
usuário autenticado por JWT na tela da aplicação e aparece em texto puro
**uma única vez**.

Esta entrega também remove a dívida do `TENANT_SERVICE_TOKEN` global,
substituindo-o por credencial interna derivada por aplicação.

## 2. Escopo

### 2.1 Goals

- API Key por aplicação, com prefixo de lookup, HMAC-SHA256 + pepper e
  comparação em tempo constante.
- Gestão de credenciais (criar/listar/rotacionar/revogar) exclusivamente por
  JWT de usuário admin do tenant.
- API externa Fase 1: aplicação, devices (read/write), alertas e downlinks.
- Serviço de borda `integration-edge` independente do `docker-provisioner`.
- Auditoria de requisições externas sem corpo, query string, headers completos
  ou chave.
- Remoção do `TENANT_SERVICE_TOKEN` global; credencial interna por aplicação.

### 2.2 Non-goals (Fase 1)

- Webhooks / telemetria em tempo real via RabbitMQ (Fase 2).
- Telemetria histórica/real-time na API externa; WebSocket/streaming.
- Banco de telemetria isolado por aplicação.
- Dashboard externo, billing, metering comercial.
- OAuth2 Authorization Code / client credentials dinâmico.
- Sidecar do edge no `docker-provisioner` e leitura de containers DinD.
- Alterações no motor de regras ou no fluxo MQTT → RabbitMQ.

### 2.3 Anti-goals

- Chave de API em `localStorage`, `sessionStorage`, IndexedDB ou cookie.
- Chave em logs, listagens, corpo de auditoria ou query string.
- Expor `/internal/*` pelo gateway.
- Edge confiar em escopos/identidade enviados pelo próprio cliente.

## 3. Abordagens consideradas

1. **PR único** com todas as camadas: planejamento rápido, review e rollback
   ruins; alto risco de regressão cruzada.
2. **Fatias verticais em PRs (escolhida)**: base compartilhada → control_api →
   edge → infra → frontend → dívida do token. Cada fatia tem testes e pode ser
   revertida isoladamente.
3. **Spike do edge primeiro**: validaria cache/rate-limit cedo, mas o contrato
   de validação no `control_api` seria inventado sem base, gerando retrabalho.

A opção 2 foi aprovada pelo responsável. A ordem detalhada está na §8.

## 4. Arquitetura

### 4.1 Fluxo externo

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
            8. proxy para control_api /internal/v1/...
            9. auditoria em lote best-effort
```

Headers internos edge → control:

```text
X-Edge-Service-Token: <EDGE_SERVICE_TOKEN>
X-Linx-Credential-Id: <uuid>
X-Linx-App-Id: <uuid>
X-Linx-Request-Id: <uuid>
X-Linx-Client-IP: <ip>
```

O `control_api` **não confia** nos escopos do edge: recarrega a credencial no
banco e revalida `credential_id`, `application_id`, `revoked_at`,
`expires_at` e escopos em toda requisição.

### 4.2 Chave de API

Formato:

```text
linx_live_<base64url(32 bytes aleatórios, sem padding)>   # 43 chars aleatórios
```

- `key_prefix`: `linx_live_` + primeiros 8 chars do segmento aleatório.
  **Correção em relação à tabela original da issue:** o prefixo tem **18
  caracteres** (`10 + 8`); a coluna será `varchar(24)`, não `varchar(16)`.
- `key_hash`: `HMAC-SHA256(API_KEY_PEPPER, chave_completa)` em `bytea`.
- Lookup por `key_prefix`; verificação do HMAC com `hmac.compare_digest`.
- `hash_version` permite rotação de pepper; `hash_version = 1` nesta fase.
- Colisão de prefixo na criação: regenerar a chave (limite de tentativas) e
  retornar erro interno se persistir.
- A chave completa só existe na resposta da criação/rotação. Banco, logs e
  listagens nunca a contêm.

### 4.3 Escopos

Allowlist imutável:

| Escopo | Rotas |
|---|---|
| `apps:read` | `GET /apps/{app_id}` |
| `devices:read` | `GET /apps/{app_id}/devices` |
| `devices:write` | `POST /apps/{app_id}/devices`, `DELETE /apps/{app_id}/devices/{dev_eui}` |
| `alerts:read` | `GET /apps/{app_id}/alerts` |
| `downlinks:write` | `POST /apps/{app_id}/devices/{dev_eui}/downlinks` |

- Escopo desconhecido na criação → `422`.
- Defaults de UI: `apps:read`, `devices:read`, `alerts:read`.
- `devices:write` e `downlinks:write` exigem seleção explícita.
- Ausência do escopo na rota → `403`.
- API Key nunca gerencia credenciais.

### 4.4 Modelo de dados

Migration nova no `identity_api`; modelos em `linx_shared.models`.

#### `api_credentials`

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

#### `api_request_log`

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
| `user_agent` | text | nullable, truncado em 512 |
| `request_id` | UUID | correlação |
| `created_at` | timestamptz | default `now()`, index |

Índices: `(application_id, created_at desc)`, `(credential_id, created_at desc)`.
Retenção inicial documentada de 90 dias (limpeza operacional fora desta fase).

### 4.5 `control_api`

Config nova:

- `api_key_pepper` (obrigatório quando houver credenciais; `require_secret`).
- `ext_redis_url` (default `redis://redis:6379/2`), `ext_cache_ttl_seconds=30`.
- `ext_api_rate_limit_default="60/minute"`, `ext_rate_limit_fail_open=false`.
- `edge_service_token` (obrigatório; separado dos demais tokens).

Módulos/routers:

- `api_credentials.py`: geração/validação/criação/rotação/revogação,
  `last_used_at` throttled via chave Redis `ext:lastused:{id}` (TTL 60s),
  invalidação de cache `ext:cred:{prefix}` na revogação/rotação.
- `routes/api_credentials.py` (JWT, `ensure_tenant_access(..., write=True)`):
  - `POST/GET /api/v1/tenant/{tenant_id}/applications/{app_id}/credentials`
  - `POST .../credentials/{credential_id}/rotate`
  - `DELETE .../credentials/{credential_id}`
- `routes/external.py` (`/internal/v1/...`, protegido por
  `X-Edge-Service-Token`): apps, devices, alerts, downlinks.
- `routes/internal_credentials.py`:
  - `POST /internal/v1/api-credentials/validate` (chave completa só do edge)
  - `POST /internal/v1/api-request-logs` (ingestão em lote)
- `require_scope(scope)` como dependência nas rotas internas.

Semântica:

- Aplicação do path sempre derivada da credencial; `app_id` divergente → `404`.
- `GET /internal/v1/apps/{app_id}` lê `Application` (nome, descrição, tags,
  timestamps).
- Devices: `GET` lista `Device` por `app_id`; `POST` cria via `ChirpStackClient`
  e persiste; `DELETE` remove no ChirpStack + banco (idempotente → `404` se
  inexistente).
- Alerts: `Alert` não tem `application_id`; consulta via
  `Alert JOIN Rule ON Alert.rule_id = Rule.id WHERE Rule.application_id = :app`.
  Adicionar índice `Alert(rule_id, triggered_at desc)` se necessário.
- Downlink: reusa `ChirpStackClient.enqueue`; resposta `202 {"status":"queued"}`.
- Paginação `limit`/`offset`, `limit` máximo 100.
- Erros `{"detail": "..."}`.

### 4.6 `integration-edge`

Novo serviço FastAPI em `linx_core/services/integration_edge/`.

- `main.py`, `config.py`, `auth.py`, `cache.py`, `rate_limit.py`, `proxy.py`,
  `audit.py`, `openapi.py`.
- Rotas externas públicas em `/api/v1/ext/v1/...` e `GET
  /api/v1/ext/v1/openapi.json` (spec dedicada, sem rotas internas).
- `GET /health` e `GET /ready` (checa Redis; `ready` degrada se Redis cair).
- Cache Redis com TTL 30s e invalidação por prefixo.
- Rate limit atômico via script Lua/Redis, janela deslizante, chave
  `ext:rl:{credential_id}`; resposta `429` com `Retry-After` e
  `X-RateLimit-Limit/Remaining/Reset`.
- `EXT_RATE_LIMIT_FAIL_OPEN=false` por default: Redis indisponível → `503`
  (fail-closed). `true` permite passar sem rate limit (documentado).
- Auditoria em fila limitada (ex.: 1000 itens); envio em lote a cada ~1s ou
  50 itens; falha não quebra a requisição; descarta os mais antigos se encher.
- O edge **não** consulta banco de telemetria nem containers.

### 4.7 Gateway e Kubernetes

- `linx_core/gateway/nginx.conf`: `location ^~ /api/v1/ext/` →
  `integration_edge:8000`.
- `infra/kubernetes/base/integration-edge.yaml`: Deployment 2 réplicas,
  Service `integration-edge:8000`, readiness/liveness `/health`, resources,
  `envFrom` config/secret.
- `infra/kubernetes/base/kustomization.yaml` inclui o manifest.
- `api-gateway.yaml`: rota `^~ /api/v1/ext/` → `integration-edge.linx...`.
- Compose: serviço `integration_edge` com `depends_on: control_api, redis`.
- CI: matriz de `integration_edge` em `backend-ci.yml`; novo
  `publish-integration-edge.yml` espelhando `publish-control-api.yml`.
- O gateway **não** roteia `/internal/*`; teste de configuração garante.

### 4.8 Frontend

- Card/aba **Integrações** em `ApplicationDetailPage`.
- `services/apiCredential.ts` com `list/create/rotate/revoke`.
- `ApiCredentialsCard.tsx`: prefixo mascarado, status
  (ativo/revogado/expirado), escopos, criado por, último uso; ações com
  confirmação.
- Modal de criação/rotação com seleção de escopos (defaults da §4.3,
  escrita explícita).
- Modal de exibição única: botão copiar, aviso de irreversibilidade, fechar
  limpa o estado; **proibido** persistir em storage/cookie.
- Testes: serviço, card, detalhe da aplicação e “chave não persiste após
  desmontar”.

### 4.9 Remoção do `TENANT_SERVICE_TOKEN` global

Estratégia escolhida: **derivação por aplicação, sem coluna nova**.

```text
APP_SERVICE_TOKEN = base64url(HMAC-SHA256(APP_SERVICE_TOKEN_PEPPER, app_id))
```

- Pepper novo `APP_SERVICE_TOKEN_PEPPER`, obrigatório e distinto dos demais.
- `docker_provisioner` deriva por app e injeta `APP_SERVICE_TOKEN` + `APP_ID`
  no container; remove `TENANT_SERVICE_TOKEN`.
- `control_api/grpc_server.py`: deriva a credencial esperada de `app_id` e
  compara em tempo constante; valida que o token pertence à aplicação.
- `client/tenant_app`: lê `APP_SERVICE_TOKEN` e compara com o header
  recebido; token de outra app não casa.
- Remover o campo global de `shared/core/config.py`, compose, secrets,
  manifests e testes; busca no repo deve retornar zero
  `TENANT_SERVICE_TOKEN`.
- Compatibilidade de rollout: containers antigos precisam ser reprovisionados
  para receber `APP_SERVICE_TOKEN`; a janela de convivência é documentada e
  coberta por healthcheck/rollout.

## 5. Contrato externo Fase 1

Base: `/api/v1/ext/v1`

| Método | Rota | Escopo | Resultado |
|---|---|---|---|
| GET | `/apps/{app_id}` | `apps:read` | `200` app |
| GET | `/apps/{app_id}/devices` | `devices:read` | `200` lista paginada |
| POST | `/apps/{app_id}/devices` | `devices:write` | `201` device |
| DELETE | `/apps/{app_id}/devices/{dev_eui}` | `devices:write` | `204` |
| GET | `/apps/{app_id}/alerts` | `alerts:read` | `200` lista paginada |
| POST | `/apps/{app_id}/devices/{dev_eui}/downlinks` | `downlinks:write` | `202 {"status":"queued"}` |
| GET | `/openapi.json` | pública | spec só externa, rate-limited por IP |

Regras: chave inválida/revogada/expirada → `401`; escopo → `403`; app
divergente → `404`; rate limit → `429`; paginação `limit` ≤ 100.

## 6. Segurança e auditoria

- Pepper/segredos só em env/secret; `repr=False`; nunca no banco/log.
- HMAC e `compare_digest`; nenhuma comparação de string direta.
- `X-Edge-Service-Token` obrigatório nas rotas internas; rotas internas não
  expostas pelo gateway.
- Revalidação integral no control a cada requisição (não confiar no edge).
- Auditoria: `method`, `path` sem query, status, latência, IP, UA truncado,
  request id; nunca Authorization/chave/corpo/headers completos.
- `last_used_at` no máximo 1x/min por chave.
- Revogação/rotação invalida cache; propagação ≤ 30s.

## 7. Testes

- `shared`: geração/prefixo/hash/pepper/escopos/colisão.
- `identity_api`: migration up/down e constraints.
- `control_api`: credenciais (JWT), isolamento de app, escopos, expiração,
  revogação, rotação, auditoria, Redis indisponível, `/internal` auth.
- `integration_edge`: auth, cache, invalidação, rate limit/Retry-After,
  proxy, isolamento A→B (404), auditoria best-effort, openapi só externa.
- Frontend: serviço, card, detalhe, não persistência da chave.
- Infra: compose config, kustomize build/validate, nginx syntax.
- Regressão global: `pytest`, `npm test/lint/build`, `mypy`, linters.

## 8. Fatias de entrega (ordem)

1. **A — shared/DB**: `api_keys.py`, modelos, migration, testes.
2. **B — control_api**: config/segredos, serviço de credenciais, rotas JWT,
   validação interna, rotas externas internas, auditoria, testes.
3. **C — integration-edge**: serviço, auth/cache/rate-limit/proxy/audit,
   OpenAPI, testes.
4. **D — infra/k8s/gateway/CI**: compose, nginx, manifest, kustomize,
   workflows, secrets/env examples.
5. **E — frontend**: cliente e card de integrações, modais, testes.
6. **F — dívida do token**: derivação por app, remoção do global, testes de
   isolamento A/B e busca negativa.

C depende de A+B. D depende de C. E depende de B. F é independente de C/D/E e
pode rodar após B. Cada fatia é um PR com sua issue/follow-up e validação
própria.

## 9. Riscos e mitigação

- **Chave exibida uma única vez**: perda exige rotação; UI avisa.
- **Redis novo no control_api**: indisponibilidade não pode derrubar operações
  JWT; cache/last-used são best-effort. Validação interna sem Redis funciona.
- **Rate limit fail-closed**: default `false` evita bypass; readiness sinaliza.
- **Remoção do token global**: reprovisionamento de containers; documentar
  janela e verificar healthcheck.
- **Alerts sem app_id**: join com Rule; índice para performance.
- **Colisão de prefixo**: regeneração com limite.

## 10. Critérios de aceite

Mapeados 1:1 com a issue #367 (§5), incluindo: chave única exibida uma vez;
sem storage no frontend; revogação ≤ 30s; rotação invalida anterior; isolamento
A→B `404`; escopos `403`; `429` com headers; auditoria sem segredos; OpenAPI só
externa; edge independente; gateway em compose/k8s; `/internal/*` não exposto;
`TENANT_SERVICE_TOKEN` ausente e token de A rejeitado por B; JWT exigido na
gestão; suíte completa verde.

## 11. Decisões deixadas ao construtor

- Nome exato das colunas/índices além dos definidos.
- Estratégia de batching/retry da auditoria (valores iniciais na §4.6).
- Biblioteca de rate limit/Redis (recomendado `redis` + Lua; sem `slowapi` no
  edge).
- Formato interno dos payloads de device/downlink (reusar schemas do
  `control_api` quando possível).
- Detalhes visuais do card/modal, respeitando os estados e a regra de não
  persistência.
