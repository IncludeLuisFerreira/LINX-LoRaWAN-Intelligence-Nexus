# Credenciais por Aplicação e API Externa de Gestão — Plano (issue #375)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Adicionar a superfície `/api/v1/ext/v1/...` autenticada por `Authorization: Bearer linx_live_...` **diretamente no `control_api`**, consolidar helpers de chave em `linx_shared/security/secrets.py` e extrair `DeviceService`/`DownlinkService`/`ActorContext` — **mantendo o `integration-edge` intacto** (coexistência paralela).

**Architecture:** `routes/external/` (pacote novo) com auth direta por chave via `get_external_app_credential` + rate limit por `credential_id` + auditoria `api_request_log`; rotas JWT e externas consomem os mesmos `DeviceService`/`DownlinkService`. O edge permanece com `/internal/v1` + `X-Edge-Service-Token` + `require_scope.py` + `edge_service_token`. Renomeia o arquivo `routes/external.py` → `routes/internal.py` (libera o nome do pacote) e renomeia a rota de gestão `/credentials` → `/api-keys`.

**Tech Stack:** Python 3.14 / FastAPI / SQLAlchemy+Alembic / pydantic v2 / `cryptography` / `redis` (Lua); React 19 + TS; Kubernetes (kustomize) + nginx + docker-compose.

**Spec:** `docs/superpowers/specs/2026-12-12-375-ext-api-credentials-design.md`

## Global Constraints

