# Camada Multi-Provedor (Southbound) e Ingestão Canônica — Plano (issue #376)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Desacoplar o domínio do ChirpStack via `NetworkProviderAdapter` + `factory` por `provider_type`, e normalizar todo uplink (inclusive ChirpStack interno) em um único `CanonicalUplinkEvent` publicado em `tenant.{app_id}.canonical`.
s
**Architecture:** Interface `NetworkProviderAdapter` (`provision_device`/`deprovision_device`/`send_downlink`/`validate_connection`) com `ChirpStackAdapter` (reusa `ChirpStackClient`), `TtnAdapter`/`EverynetAdapter`/`GenericIngestAdapter` e `factory.get_adapter(connection)`. `DeviceService`/`DownlinkService` (criados pela Issue 1) passam a rotear pelo factory. Ingestão `POST /api/v1/ingest/v1/{provider_type}/{connection_id}` autenticada por `get_ingest_connection` (token por conexão), normalizada por `ingest/normalizer.py` e publicada por `messaging/publisher.py` (façade sobre `PikaPublisher`, já com confirms + `delivery_mode=2`).

**Tech Stack:** Python 3.14 / FastAPI / SQLAlchemy+Alembic / pydantic v2 / `cryptography` (`AESGCM`) / `pika` (via `PikaPublisher`) / `httpx`; React 19 + TS + Tailwind; Kubernetes (kustomize).

**Spec:** `docs/superpowers/specs/2026-12-12-376-southbound-adapters-design.md`

## Global Constraints

