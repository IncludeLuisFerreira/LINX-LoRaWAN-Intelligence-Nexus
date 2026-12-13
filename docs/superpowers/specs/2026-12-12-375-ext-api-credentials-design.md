# Credenciais por Aplicação e API Externa de Gestão (`control_api`) — Design (issue #375)

> Issue 1 do épico de Hub IoT agnóstico (Northbound/Southbound). A #375 **adiciona** a exposição externa `/api/v1/ext/v1/...` em roteadores isolados **dentro do `control_api`**, **coexistindo em paralelo** com o `integration-edge` (que permanece com sua API pública e o contrato `/internal/v1`). **Issue 2 (#376)** depende desta.
>
> **Reconhecimento crítico:** a #367 já está **implementada e mergeada** no repo (tabelas, modelos, helpers de chave, serviço `integration_edge`, rotas `/internal/v1`, frontend Integrações). Esta issue **não recria** nada disso — ela **adiciona, em paralelo**, uma superfície `/api/v1/ext/v1/...` autenticada por `Authorization: Bearer linx_live_...` **diretamente no `control_api`**, sem alterar o edge (`/internal/v1` + `X-Edge-Service-Token` permanecem intactos).

## 1. Intenção e porquê

Expor uma API Northbound estável (`/api/v1/ext/v1/...`) para painéis externos autenticada por **chave de API por aplicação**, sem JWT de usuário e sem token global de serviço. Para isso: (a) consolidar a lógica de chave/token em `linx_shared/security/secrets.py`; (b) extrair a regra de negócio de devices/downlinks/credenciais para serviços puros (`services/`) com um `ActorContext` único (`user` | `api_key`); (c) prover auth, rate limit e auditoria no próprio `control_api` para a nova superfície `/api/v1/ext/v1` — **sem** alterar o `integration-edge` nem seu fluxo `/internal/v1`/`X-Edge-Service-Token`.

## 2. Objetivos / não-objetivos / anti-objetivos

**Objetivos**
- Rotas externas `/api/v1/ext/v1/...` no `control_api`, autenticadas por `Authorization: Bearer linx_live_...` (lookup por prefixo + `hmac.compare_digest`).
- `DeviceService`/`DownlinkService` com `ActorContext`, consumidos tanto pelas rotas JWT quanto pelas externas, sem branches duplicados.
- Token interno derivado por `app_id` via HMAC (já existe — `app_service_token`), consolidado em `security/secrets.py`.
- Rate limit por `credential_id` no Redis (`429` + `Retry-After`), como dependência da rota externa.
- Auditoria `api_request_log` escrita pelo `control_api` (sem body/`Authorization`).
- Gestão de chaves por JWT (criar/listar/rotacionar/revogar) na rota `/api-keys` + aba **Integrações** no frontend.
- Nova superfície `/api/v1/ext/v1` no `control_api`, **coexistindo** com o `integration-edge` (que permanece servindo sua API pública e o contrato `/internal/v1`).