- **Reuso, não recriação:** tabelas `api_credentials`/`api_request_log` e migrations `ffd4266acea2`/`c5f70612f359` já existem (#367); **nenhuma migration nova** nesta issue. Head real = `c5f70612f359`; #376 encadeia `<rev3>` a partir dela.
- Consolidação por **move + shims**: implementações canônicas em `security/secrets.py`; `api_keys.py`/`app_service_token.py` viram re-export shims (`key_prefix_from_key` = alias de `parse_api_key_prefix`) para não tocar `integration_edge`/`docker_provisioner`.
- Chave: `linx_live_<base64url(32 bytes, sem padding)>`; `key_prefix = "linx_live_" + 8 chars`; `key_hash = HMAC-SHA256(key, LINX_KEY_PEPPER)`; comparação `hmac.compare_digest`.
- Rotas externas **nunca** aceitam JWT de usuário nem `X-Service-Token`/`X-Edge-Service-Token`; `app_id` divergente → `404`.
- Rate limit por `credential_id` (janela deslizante Lua copiada do edge; o edge mantém a sua); `429` + `Retry-After` + `X-RateLimit-*`.
- `api_request_log`: nunca gravar body nem header `Authorization`; `path` sem query.
- Config: `api_key_pepper` → `linx_key_pepper` (env `LINX_KEY_PEPPER`); adicionar `linx_encryption_key` (env `LINX_ENCRYPTION_KEY`); **manter** `edge_service_token`; **manter** `EXT_REDIS_URL` (DB 2).
- **Manter o edge:** não remover serviço, `/internal/v1`, `X-Edge-Service-Token`, `require_scope.py`, `internal_credentials.py` nem CI (`publish-integration-edge.yml`, `backend-ci.yml`, `k8s-ci.yml`).
- Colisão de nome: renomear `routes/external.py` → `routes/internal.py` antes de criar o pacote `routes/external/`.
- Rota de gestão renomeada `/credentials` → `/api-keys` (backend + frontend + testes).
- Commits em português, Conventional Commits, referenciando `(#375)`.

## Review Focus

1. **Cross-app (`app_id` divergente)** — chave de um app não lê outro: `404` (não `401`/`403`). Teste em D1 (`test_external_routes.py`).
2. **Vazamento de chave** — `key_hash`/`key` nunca em listagem, log ou auditoria; listagem só `key_prefix`. Teste em A1/D1 (`test_secrets.py`, `test_external_routes.py`).
3. **Auth externa não aceita JWT/token de serviço** — `Authorization: Bearer <jwt>` ou `X-Service-Token` em `/ext` → `401`. Teste em C3 (`test_external_auth.py`).
4. **Rate limit fail-closed** — Redis indisponível → `503` (não libera tráfego). Teste em C2 (`test_rate_limit.py`).
5. **Regressão JWT inalterada** — rotas `/api/v1/devices` e `/api/v1/downlinks` mantêm contratos após a extração de serviços. Teste em D2 (`test_devices.py`/`test_downlinks.py`).

---

## Slice A — shared (fundação)

### Task A1: `security/secrets.py` (consolidar com shims)

**Files:**
- Create: `linx_core/shared/src/linx_shared/security/__init__.py`
- Create: `linx_core/shared/src/linx_shared/security/secrets.py`
- Modify: `linx_core/shared/src/linx_shared/api_keys.py` (virar re-export shim)
- Modify: `linx_core/shared/src/linx_shared/app_service_token.py` (virar re-export shim)
- Test: `linx_core/shared/tests/test_secrets.py` (novo); `test_api_keys.py` + `test_app_service_token.py` permanecem verdes via shims

**Interfaces:**
- Produces (em `secrets.py`): constantes `KEY_PREFIX`, `RANDOM_BYTES`, `PREFIX_RANDOM_LENGTH`, `HASH_VERSION`, `SCOPE_ALLOWLIST`, `APP_SERVICE_TOKEN_PEPPER_ENV`; funções `generate_api_key() -> str`, `parse_api_key_prefix(key: str) -> str`, `hash_api_key(key: str, pepper: str, version: int = HASH_VERSION) -> bytes`, `verify_api_key(key, key_hash, pepper, version) -> bool`, `validate_scopes(scopes: list[str]) -> None`, `derive_app_service_token(app_id: str, pepper: str) -> str`, `app_service_token_matches(provided_token: str, app_id: str, pepper: str) -> bool`.
- Consumes: `hmac`/`hashlib`/`secrets`/`base64`.
- Shims: `api_keys.py` re-exporta tudo de `secrets` e define `key_prefix_from_key = parse_api_key_prefix` (alias); `app_service_token.py` re-exporta `derive_app_service_token`/`app_service_token_matches`. Nenhum importador externo (`integration_edge/auth.py`, `docker_provisioner/docker_service.py`, `control_api/grpc_server.py`) muda.

- [ ] **Step 1:** Escrever `test_secrets.py` apontando para `linx_shared.security.secrets`: `test_generate_api_key_format`, `test_parse_api_key_prefix`, `test_hash_and_verify_roundtrip`, `test_verify_rejects_wrong_key`, `test_validate_scopes_rejects_unknown`, `test_derive_app_service_token_deterministic`, `test_app_service_token_matches`.

- [ ] **Step 2:** `poetry run pytest linx_core/shared/tests/test_secrets.py -v` — FAIL (módulo não existe).

- [ ] **Step 3:** Criar `security/secrets.py` (implementações canônicas, com `parse_api_key_prefix`) + `security/__init__.py` exportando as públicas. Converter `api_keys.py`/`app_service_token.py` em shims (mantendo `key_prefix_from_key` como alias). Não apagar os módulos antigos.

- [ ] **Step 4:** Rodar `cd linx_core/shared && poetry run pytest -q`; `cd linx_core/services/control_api && poetry run pytest -q`; `cd linx_core/services/docker_provisioner && poetry run pytest -q`; `cd linx_core/services/integration_edge && poetry run pytest -q` — PASS (shims preservam os importadores).

- [ ] **Step 5:** Commit `refactor(shared): consolida helpers de chave/token em security/secrets.py (#375)`.

### Task A2: schema compartilhado `schemas/api_credential.py`

**Files:**
- Create: `linx_core/shared/src/linx_shared/schemas/api_credential.py`
- Test: `linx_core/shared/tests/test_api_credential_schema.py`

**Interfaces:**
- Produces: `ApiCredentialCreate` (`name: str`, `scopes: list[str]`, `expires_at: datetime | None`), `ApiCredentialResponse` (`id`, `name`, `key_prefix`, `scopes`, `expires_at`, `revoked_at`, `last_used_at`, `created_at`; `from_attributes=True`), `ApiCredentialWithKeyResponse(ApiCredentialResponse)` com `key: str`.

- [ ] **Step 1:** `test_api_credential_schema.py`: `test_create_validates`, `test_response_from_attributes`, `test_with_key_includes_key`.

- [ ] **Step 2:** `poetry run pytest linx_core/shared/tests/test_api_credential_schema.py -v` — FAIL.

- [ ] **Step 3:** Implementar os schemas (pydantic v2; `UUID4` de `core.uuid4` para os campos UUID).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(shared): schema de credencial de API externa (#375)`.

---

## Slice B — control_api: serviços puros

### Task B1: `services/actor.py`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/services/__init__.py`
- Create: `linx_core/services/control_api/src/control_api/services/actor.py`
- Test: `linx_core/services/control_api/tests/test_actor.py`

**Interfaces:**
- Produces: `ActorContext` (dataclass/pydantic) com `actor_type: Literal["user", "api_key"]`, `actor_id: UUID`, `tenant_id: UUID`, `scopes: frozenset[str]`.

- [ ] **Step 1:** `test_actor.py`: `test_actor_user`, `test_actor_api_key`, `test_scopes_frozen`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar `ActorContext`.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): ActorContext (#375)`.

### Task B2: `services/device_service.py`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/services/device_service.py`
- Test: `linx_core/services/control_api/tests/test_device_service.py`

**Interfaces:**
- Consumes: `ChirpStackClient` (de `control_api.chirpstack`), `encrypt_app_key`, `Device`, `DeviceCreate`, `ExternalServiceError`.
- Produces: `class DeviceService` com `list_for_app(db, app_id, skip, limit) -> list[Device]`, `provision(db, chirpstack, payload: DeviceCreate) -> Device` (valida profile, unicidade, encrypt, `create_device`+`create_device_keys`, rollback best-effort, persist + `409`/`502`), `remove_by_dev_eui(db, chirpstack, app_id, dev_eui) -> None`, `update_nickname(db, device_id, nickname) -> Device`.

- [ ] **Step 1:** `test_device_service.py` (fake `ChirpStackClient`): `test_provision_calls_chirpstack_and_persists`, `test_provision_duplicate_409`, `test_provision_chirpstack_failure_rolls_back`, `test_remove_deletes_chirpstack_then_db`, `test_list_filters_by_app`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Extrair a lógica de `routes/devices.py` para `DeviceService` (sem `import chirpstack_api` no serviço — usar só `ChirpStackClient`; a criação do objeto `api.Device` continua dentro do `ChirpStackClient` ou é movida para lá).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): DeviceService extraído das rotas (#375)`.

### Task B3: `services/downlink_service.py`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/services/downlink_service.py`
- Test: `linx_core/services/control_api/tests/test_downlink_service.py`

**Interfaces:**
- Produces: `class DownlinkService` com `enqueue(db, chirpstack, app_id, dev_eui, data: bytes, f_port: int, confirmed: bool) -> DownlinkResponse` (valida device pertence ao app → `404`; chama `chirpstack.enqueue`; `502` em `ExternalServiceError`).

- [ ] **Step 1:** `test_downlink_service.py` (fake): `test_enqueue_calls_chirpstack`, `test_device_not_found_404`, `test_device_wrong_app_404`, `test_chirpstack_failure_502`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Extrair de `routes/downlinks.py` e do downlink de `routes/external.py`.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): DownlinkService extraído das rotas (#375)`.

### Task B4: `services/api_credential_service.py` (mover)

**Files:**
- Create: `linx_core/services/control_api/src/control_api/services/api_credential_service.py`
- Delete: `linx_core/services/control_api/src/control_api/api_credentials.py`
- Modify: `linx_core/services/control_api/src/control_api/routes/api_credentials.py` (import)
- Test: manter `tests/test_api_credentials.py` (ajustar imports se necessário)

**Interfaces:**
- Produces: `ApiCredentialService` + `ApiCredentialError`/`InvalidScopeError`/`ExpirationInPastError`/`CredentialNotFoundError`/`InvalidApiKeyError` (mover sem mudança de comportamento). Import interno passa a usar `linx_shared.security.secrets` (A1) e `settings.linx_key_pepper` (C1 — manter compatível: usar `getattr(settings, "linx_key_pepper")` só após C1; ver nota de ordem).

- [ ] **Step 1:** Confirmar `tests/test_api_credentials.py` verde antes do move.

- [ ] **Step 2:** Mover o módulo para `services/api_credential_service.py`, ajustar imports, apagar o antigo.

- [ ] **Step 3:** Rodar `pytest tests/test_api_credentials.py -v` — PASS.

- [ ] **Step 4:** Commit `refactor(control_api): move ApiCredentialService para services/ (#375)`.

> **Nota de ordem:** B4 e C1 (rename `api_key_pepper`→`linx_key_pepper`) se tocam. Executar C1 **antes** de B4, ou em B4 continuar referenciando `settings.api_key_pepper` e ajustar em C1. Ordem recomendada: **C1 → B4**.

---

## Slice C — control_api: config, auth e rate limit

### Task C1: config — `linx_key_pepper`, `linx_encryption_key` (mantém `edge_service_token`)

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/config.py`
- Modify: `linx_core/services/control_api/src/control_api/api_credentials.py` (referências `api_key_pepper` → `linx_key_pepper`)
- Modify: `linx_core/services/control_api/tests/test_auth.py` (validações de pepper)
- Test: `linx_core/services/control_api/tests/test_auth.py`

**Interfaces:**
- Produces: campo `linx_key_pepper` (env `LINX_KEY_PEPPER`) com `field_validator` `require_secret("LINX_KEY_PEPPER", ...)`; campo `linx_encryption_key: str = Field(repr=False)` com `field_validator` `require_secret("LINX_ENCRYPTION_KEY", ..., min_length=32)`. **Mantém** `edge_service_token` + `_validate_edge_service_token` (o edge continua usando).

- [ ] **Step 1:** `test_auth.py`: `test_linx_key_pepper_required`, `test_linx_encryption_key_required`, `test_edge_service_token_retained` (assert `edge_service_token` presente em `ControleSettings`).

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Renomear campo + validador; adicionar `linx_encryption_key`; **manter** `edge_service_token` e seu model_validator intactos.

- [ ] **Step 4:** Rodar — PASS (atualizar `test_auth.py` existente que citava `api_key_pepper`).

- [ ] **Step 5:** Commit `refactor(control_api): LINX_KEY_PEPPER/LINX_ENCRYPTION_KEY mantendo edge_service_token (#375)`.

### Task C2: `rate_limit.py` (copiar/adaptar do edge)

**Files:**
- Create: `linx_core/services/control_api/src/control_api/rate_limit.py`
- Test: `linx_core/services/control_api/tests/test_rate_limit.py` (portado de `integration_edge/tests/test_rate_limit.py`)

**Interfaces:**
- Consumes: `get_redis` (`control_api.redis_client`), `settings.ext_api_rate_limit_default`/`ext_rate_limit_fail_open`.
- Produces: `parse_quota(quota: str) -> tuple[int, int]`, `RateLimitResult` (com `.headers()`), `class RateLimiter` (`check(credential_id: str) -> RateLimitResult`), `rate_limit(credential_id: str) -> RateLimitResult` (levanta `429` quando excedido, `503` fail-closed).

- [ ] **Step 1:** Portar `test_rate_limit.py` (mesmos casos, imports para `control_api.rate_limit`): `test_parse_quota`, `test_under_limit`, `test_over_limit_raises_429`, `test_redis_down_fail_closed_503`, `test_fail_open_allows`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Copiar/adaptar a implementação (Lua de janela deslizante) de `integration_edge/rate_limit.py` para `control_api/rate_limit.py` (o edge mantém a sua cópia intacta).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): rate limit por credencial (#375)`.

### Task C3: `auth.py` — `get_external_app_credential`, `require_external_scope`, `get_ingest_connection` stub

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/auth.py`
- Test: `linx_core/services/control_api/tests/test_external_auth.py`

**Interfaces:**
- Consumes: `parse_api_key_prefix`/`verify_api_key` (A1), `settings.linx_key_pepper` (C1), `ApiCredential`, `rate_limit` (C2).
- Produces:
  - `get_external_app_credential(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> ApiCredential` — extrai `Bearer linx_live_...`, lookup por prefixo, `verify_api_key` + revoked/expired → `401`; aplica `rate_limit(str(credential.id))`; retorna credencial.
  - `require_external_scope(scope: str) -> ApiCredential` — depende de `get_external_app_credential`; escopo ausente → `403`.
  - `get_ingest_connection(connection_id, authorization, db)` — **stub** levantando `HTTPException(501, "not implemented (issue #376)")`.

- [ ] **Step 1:** `test_external_auth.py`: `test_valid_key_returns_credential`, `test_invalid_key_401`, `test_revoked_401`, `test_expired_401`, `test_jwt_not_accepted_401`, `test_x_service_token_not_accepted_401`, `test_missing_scope_403`, `test_ingest_stub_501`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar as 3 funções (lookup direto; `last_used_at` via `ApiCredentialService.touch_last_used` best-effort).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): auth externa por chave + stub de ingestão (#375)`.

---

## Slice D — control_api: rotas externas e refactor das rotas JWT

### Task D0: renomear `routes/external.py` → `routes/internal.py`

**Files:**
- Rename: `linx_core/services/control_api/src/control_api/routes/external.py` → `routes/internal.py` (mesmo conteúdo; ajustar docstring)
- Modify: `linx_core/services/control_api/src/control_api/main.py` (import passa a `routes.internal`)
- Test: `test_main.py` + testes externos do edge (baseline)

**Interfaces:**
- Produces: libera o nome `routes/external/` para o novo pacote; o contrato `/internal/v1` + `X-Edge-Service-Token` permanece idêntico (o edge chama por HTTP, não importa o módulo).

- [ ] **Step 1:** Renomear o arquivo e ajustar o import em `main.py` (`from control_api.routes.internal import router as internal_router`).

- [ ] **Step 2:** Rodar `pytest tests/test_main.py tests/test_external_apps.py tests/test_external_devices.py tests/test_external_alerts.py tests/test_external_downlinks.py tests/test_external_scopes.py` — PASS (contrato `/internal/v1` inalterado).

- [ ] **Step 3:** Commit `refactor(control_api): renomeia routes/external.py para routes/internal.py (#375)`.

### Task D1: pacote `routes/external/`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/routes/external/__init__.py` (exporta `router`)
- Create: `linx_core/services/control_api/src/control_api/routes/external/router.py` (APIRouter prefix `/api/v1/ext/v1`)
- Create: `linx_core/services/control_api/src/control_api/routes/external/apps.py`
- Create: `linx_core/services/control_api/src/control_api/routes/external/devices.py`
- Create: `linx_core/services/control_api/src/control_api/routes/external/alerts.py`
- Create: `linx_core/services/control_api/src/control_api/routes/external/downlinks.py`
- Create: `linx_core/services/control_api/src/control_api/routes/external/openapi.py`
- Modify: `linx_core/services/control_api/src/control_api/main.py` (registrar o router do pacote; **manter** `internal_credentials_router` e o router interno `routes/internal.py`)
- Test: `linx_core/services/control_api/tests/test_external_routes.py`

**Interfaces:**
- Consumes: `require_external_scope` (C3), `DeviceService` (B2), `DownlinkService` (B3), `ApiRequestLog`.
- Produces: rotas `/api/v1/ext/v1/apps/{app_id}` (`apps:read`), `.../devices` GET/POST (`devices:read`/`devices:write`), `.../devices/{dev_eui}` DELETE (`devices:write`), `.../alerts` (`alerts:read`), `.../devices/{dev_eui}/downlinks` (`downlinks:write`), `.../openapi.json`. `_ensure_app(credential, app_id)` → `404` quando divergente. Auditoria `api_request_log` escrita via dependência/middleware no escopo externo (sem body/`Authorization`).

- [ ] **Step 1:** `test_external_routes.py`: `test_app_divergent_404`, `test_list_devices_requires_devices_read`, `test_create_device_requires_devices_write`, `test_downlink_requires_downlinks_write`, `test_request_logged_without_authorization_header`, `test_openapi_only_external_routes`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar o pacote (rotas finas → serviços) + registro em `main.py`.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): rotas externas /api/v1/ext/v1 autenticadas por chave (#375)`.

### Task D2: refactor `routes/devices.py`/`routes/downlinks.py` para serviços

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/routes/devices.py`
- Modify: `linx_core/services/control_api/src/control_api/routes/downlinks.py`
- Test: `test_devices.py`, `test_downlinks.py` (mantidos verdes)

**Interfaces:**
- Consumes: `DeviceService` (B2), `DownlinkService` (B3). As rotas passam a apenas validar HTTP + montar `ActorContext` (tenant via `Application.tenant_id`) e delegar ao serviço.

- [ ] **Step 1:** Rodar `test_devices.py`/`test_downlinks.py` antes — verdes (baseline).

- [ ] **Step 2:** Refatorar as rotas para chamar os serviços; remover lógica inline (provisionamento/enqueue/delete).

- [ ] **Step 3:** Rodar de novo — PASS (mesmos contratos).

- [ ] **Step 4:** Commit `refactor(control_api): rotas JWT usam DeviceService/DownlinkService (#375)`.

### Task D3: `main.py` wiring final

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/main.py`
- Test: `test_main.py`

**Interfaces:**
- Mantém includes: `routes.internal` (renomeado, D0) e `routes.internal_credentials` (edge). Adiciona include do pacote `routes/external` (`/api/v1/ext/v1`). Mantém `api_credentials_router` (gestão JWT).

- [ ] **Step 1:** `test_main.py` cobre rotas registradas: externas (`/api/v1/ext/v1`) presentes **e** `/internal/v1` ainda presente (edge).

- [ ] **Step 2:** Rodar — FAIL (pacote externo ainda não registrado).

- [ ] **Step 3:** Ajustar `main.py` (adicionar o router do pacote; preservar os internos).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): wiring das rotas externas no main (#375)`.

---

## Slice F — frontend (renomear rota de gestão `/api-keys`)

### Task F1: rota de gestão `/credentials` → `/api-keys`

**Files:**
- Modify: `client/frontend/src/services/apiCredential.ts` (path `/credentials` → `/api-keys`)
- Modify: `linx_core/services/control_api/src/control_api/routes/api_credentials.py` (caminhos das 4 rotas)
- Test: `apiCredential.test.ts`, `ApplicationDetailPage.test.tsx`, `test_api_credentials.py`

**Interfaces:**
- Produces: rota de gestão `/api/v1/tenant/{tenant_id}/applications/{app_id}/api-keys` (criar/listar/rotacionar/revogar). O edge não é afetado (usa `/internal/v1/api-credentials/validate`).

- [ ] **Step 1:** Atualizar backend (prefixos das rotas) + frontend (`credentialsPath`) + testes juntos.

- [ ] **Step 2:** `npm run test -- apiCredential ApplicationDetailPage` + `pytest tests/test_api_credentials.py` — PASS.

- [ ] **Step 3:** Commit `refactor(frontend): rota de gestão /api-keys (#375)`.

---

## Slice G — infra (gateway + env)

### Task G1: gateway — manter `/api/v1/ext/` no edge; adicionar `/api/v1/ingest/` no control-api

**Files:**
- Modify: `infra/kubernetes/base/api-gateway.yaml` (novo `^~ /api/v1/ingest/` → `control-api.linx.svc.cluster.local:8000`; **manter** `^~ /api/v1/ext/` → `integration-edge`)
- Modify: `linx_core/gateway/nginx.conf` (idem, para dev local)

**Interfaces:**
- Produces: `/api/v1/ingest/` roteado ao `control-api` antes do catch-all do identity_api; `/api/v1/ext/` **continua** no edge (coexistência). A nova `/api/v1/ext/v1` do control_api é alcançável direto (serviço/compose).

- [ ] **Step 1:** Confirmar que `/api/v1/ext/` continua apontando para o edge e que `/api/v1/ingest/` passa a existir (grep nos dois arquivos).

- [ ] **Step 2:** Aplicar as mudanças (só `/api/v1/ingest/`).

- [ ] **Step 3:** `kustomize build infra/kubernetes/base` e `nginx -t` (container) — PASS.

- [ ] **Step 4:** Commit `feat(infra): gateway roteia /ingest ao control-api mantendo /ext no edge (#375)`.

### Task G2: env/secrets — `LINX_KEY_PEPPER`, `LINX_ENCRYPTION_KEY`

**Files:**
- Modify: `infra/kubernetes/base/control-api.yaml` (env `LINX_KEY_PEPPER`/`LINX_ENCRYPTION_KEY` via secrets; manter `EXT_REDIS_URL` e `EDGE_SERVICE_TOKEN`)
- Modify: `linx_core/docker-compose.yml` (env do control_api: `LINX_KEY_PEPPER`, `LINX_ENCRYPTION_KEY`, `EXT_REDIS_URL`)
- Modify: `linx_core/.env.example` e `infra/kubernetes/linx-secrets.example.env` (adicionar `LINX_KEY_PEPPER`, `LINX_ENCRYPTION_KEY`; remover `API_KEY_PEPPER`; **manter** `EDGE_SERVICE_TOKEN`)

**Interfaces:**
- Produces: control_api recebe `LINX_KEY_PEPPER`/`LINX_ENCRYPTION_KEY`/`EXT_REDIS_URL`; `API_KEY_PEPPER` removido dos exemplos (renomeado); `EDGE_SERVICE_TOKEN` **mantido** (o edge continua usando).

- [ ] **Step 1:** `docker compose config` — válido e sem `API_KEY_PEPPER`, com `EDGE_SERVICE_TOKEN` presente.

- [ ] **Step 2:** Aplicar as mudanças.

- [ ] **Step 3:** `docker compose config` + `kustomize build` — PASS.

- [ ] **Step 4:** Commit `feat(infra): segredos LINX_KEY_PEPPER/LINX_ENCRYPTION_KEY (#375)`.

---

## Sequência e dependências

**Pré-requisito:** nenhuma issue bloqueante (a #367 já está mergeada; a base já existe). Ordem: **A1 → A2 → C1 → B1 → B2 → B3 → B4 → C2 → C3 → D0 → D1 → D2 → D3 → F1 → G1 → G2**.

- A é independente; B2/B3/B4 dependem de A1; B4 depende de C1 (rename do pepper).
- C2/C3 dependem de A1 + C1.
- D depende de B2/B3/B4 + C2/C3; D0 (rename) precede D1 (pacote) para evitar colisão de nome.
- F (rename `/api-keys`) é independente de D, mas coordena com a rota de gestão (routes/api_credentials.py).
- G é independente de B/C/D/F (só infra).

Cada slice é um PR; cada task termina com teste passando e commit `(#375)`.

## Validação global (antes de cada PR)

- `cd linx_core/shared && poetry run pytest -q`; `cd linx_core/services/control_api && poetry run pytest -q`; `cd linx_core/services/docker_provisioner && poetry run pytest -q`; `cd linx_core/services/integration_edge && poetry run pytest -q`.
- `cd client/frontend && npm run test && npm run lint`.
- `docker compose config` e `kustomize build infra/kubernetes/base`.
- `grep -rn "api_key_pepper" linx_core/services/control_api/src linx_core/.env.example infra/kubernetes 2>/dev/null` — vazio após C1/G2 (renomeado para `linx_key_pepper`).