- **Bloqueio:** Issue 1 (#375) precisa estar mergeada antes (JÁ FOI — merge `21cd439`). Artefatos que dependem dela: `linx_shared/security/secrets.py`, `control_api/services/{device_service,downlink_service,actor}.py`, `control_api/auth.py` (`get_external_app_credential` + `get_ingest_connection` stub), `control_api/routes/external/` (pacote), `control_api/config.py` (`LINX_KEY_PEPPER`, `LINX_ENCRYPTION_KEY`), allowlist de escopos. **A #375 NÃO criou migrations** — head de migrations real é `c5f70612f359` (`add_webhook_tables`).
- Envelope de segredo reversível: `v1|<key_id hex 8>|<nonce b64url>|<ciphertext b64url>`; chave de `LINX_ENCRYPTION_KEY` (32 bytes, hex 64 ou base64); nonce 12 bytes; `AESGCM`.
- `ingest_token` = `linx_ingest_` + `base64url(32 bytes, sem padding)`; `ingest_token_hash` = `HMAC-SHA256(pepper, ingest_token)` com pepper `LINX_KEY_PEPPER`.
- Topologia canônica: exchange `linx.events` (topic, durable); routing key `tenant.{app_id}.canonical`; fila `linx.telemetry.{app_id}.canonical` com binding `tenant.{app_id}.canonical`. **Nunca** publicar payload bruto de provedor.
- `provider_type` ∈ `chirpstack` | `ttn` | `everynet` | `generic_ingest` (CHECK no banco).
- `dev_eui`/`app_id` do payload validados contra o vínculo da conexão (rejeitar cross-app).
- Escopos externos novos: `network:read`, `network:write` na allowlist.
- Commits em português, Conventional Commits, referenciando `(#376)`.

## Review Focus

1. **Cross-app na ingestão** — payload de `dev_eui`/`app_id` que não pertence à conexão é rejeitado (`404`/`422`), nunca publica. Teste em D2/D3 (`test_ingest_routes.py`).
2. **Vazamento de segredo** — `config_encrypted` nunca contém token em claro; decrypt errado falha com erro claro. Teste em A1 (`test_secrets_encryption.py`).
3. **Payload bruto em fila** — só o `CanonicalUplinkEvent` é serializado/publicado. Teste em D3 (`test_ingest_routes.py` verifica corpo publicado).
4. **Roteamento por `provider_type`** — trocar a conexão default não exige mudar `DeviceService`; tipo desconhecido levanta erro claro. Teste em C4 (`test_providers_factory.py`) e F.
5. **Token de ingestão** — `compare_digest` (sem JWT/`X-Service-Token`); token inválido `401`. Teste em D2 (`test_ingest_routes.py`).

---

## Slice A — shared (fundação)

### Task A1: `encrypt_secret`/`decrypt_secret` em `security/secrets.py`

**Files:**
- Modify: `linx_core/shared/src/linx_shared/security/secrets.py` (criado pela Issue 1)
- Modify: `linx_core/shared/src/linx_shared/security/__init__.py` (exportar)
- Test: `linx_core/shared/tests/test_secrets_encryption.py`

**Interfaces:**
- Consumes: `AESGCM` e `key_id`/`load_*` de `linx_shared/crypto.py`; padrão de `require_secret` de `core/config.py`.
- Produces:
  - `load_secret_encryption_key(raw: str) -> bytes` — decodifica `LINX_ENCRYPTION_KEY` (hex 64 ou base64 32 bytes); erro claro se ausente/inválido.
  - `encrypt_secret(plaintext: str, key: bytes) -> str` — retorna `"v1|<key_id.hex()>|<b64url(nonce)>|<b64url(ciphertext)>"`.
  - `decrypt_secret(blob: str, key: bytes) -> str` — aceita só `v1`; key_id divergente → erro claro; `InvalidTag` → erro claro.

- [ ] **Step 1:** Escrever `test_secrets_encryption.py`:
  - `test_roundtrip_recovers_plaintext`
  - `test_ciphertext_never_contains_plaintext` (assert plaintext não está na string de saída)
  - `test_envelope_format_v1` (prefixo `v1|`, 4 campos separados por `|`)
  - `test_wrong_key_raises` (key diferente → exceção com mensagem clara)
  - `test_unsupported_version_raises`
  - `test_load_key_rejects_empty_and_short`

- [ ] **Step 2:** Rodar `pytest linx_core/shared/tests/test_secrets_encryption.py -v` — FAIL.

- [ ] **Step 3:** Implementar as 3 funções em `secrets.py` (reuso `AESGCM(key)`, `secrets.token_bytes(12)` para nonce, `hashlib.sha256(key).digest()[:4]` para key_id, `base64.urlsafe_b64encode(...).rstrip(b"=")`).

- [ ] **Step 4:** Rodar de novo — PASS.

- [ ] **Step 5:** Commit `feat(shared): criptografia reversível de segredos AES-256-GCM (#376)`.

### Task A2: modelo `NetworkConnection` + colunas em `Device`

**Files:**
- Create: `linx_core/shared/src/linx_shared/models/network_connection.py`
- Modify: `linx_core/shared/src/linx_shared/models/device.py`
- Modify: `linx_core/shared/src/linx_shared/models/__init__.py`
- Test: `linx_core/shared/tests/test_network_connection_model.py`

**Interfaces:**
- Consumes: `Base` de `linx_shared.db.base_class` (padrão de `application.py`).
- Produces: `NetworkConnection` (tabela `network_connections`, colunas da spec §7 com `CheckConstraint` de `provider_type`); `Device.network_connection_id` (UUID NULL, FK `network_connections.id ON DELETE SET NULL`) e `Device.external_provider_device_id` (String(128) NULL).

- [ ] **Step 1:** `test_network_connection_model.py`:
  - `test_network_connection_columns` (id, tenant_id, app_id, name, provider_type, config_encrypted, ingest_token_hash, is_default, status, created_at)
  - `test_provider_type_check` (CheckConstraint presente com os 4 valores)
  - `test_device_new_columns` (`network_connection_id`, `external_provider_device_id` presentes e nullable)

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar `network_connection.py` e adicionar as duas colunas em `device.py`; exportar `NetworkConnection` em `models/__init__.py`.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(shared): modelo network_connection e vínculo em device (#376)`.

### Task A3: schemas `canonical_event` e `network_connection`

**Files:**
- Create: `linx_core/shared/src/linx_shared/schemas/canonical_event.py`
- Create: `linx_core/shared/src/linx_shared/schemas/network_connection.py`
- Test: `linx_core/shared/tests/test_canonical_event_schema.py`

**Interfaces:**
- Produces:
  - `CanonicalUplinkEvent(BaseModel)` com `event: Literal["uplink","join","status"]`, `event_id: UUID4`, `provider: str`, `app_id: UUID4`, `dev_eui: str`, `timestamp: datetime`, `payload_raw: str`, `decoded: dict | None`, `radio: RadioInfo | None`, `network_connection_id: UUID4`.
  - `RadioInfo(BaseModel)` (`rssi: int | None`, `snr: float | None`, `gateway_id: str | None`).
  - `NetworkConnectionCreate/Response` (response com `ingest_token` opcional, config mascarada).

- [ ] **Step 1:** `test_canonical_event_schema.py`:
  - `test_event_valid_full` (payload da spec §8 é aceito)
  - `test_event_rejects_unknown_event` (valor de `event` fora do enum → erro)
  - `test_network_connection_response_masks_config`

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar os schemas (Pydantic v2; `Literal` para `event`).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(shared): schemas do evento canônico e de conexão (#376)`.

### Task A4: `messaging/events.py`, `messaging/publisher.py` e topologia canônica

**Files:**
- Create: `linx_core/shared/src/linx_shared/messaging/events.py`
- Create: `linx_core/shared/src/linx_shared/messaging/publisher.py`
- Modify: `linx_core/shared/src/linx_shared/messaging/topology.py`
- Test: `linx_core/shared/tests/test_canonical_publisher.py`

**Interfaces:**
- Consumes: `PikaPublisher` (`publish`, `close`) de `pika_adapter.py`; `CanonicalUplinkEvent` (A3).
- Produces:
  - `CANONICAL_EXCHANGE = "linx.events"`; `canonical_routing_key(app_id: str) -> str` → `f"tenant.{app_id}.canonical"`; `canonical_queue(app_id: str) -> str` → `f"linx.telemetry.{app_id}.canonical"` (em `events.py`).
  - `class CanonicalEventPublisher` com `publish(event: CanonicalUplinkEvent) -> None` (serializa `event.model_dump_json()`, publica em `CANONICAL_EXCHANGE` com routing key canônica) e `close()`.
  - `CanonicalTopology`/constantes em `topology.py` (exchange + formato de fila/binding), sem importar Pika.

- [ ] **Step 1:** `test_canonical_publisher.py` (com `PikaPublisher` fake):
  - `test_routing_key_derivation` (`canonical_routing_key("3a4b...") == "tenant.3a4b....canonical"`)
  - `test_publish_uses_canonical_exchange_and_key` (exchange `linx.events`, routing key correta, body é JSON do evento)
  - `test_publish_body_is_canonical_only` (não contém campos brutos de provedor)

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar `events.py` (constantes/derivações), `publisher.py` (façade), e as constantes de topologia em `topology.py`.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(shared): publisher e topologia do evento canônico (#376)`.

---

## Slice B — migrations (identity_api)

### Task B1: migration `<rev3>_add_network_connections`

**Files:**
- Create: `linx_core/services/identity_api/migrations/versions/<rev3>_add_network_connections.py` (`down_revision = "c5f70612f359"`)
- Test: `linx_core/services/identity_api/tests/test_migration_network_connections.py`

**Interfaces:**
- Consumes: padrão de migration do identity_api (hash+slug, `op.create_table`); head real `c5f70612f359`.
- Produces: tabela `network_connections` (colunas + `UNIQUE(app_id,name)`, `UNIQUE(ingest_token_hash)`, `CHECK provider_type`); **backfill idempotente** de uma conexão `chirpstack` default por app existente.

- [ ] **Step 1:** `test_migration_network_connections.py`: `test_upgrade_creates_table`, `test_downgrade_drops_table`, `test_provider_type_check`, `test_unique_constraints`, `test_backfill_creates_default_connection_per_app`.

- [ ] **Step 2:** Rodar `pytest linx_core/services/identity_api/tests/test_migration_network_connections.py -v` — FAIL.

- [ ] **Step 3:** Escrever a migration (upgrade/downgrade + data migration de backfill idempotente).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(identity_api): migration network_connections com backfill (#376)`.

### Task B2: migration `<rev4>_add_device_network_connection`

**Files:**
- Create: `linx_core/services/identity_api/migrations/versions/<rev4>_add_device_network_connection.py` (`down_revision = "<rev3>"`)
- Test: estender `test_migration_network_connections.py`

**Interfaces:**
- Produces: colunas `devices.network_connection_id` (FK SET NULL) e `devices.external_provider_device_id`; `UNIQUE(network_connection_id, external_provider_device_id)`; backfill liga devices existentes à conexão default do app.

- [ ] **Step 1:** testes: `test_upgrade_adds_device_columns`, `test_downgrade_removes_device_columns`, `test_backfill_links_devices_to_default_connection`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Escrever a migration (ALTER + backfill).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(identity_api): migration vínculo device→network_connection (#376)`.

---

## Slice C — control_api: providers (adapters + factory)

### Task C1: `providers/base.py` + `providers/__init__.py`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/providers/__init__.py`
- Create: `linx_core/services/control_api/src/control_api/providers/base.py`
- Test: `linx_core/services/control_api/tests/test_providers_factory.py` (esqueleto de interface)

**Interfaces:**
- Produces: `class NetworkProviderAdapter(ABC)` com métodos abstratos `provision_device(device, app_key, connection)`, `deprovision_device(dev_eui, connection)`, `send_downlink(dev_eui, data, f_port, confirmed, connection)`, `validate_connection(connection) -> None`. `connection` é `NetworkConnection` (A2) com `config` descriptografado disponível via helper.

- [ ] **Step 1:** teste de contrato: `test_adapter_is_abstract` (não instancia sem os 4 métodos).

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar a ABC.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): interface NetworkProviderAdapter (#376)`.

### Task C2: `ChirpStackAdapter`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/providers/chirpstack_adapter.py`
- Test: `linx_core/services/control_api/tests/test_chirpstack_adapter.py`

**Interfaces:**
- Consumes: `ChirpStackClient` existente (`control_api/chirpstack.py`).
- Produces: `class ChirpStackAdapter(NetworkProviderAdapter)` que traduz `provision_device`→`create_device`+`create_device_keys`, `deprovision_device`→`delete_device`, `send_downlink`→`enqueue`, `validate_connection`→list device profiles (erro claro se falhar). **Sem regressão** ao cliente.

- [ ] **Step 1:** `test_chirpstack_adapter.py` (fake `ChirpStackClient`): `test_provision_calls_create_and_keys`, `test_deprovision_calls_delete`, `test_send_downlink_calls_enqueue`, `test_validate_connection_lists_profiles`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar o adapter reusando `ChirpStackClient`.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): ChirpStackAdapter sem regressão (#376)`.

### Task C3: `TtnAdapter`, `EverynetAdapter`, `GenericIngestAdapter`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/providers/ttn_adapter.py`
- Create: `linx_core/services/control_api/src/control_api/providers/everynet_adapter.py`
- Create: `linx_core/services/control_api/src/control_api/providers/generic_ingest_adapter.py`
- Test: `test_ttn_adapter.py`, `test_everynet_adapter.py`

**Interfaces:**
- Consumes: `httpx` (padrão do `notifications_client.py`); `decrypt_secret`/config tipado (D4 da spec).
- Produces: adapters HTTP por provedor. `validate_connection` faz chamada real à API do provedor; `provision_device`/`send_downlink` mínimos (conforme resposta da pergunta #1 ao humano). `GenericIngestAdapter` só `validate_connection` (aceita config mínima) e rejeita provision/downlink com erro "não suportado".

- [ ] **Step 1:** `test_ttn_adapter.py` (`test_validate_connection_uses_base_url_and_key`), `test_everynet_adapter.py` (análogo). Usar httpx mock.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar os três adapters.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): adapters TTN, Everynet e generic ingest (#376)`.

### Task C4: `providers/factory.py`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/providers/factory.py`
- Test: `linx_core/services/control_api/tests/test_providers_factory.py`

**Interfaces:**
- Produces: `get_adapter(connection: NetworkConnection) -> NetworkProviderAdapter` — mapeia `provider_type` → adapter; tipo desconhecido levanta `ValueError` com mensagem clara (config erro).

- [ ] **Step 1:** `test_providers_factory.py`: `test_get_adapter_chirpstack`, `test_get_adapter_ttn`, `test_get_adapter_everynet`, `test_get_adapter_generic`, `test_unknown_provider_raises`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar o factory (dict `provider_type → classe`).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): factory de adapters por provider_type (#376)`.

---

## Slice D — control_api: ingestão

### Task D1: `ingest/normalizer.py` + normalizadores por provedor

**Files:**
- Create: `linx_core/services/control_api/src/control_api/ingest/__init__.py`
- Create: `linx_core/services/control_api/src/control_api/ingest/normalizer.py`
- Create: `linx_core/services/control_api/src/control_api/ingest/providers/chirpstack.py`
- Create: `linx_core/services/control_api/src/control_api/ingest/providers/ttn.py`
- Create: `linx_core/services/control_api/src/control_api/ingest/providers/everynet.py`
- Create: `linx_core/services/control_api/src/control_api/ingest/providers/generic.py`
- Test: `linx_core/services/control_api/tests/test_normalizer.py`

**Interfaces:**
- Consumes: `CanonicalUplinkEvent` (A3).
- Produces: `normalize(provider_type: str, raw: dict, app_id, network_connection_id) -> CanonicalUplinkEvent`; dispatcher por `provider_type`; cada normalizador extrai `dev_eui`, `timestamp`, `payload_raw`, `decoded`, `radio`. Rejeita payload sem `dev_eui` (erro claro).

- [ ] **Step 1:** `test_normalizer.py` com fixtures reais (ChirpStack `rx`/`join`, TTN `uplink_message`, Everynet, generic):
  - `test_normalize_chirpstack`, `test_normalize_ttn`, `test_normalize_everynet`, `test_normalize_generic`
  - `test_missing_dev_eui_rejected` (cada provedor)
  - `test_unknown_provider_rejected`

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar normalizadores e o dispatcher.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): normalizador canônico por provedor (#376)`.

### Task D2: `get_ingest_connection` real em `auth.py`

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/auth.py` (substituir stub da Issue 1)
- Test: `linx_core/services/control_api/tests/test_ingest_routes.py` (parte de auth)

**Interfaces:**
- Consumes: `NetworkConnection`, `verify_*` (hash do token), `hmac.compare_digest`.
- Produces: `get_ingest_connection(connection_id: UUID, authorization: str | None, db) -> NetworkConnection` — valida token `linx_ingest_...` contra `ingest_token_hash`; inválido → `401`; conexão inexistente → `404`; **nunca** aceita JWT/`X-Service-Token`.

- [ ] **Step 1:** testes: `test_valid_token_returns_connection`, `test_invalid_token_401`, `test_missing_connection_404`, `test_jwt_not_accepted`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar `get_ingest_connection` (lookup por `connection_id`, `compare_digest` do hash).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): autenticação de ingestão por conexão (#376)`.

### Task D3: `routes/ingest/router.py`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/routes/ingest/__init__.py`
- Create: `linx_core/services/control_api/src/control_api/routes/ingest/router.py`
- Modify: `linx_core/services/control_api/src/control_api/main.py` (registrar router)
- Test: `linx_core/services/control_api/tests/test_ingest_routes.py`

**Interfaces:**
- Consumes: `get_ingest_connection` (D2), `normalize` (D1), `CanonicalEventPublisher` (A4), `get_adapter` (C4).
- Produces: `POST /api/v1/ingest/v1/{provider_type}/{connection_id}` → `202 {"accepted":true,"event_id":"..."}`; valida provider do path vs `connection.provider_type` (`404` se divergente); valida `dev_eui`/`app_id` contra o vínculo; publica só o evento canônico.

- [ ] **Step 1:** `test_ingest_routes.py`:
  - `test_valid_ingest_publishes_one_event` (fake publisher; verifica corpo = evento canônico, não bruto)
  - `test_invalid_token_401`, `test_missing_connection_404`, `test_provider_mismatch_404`
  - `test_cross_app_rejected` (dev_eui/app_id de outra app → não publica)
  - `test_invalid_payload_not_published`

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar a rota + registro em `main.py`.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): rota de ingestão canônica (#376)`.

---

## Slice E — control_api: gestão de conexões

### Task E1: rotas JWT `routes/network_connections.py`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/routes/network_connections.py`
- Modify: `linx_core/services/control_api/src/control_api/main.py`
- Test: `linx_core/services/control_api/tests/test_network_connections_routes.py`

**Interfaces:**
- Consumes: `NetworkConnection` (A2), `encrypt_secret` (A1), `get_adapter` (C4, para `validate_connection` no create), `ensure_tenant_access`.
- Produces: `POST/GET /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections` + `DELETE`/`POST rotate-ingest-token`. `ingest_token` exibido uma vez; config mascarada em listagem; `is_default` tratado (um único default por app).

- [ ] **Step 1:** `test_network_connections_routes.py`: `test_create_returns_ingest_token_once`, `test_list_masks_config`, `test_create_invalid_provider_422`, `test_delete`, `test_rotate_returns_new_token`, `test_default_unique_per_app`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar rotas + serviço interno de conexão (validação de config por provider via Pydantic).

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): rotas JWT de network connections (#376)`.

### Task E2: rotas externas `routes/external/network_connections.py`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/routes/external/network_connections.py`
- Modify: `linx_core/services/control_api/src/control_api/main.py` (ou router da Issue 1)
- Modify: allowlist de escopos (adicionar `network:read`, `network:write`)
- Test: `linx_core/services/control_api/tests/test_external_network_connections.py`

**Interfaces:**
- Consumes: `require_scope`/`get_external_app_credential` (Issue 1), `NetworkConnection`.
- Produces: `GET/POST/DELETE /api/v1/ext/v1/apps/{app_id}/network-connections[/{connection_id}]` + `POST .../rotate-ingest-token` com escopos `network:read`/`network:write`; `app_id` sempre da credencial (cross-app → `404`).

- [ ] **Step 1:** `test_external_network_connections.py`: `test_list_requires_network_read`, `test_create_requires_network_write`, `test_app_divergent_404`, `test_config_masked`.

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar rotas externas (mesma lógica do E1, escopos externos) e adicionar escopos à allowlist.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `feat(control_api): rotas externas de network connections (#376)`.

---

## Slice F — refatorar `DeviceService`/`DownlinkService` para usar factory

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/services/device_service.py` (criado pela Issue 1)
- Modify: `linx_core/services/control_api/src/control_api/services/downlink_service.py` (criado pela Issue 1)
- Test: `test_device_service.py`, `test_downlink_service.py` (estender os da Issue 1)

**Interfaces:**
- Consumes: `get_adapter` (C4), `NetworkConnection` default do app.
- Produces: serviços chamam `adapter.provision_device/deprovision_device/send_downlink` em vez de `chirpstack_api`; resolvem a conexão default do app (`is_default=true`) ou a conexão vinculada ao device. **Remover** `import chirpstack_api` dos serviços.

- [ ] **Step 1:** testes: `test_provision_routes_through_adapter` (fake adapter), `test_downlink_uses_default_adapter`, `test_no_chirpstack_api_import` (grep/assert de import ausente).

- [ ] **Step 2:** Rodar — FAIL.

- [ ] **Step 3:** Implementar roteamento via factory nos serviços.

- [ ] **Step 4:** Rodar — PASS.

- [ ] **Step 5:** Commit `refactor(control_api): DeviceService/DownlinkService roteiam por adapter (#376)`.

---

## Slice G — frontend

### Task G1: `services/networkConnection.ts`

**Files:**
- Create: `client/frontend/src/services/networkConnection.ts`
- Test: `client/frontend/src/services/networkConnection.test.ts`

**Interfaces:**
- Produces: `networkConnectionService.list/create/remove/rotateIngestToken(tenantId, appId, ...)`.

- [ ] **Step 1:** testes de list/create/remove/rotate (mock do `api`).

- [ ] **Step 2:** `npm run test -- networkConnection` — FAIL.

- [ ] **Step 3:** Implementar.

- [ ] **Step 4:** — PASS.

- [ ] **Step 5:** Commit `feat(frontend): serviço de network connections (#376)`.

### Task G2: card `NetworkConnectionsCard` na aba Integrações

**Files:**
- Create: `client/frontend/src/pages/applications/NetworkConnectionsCard.tsx`
- Modify: `client/frontend/src/pages/applications/ApplicationDetailPage.tsx` (adicionar card na aba "Integrações")
- Test: `client/frontend/src/pages/applications/NetworkConnectionsCard.test.tsx`, `ApplicationDetailPage.test.tsx`

**Interfaces:**
- Consumes: `networkConnectionService` (G1).
- Produces: card com listagem mascarada, criar conexão (provider_type + config), mostrar `ingest_token` uma vez, rotacionar; **nunca** persistir token em storage.

- [ ] **Step 1:** testes: `test_list_masked`, `test_token_shown_once_not_persisted`, `test_create_flow`.

- [ ] **Step 2:** — FAIL.

- [ ] **Step 3:** Implementar card e integrar na aba existente.

- [ ] **Step 4:** — PASS.

- [ ] **Step 5:** Commit `feat(frontend): card de conexões na aba Integrações (#376)`.

---

## Slice H — infra (gateway)

### Task H1: rota `/api/v1/ingest/` no gateway

**Files:**
- Modify: `infra/kubernetes/base/api-gateway.yaml` (confirmar/garantir `^~ /api/v1/ingest/` → control-api)
- Modify: `linx_core/gateway/nginx.conf` (idem, para dev local — D7 da spec)
- Modify: `linx_core/.env.example` e `infra/kubernetes/linx-secrets.example.env` (`LINX_ENCRYPTION_KEY`)

**Interfaces:**
- Produces: rota de gateway para `control_api:8000` antes do catch-all do identity_api.

- [ ] **Step 1:** `kustomize build infra/kubernetes/base` (ou `kubectl kustomize`) e `docker compose config` — válidos.

- [ ] **Step 2:** Confirmar que `/api/v1/ingest/` não cai no catch-all (grep dos dois arquivos).

- [ ] **Step 3:** Adicionar a rota nos dois gateways + secrets example.

- [ ] **Step 4:** `kustomize build` + `nginx -t` (via container) — PASS.

- [ ] **Step 5:** Commit `feat(infra): rota de ingestão no gateway (#376)`.

---

## Sequência e dependências

**Pré-requisito:** Issue 1 (#375) mergeada. Depois: A (A1→A4) → B (B1→B2) → C (C1→C4) → D (D1→D3) → E (E1→E2) → F → G → H. D depende de C (factory) e A (publisher/event); E depende de A (encrypt/decrypt) e C (validate_connection); F depende de C e da Issue 1 (serviços). G/H independentes de D/E/F. Cada slice é um PR; cada task termina com teste passando e commit `(#376)`.

## Validação global (antes de cada PR)

- `cd linx_core/shared && poetry run pytest -q`; `cd linx_core/services/control_api && poetry run pytest -q`; `cd linx_core/services/identity_api && poetry run pytest -q`.
- `cd client/frontend && npm run test && npm run lint`.
- `docker compose config` e `kustomize build infra/kubernetes/base`.
- `grep -rn "chirpstack_api" linx_core/services/control_api/src/control_api/services/` — vazio após Slice F.