**Não-objetivos (fica para depois)**
- Extração de um novo microsserviço de borda (a fronteira `routes/external/` fica *preparada* para extração futura, mas não é extraída).
- TimescaleDB / histórico de telemetria.
- Adapters multi-provedor (Issue 2, #376).
- Webhooks de saída (Issue 3).

**Anti-objetivos (falha mesmo se "funcionar")**
- Chave de API em claro em banco, log, cache ou listagem (só `key_hash` + `key_prefix`).
- Rotas externas aceitando JWT de usuário ou `X-Service-Token`/`X-Edge-Service-Token`.
- `app_id` do path divergente do `app_id` da chave vazando existência de outra aplicação (sempre `404`).
- Duplicação da regra de devices/downlinks entre rotas JWT e externas.

## 3. Estado atual (reconhecimento, sem presumir)

| Área | Realidade no repo hoje | O que a issue #375 espera |
|---|---|---|
| Tabelas `api_credentials`/`api_request_log` | **Já existem** (migrations `ffd4266acea2` → `c5f70612f359`, #367). Head = `c5f70612f359`. | Issue projeta `<rev1>`/`<rev2>` a partir de `c7e8f9a0b1c2` — **não criar**; **reusar** o que existe (ver §6 D1). |
| Modelos `ApiCredential`/`ApiRequestLog` | **Já existem** em `linx_shared/models/` e exportados em `__init__.py`. | Reusar. |
| Helpers de chave | Em `linx_shared/api_keys.py` (`generate_api_key`, `key_prefix_from_key`, `hash_api_key`, `verify_api_key`, `validate_scopes`, `SCOPE_ALLOWLIST`). | Consolidar em `security/secrets.py`, renomeando `key_prefix_from_key` → `parse_api_key_prefix`. |
| Token derivado | Em `linx_shared/app_service_token.py` (`derive_app_service_token`, `app_service_token_matches`). | Mover para `security/secrets.py`. |
| `shared/security/` | **Não existe.** | Criar `security/__init__.py` + `security/secrets.py`. |
| `shared/schemas/api_credential.py` | **Não existe**; rotas definem pydantic inline. | Criar schema compartilhado. |
| `control_api/services/` | **Não existe.** Lógica inline em `routes/devices.py`/`routes/downlinks.py`; `ApiCredentialService` em `control_api/api_credentials.py` (raiz). | Criar `services/{actor,device_service,downlink_service,api_credential_service}.py`. |
| `control_api/routes/external.py` (arquivo) | É o contrato `/internal/v1` (`X-Edge-Service-Token`) consumido pelo edge. **Mantém-se.** | Renomear para `routes/internal.py` para liberar o nome `routes/external/` ao novo pacote (ver §6 D9). O edge não é afetado (chama por HTTP, não importa o arquivo). |
| `control_api/require_scope.py` | Existe (`require_edge_token` + `get_revalidated_credential` por header), usado pelo edge. **Mantém-se.** | Adicionar `get_external_app_credential` + `require_external_scope` (em `auth.py`) para a nova superfície; **sem** remover `require_scope`. |
| `control_api/rate_limit.py` | **Não existe** no control_api; a lógica está em `integration_edge/rate_limit.py` (janela deslizante Lua). | **Copiar/adaptar** a janela deslizante Lua do edge para `control_api/rate_limit.py`; o edge mantém a sua cópia. |
| `control_api/auth.py` | `require_service_token`, `require_access_token`, `get_current_principal`, `require_admin`. **sem** `get_external_app_credential`/`get_ingest_connection`. | Adicionar `get_external_app_credential` + `get_ingest_connection` (stub). |
| `control_api/config.py` | `api_key_pepper`, `ext_redis_url`, `ext_cache_ttl_seconds`, `ext_api_rate_limit_default`, `ext_rate_limit_fail_open`, `edge_service_token`, `app_service_token_pepper`. **sem** `LINX_KEY_PEPPER`/`LINX_ENCRYPTION_KEY`. | Renomear `api_key_pepper`→`LINX_KEY_PEPPER`; adicionar `LINX_ENCRYPTION_KEY`; **manter** `edge_service_token` (o edge continua usando). |
| `TENANT_SERVICE_TOKEN` | **Já removido** (#367): `app_service_token_pepper` + derivação por app. | Nada a fazer (item da issue já atendido). |
| `redis` no control_api | `redis >=5,<6` **já** em `pyproject.toml`; `redis_client.py` (`get_redis` → `ext_redis_url`). | Reusar. |
| `integration_edge` | **Existe** (serviço FastAPI completo + manifest k8s + compose + CI). | **Manter intacto** (decisão do humano). |
| Frontend | Aba **Integrações** **já existe** (`ApiCredentialsCard` + `WebhooksCard`), `services/apiCredential.ts` usando rota `/credentials`. | Renomear `/credentials` → `/api-keys` (decisão do humano). |
| Gateway | `api-gateway.yaml` roteia `/api/v1/ext/` → `integration-edge`; `nginx.conf` idem; **sem** `/api/v1/ingest/`. | **Manter** `/api/v1/ext/` → edge; **adicionar** `/api/v1/ingest/` → `control-api` (para #376). A nova `/api/v1/ext/v1` do control_api é alcançável direto (serviço/compose), coexistindo. |

## 4. Decisões arquiteturais obrigatórias (da issue, mantidas)

- Rotas externas **não** aceitam JWT de usuário nem `X-Service-Token`/`X-Edge-Service-Token`.
- `app_id` da URL divergente do `app_id` da chave → `404` (não vazar existência de tenants/apps).
- Rate limit por `credential_id` no Redis, aplicado na dependência de autenticação externa, com `429` + `Retry-After`.
- Persistir apenas hash: `key_hash = HMAC-SHA256(chave, LINX_KEY_PEPPER)`. `key_prefix = "linx_live_" + primeiros 8 chars do segredo`.
- Nenhuma abstração nova além de `DeviceService`/`DownlinkService` e do contexto de ator (`ActorContext`).
- Auditoria `api_request_log` sem body e sem header `Authorization`.

## 5. Abordagens consideradas

1. **Coexistência paralela (escolhida pelo humano).** Adicionar `/api/v1/ext/v1` no `control_api` (pacote `routes/external/`, auth por chave + rate limit + auditoria próprios), mantendo o `integration-edge` e seu `/internal/v1` intactos. Atende à issue (exposição em roteadores isolados dentro do `control_api`) sem deletar o edge; troca por **duas superfícies de exposição** coexistindo (ver §10).
2. **Recolapsar (remover o edge).** Eliminaria o edge e deixaria uma única superfície, mas contraria a decisão do humano de mantê-lo e eleva o risco de rollout.
3. **Só mover helpers, sem extrair serviços.** Atenderia o `security/secrets.py`, mas manteria a regra de devices/downlinks duplicada entre `routes/devices.py`, `routes/downlinks.py` e o novo `routes/external/` — exatamente a dívida que a issue quer pagar.

## 6. Decisões tomadas por mim (preencher lacunas; não estão na issue)

- **D1 — Migrations: reuso, sem cabeça dupla.** As tabelas já existem (`ffd4266acea2` api_credentials+request_log; `c5f70612f359` webhook_tables), com `c7e8f9a0b1c2 → ffd4266acea2 → c5f70612f359`. A #375 **não cria** `<rev1>`/`<rev2>`; o head permanece `c5f70612f359`. A #376 encadeia `<rev3>` com `down_revision = "c5f70612f359"` (não `<rev2>`). Não há cabeça dupla porque não há migration concorrente.
- **D2 — `security/secrets.py` com shims de retrocompatibilidade.** Implementações canônicas movidas de `api_keys.py` e `app_service_token.py` para `security/secrets.py`; os dois módulos antigos viram **re-export shims** (`key_prefix_from_key` mantido como alias de `parse_api_key_prefix`). Assim `integration_edge` (que importa `key_prefix_from_key`) e `docker_provisioner`/`grpc_server` (que importam `derive_app_service_token`) **não mudam** — preserva o edge intacto.
- **D3 — `REDIS_URL`:** manter `EXT_REDIS_URL` (DB 2) para o cache/rate-limit externo. `REDIS_URL` já é usado pelo `identity_api` (DB 1) e está no ConfigMap `linx-config` (lido pelo `control_api` via `envFrom`). **Confirmado pelo humano**.
- **D4 — Rate limit:** **copiar/adaptar** o `RateLimiter` de janela deslizante (Lua) do `integration_edge` para `control_api/rate_limit.py` (o edge mantém a sua cópia), com headers `X-RateLimit-*` + `Retry-After`. O formato de chave `rl:ext:{credential_id}:{epoch_minute}` da issue é aproximado; a chave real continua `ext:rl:{credential_id}`. Contrato `429`/`Retry-After` preservado.
- **D5 — `api_credentials` sem coluna `tenant_id`:** o modelo existente referencia apenas `application_id` (tenant derivável via `application.tenant_id`). Não adicionar `tenant_id`; o contrato da issue usa só `app_id` no path. Mantém #367/#376.
- **D6 — `api_request_log.ip`:** a coluna existente é `client_ip` (INET) + `request_id`. Reusar `client_ip`; a issue chama de `ip`.
- **D7 — `get_ingest_connection` stub:** assinatura `get_ingest_connection(connection_id, authorization, db)` que levanta `501 Not Implemented` (com docstring apontando #376). #376 substitui pela implementação real.
- **D8 — OpenAPI externa:** `GET /api/v1/ext/v1/openapi.json` servida pelo próprio pacote `routes/external/` (spec só com as rotas externas), sem as rotas `/internal`.
- **D9 — Colisão de nome `routes/external`:** o arquivo `routes/external.py` (contrato `/internal/v1` do edge) colide com o novo pacote `routes/external/`. Renomear o arquivo para `routes/internal.py` (mesmo conteúdo, só import em `main.py` muda). O edge não é afetado (chama por HTTP, não importa o módulo).

## 7. Modelo de dados (reuso — nenhuma migration nova)

Reusar `api_credentials` e `api_request_log` (modelos + migrations #367). Nenhuma alteração de schema nesta issue.

## 8. Contratos

Formato da chave: `linx_live_<base64url(32 bytes, sem padding)>`. Lookup `key_prefix = "linx_live_" + 8 chars`. `key_hash = HMAC-SHA256(key, LINX_KEY_PEPPER)`.

**Gestão (JWT de usuário)** — rota base `/api/v1/tenant/{tenant_id}/applications/{app_id}/api-keys` (renomeada de `/credentials`; decisão do humano):
- `POST .../api-keys` → `201` (única exibição de `key`).
- `GET .../api-keys` → lista mascarada (`key_prefix`, sem `key`).
- `POST .../api-keys/{key_id}/rotate` → `200` (nova `key`; antiga `revoked_at` imediato).
- `DELETE .../api-keys/{key_id}` → `204`.

**Externa** — base `/api/v1/ext/v1`:
- `GET /apps/{app_id}` (`apps:read`); `GET /apps/{app_id}/devices` (`devices:read`); `POST /apps/{app_id}/devices` (`devices:write`); `DELETE /apps/{app_id}/devices/{dev_eui}` (`devices:write`); `GET /apps/{app_id}/alerts` (`alerts:read`); `POST /apps/{app_id}/devices/{dev_eui}/downlinks` (`downlinks:write`); `GET /openapi.json` (pública).
- Auth: `Authorization: Bearer linx_live_...`; inválida/revogada/expirada → `401`; escopo ausente → `403`; `app_id` divergente → `404`; rate limit → `429` + `Retry-After`.

**Auditoria** `api_request_log`: `credential_id`, `app_id`, `method`, `path` (sem query), `status_code`, `latency_ms`, `client_ip`, `user_agent`, `request_id`, `created_at`. Nunca body/`Authorization`.

## 9. Decisões confirmadas pelo humano

1. **Manter o `integration-edge`.** Não remover serviço, `/internal/v1`, `X-Edge-Service-Token`, `require_scope.py` nem referências de CI (`publish-integration-edge.yml`, `backend-ci.yml`, `k8s-ci.yml`). O edge permanece intacto como `/internal/v1`.
2. **API externa `/api/v1/ext/v1` no `control_api` em paralelo** — coexiste com o edge; não há recolapsagem/supersessão.
3. **Renomear rota de gestão `/credentials` → `/api-keys`** (backend + frontend, incluindo aba Integrações e testes).
4. **Manter `EXT_REDIS_URL`** (sem renomear para `REDIS_URL`).

## 10. Riscos e conflitos

- **#367 já mergeada:** a base da issue (tabelas/helpers/edge) já existe; o delta real é a nova superfície `/api/v1/ext/v1` no control_api + a consolidação de helpers. Não recriar migrations nem helpers — só consolidar (com shims) e adicionar.
- **Duas superfícies de exposição coexistindo:** o edge segue servindo `/api/v1/ext/v1` via gateway, e o `control_api` ganha a própria `/api/v1/ext/v1` (alcançável direto). Auth/rate-limit/auditoria ficam **duplicados** (edge + control_api). Roteamento definitivo do `/api/v1/ext/` no gateway (edge vs control-api) é decisão de rollout fora desta issue.
- **Colisão de nome `routes/external`:** resolver renomeando o arquivo do edge para `routes/internal.py` (D9). Baixo risco, mas mexe em um import de `main.py`.
- **#376 depende da #375:** `secrets.py`, `services/*`, `auth.py`, `routes/external/` (pacote), `config.py` (`LINX_KEY_PEPPER`, `LINX_ENCRYPTION_KEY`) e a decisão de head `c5f70612f359` são pré-requisitos de #376.
- **`docker_provisioner`/`integration_edge` importam helpers movidos:** mitigado pelos shims (D2) — nenhum import nesses serviços muda.
- **Renome `/credentials` → `/api-keys`:** quebra o contrato publicado pela #367; coordenar backend + frontend + testes na mesma fatia. O edge não é afetado (usa `/internal/v1/api-credentials/validate`).
