# Camada Multi-Provedor (Southbound) e Ingestão Canônica — Design (issue #376)

> Issue 2 do épico de Hub IoT agnóstico. **Depende da Issue 1 (#375)** — credenciais por aplicação, `auth.py` externo, `DeviceService`/`DownlinkService`. Migrations encadeadas (`<rev1>`..`<rev6>`); **não paralelizar**.

## 1. Intenção e porquê

O domínio de devices/downlinks está acoplado ao ChirpStack: `routes/devices.py`, `routes/downlinks.py` e `routes/external.py` importam `chirpstack_api` diretamente e chamam `ChirpStackClient`. Para virar um hub IoT agnóstico, é preciso uma fronteira `NetworkProviderAdapter` e um caminho único de entrada de uplink que normalize qualquer provedor (ChirpStack interno, TTN, Everynet, ingest genérico) num único **evento canônico** publicado no RabbitMQ em `tenant.{app_id}.canonical`.

## 2. Objetivos / não-objetivos / anti-objetivos

**Objetivos**
- Interface `NetworkProviderAdapter`; roteamento por `provider_type` sem que `DeviceService`/`DownlinkService` conheçam provedor.
- Tabela `network_connections` + vínculo `devices.network_connection_id`/`external_provider_device_id`.
- Ingestão `POST /api/v1/ingest/v1/{provider_type}/{connection_id}` autenticada por token por conexão.
- Evento canônico `CanonicalUplinkEvent` + publicação na routing key `tenant.{app_id}.canonical`.
- Gestão de conexões (JWT) e API externa de conexões (`network:read`/`network:write`).

**Não-objetivos (fica para depois)**
- Histórico TimescaleDB, deduplicação de uplinks, billing por evento.
- Extração do serviço de borda (a fronteira preparada para extração futura).

**Anti-objetivos (falha mesmo se "funcionar")**
- Payload bruto de provedor circulando em fila compartilhada.
- Segredo de provedor em claro em banco/log/cache.
- `dev_eui`/`app_id` de uma aplicação cruzando outra (cross-app).
- `DeviceService` continuar importando `chirpstack_api`.

## 3. Estado atual (reconhecimento, sem presumir)

| Área | Realidade no repo hoje | O que a issue #376 espera |
|---|---|---|
| `shared/security/` | **Não existe.** Hash de chave em `linx_shared/api_keys.py` (`generate_api_key`/`hash_api_key`/`verify_api_key`); token derivado em `app_service_token.py`; `require_secret` em `core/config.py`. | Issue 1 (#375) cria `security/secrets.py` com `generate_api_key`/`parse_api_key_prefix`/`hash_api_key`/`verify_api_key`/`derive_app_service_token`. #376 adiciona `encrypt_secret`/`decrypt_secret` **no mesmo arquivo**. |
| `shared/crypto.py` | Existe: `encrypt_app_key`/`decrypt_app_key` AES-256-GCM, envelope binário `versão + key_id + nonce + ciphertext` (v1/v2), `load_app_key_encryption_key`, `key_id`, `AESGCM`. | #376 cria envelope **texto** distinto `v1\|key_id\|nonce\|ciphertext` para segredos reversíveis, reutilizando `AESGCM`. |
| `shared/models/` | `device.py`, `application.py`, `api_credential.py`, `webhook_endpoint.py`… **sem** `network_connection.py`. | Criar `network_connection.py` + alterar `device.py`. |
| `shared/schemas/` | `device.py`, `application.py`, `device_profile.py`, `tenant.py`, `user.py`. **sem** `canonical_event.py`/`network_connection.py`. | Criar ambos. |
| `shared/messaging/` | `topology.py` (topologia de **jobs**), `ports.py` (`Publisher` Protocol), `pika_adapter.py` (`PikaPublisher` **já com `delivery_mode=2` + publisher confirms**), `pika_compat.py`, `connection_manager.py`, `policy.py`. **sem** `events.py`/`publisher.py`. | `publisher.py` é façade de domínio sobre `PikaPublisher`; `events.py` define o envelope canônico; `topology.py` ganha a topologia canônica. |
| `control_api/services/` | **Não existe.** Lógica de devices/downlinks inline em `routes/devices.py` e `routes/downlinks.py`. | Issue 1 cria `services/device_service.py`/`downlink_service.py` + `actor.py`. #376 os faz rotear pelo adapter factory. |
| `control_api/routes/external/` | **É arquivo** `routes/external.py` (`/internal/v1`, consumido pelo serviço `integration-edge` #367). | Issue 1 **supersede #367**: vira pacote `routes/external/` dentro do `control_api`, sem `integration-edge`. #376 adiciona `routes/external/network_connections.py`. |
| `control_api/auth.py` | `require_service_token`, `require_access_token`, `get_current_principal`, `require_admin`. **sem** `get_ingest_connection`. | Issue 1 cria `get_external_app_credential` + `get_ingest_connection` **stub**. #376 implementa o `get_ingest_connection` real. |
| `control_api/config.py` | `ControleSettings` com `api_key_pepper`, `app_key_encryption_key`, etc. **sem** `LINX_ENCRYPTION_KEY`. | Issue 1 adiciona `REDIS_URL`, `LINX_KEY_PEPPER`, `LINX_ENCRYPTION_KEY`. #376 usa `LINX_ENCRYPTION_KEY`. |
| `api_keys.py` `SCOPE_ALLOWLIST` | 8 escopos (apps/devices/alerts/downlinks/telemetry/webhooks read/write). **sem** `network:*`. | Adicionar `network:read`/`network:write` (onde a allowlist ficar após Issue 1). |
| Migrations `identity_api` | Head atual `c5f70612f359` (add_webhook_tables, #367); `ffd4266acea2` (api_credentials+request_log, #367) descende de `c7e8f9a0b1c2`. | A Issue 1 (#375) **não cria migrations** (reusou as de #367). #376 cria `<rev3>`(network_connections, `down_revision = "c5f70612f359"`) e `<rev4>`(device network_connection). |
| Frontend | `ApplicationDetailPage.tsx` **já tem aba "Integrações"** com `ApiCredentialsCard`+`WebhooksCard` (#367). `services/` **sem** `networkConnection.ts`. | Adicionar `NetworkConnectionsCard` na aba Integrações + `services/networkConnection.ts`. |
| Gateway | `infra/kubernetes/base/api-gateway.yaml` **sem** rota `/api/v1/ingest/`; `linx_core/gateway/nginx.conf` também **sem** (catch-all cai no identity_api). | Issue 1 repassa `/api/v1/ingest/` no api-gateway.yaml. #376 confirma/garante, inclusive o nginx local. |
| Uplink ChirpStack atual | **Não existe** caminho de ingestão de uplink ChirpStack→Linx hoje (telemetria entra via gRPC `AgentBridge.IngestTelemetry` e MQTT por tenant). | A ingestão `…/ingest/…` é **greenfield** para todos os provedores, inclusive o ChirpStack interno (que vira só mais um `provider_type`). |

## 4. Decisões arquiteturais obrigatórias (da issue, mantidas)

- `api_credentials.key_hash` e `network_connections.ingest_token_hash`: **HMAC-SHA256 + pepper** (irreversível, `hmac.compare_digest`).
- `network_connections.config_encrypted`: **AES-256-GCM reversível** para chamar o provedor; segredo em claro só em memória no momento da chamada.
- Helper único `encrypt_secret`/`decrypt_secret` em `linx_shared/security/secrets.py`, formato versionado `v1|key_id|nonce|ciphertext`, reutilizando `AESGCM` de `crypto.py`.
- Topologia RabbitMQ: exchange `linx.events` (topic, durable); routing key `tenant.{app_id}.canonical`; fila por app `linx.telemetry.{app_id}.canonical` com binding `tenant.{app_id}.canonical`; publisher `delivery_mode=2` + confirms (já provido por `PikaPublisher`).
- **Proibido** publicar payload bruto de provedor em qualquer fila; normalizar antes.
- `DeviceService`/`DownlinkService` **não** importam `chirpstack_api`.

## 5. Abordagens consideradas

1. **Adapter + factory + ingest normalizador (escolhida).** Uma interface `NetworkProviderAdapter` por provedor; factory resolve por `provider_type`; ingestão recebe payload bruto, normaliza para `CanonicalUplinkEvent`, publica. É a decisão da issue e a única que atende o critério "trocar `provider_type` não muda `DeviceService`" sem duplicar lógica.
2. **Só a interface, sem adapters reais TTN/Everynet.** Menos código, mas não cumpre a aceitação de "ChirpStack interno e provedores externos geram o mesmo evento" nem o roteamento de provisionamento.
3. **Manter ChirpStack em caminho especial + ingest só para externos.** Rejeitado: reproduz exatamente o acoplamento que o épico quer eliminar e duplica o pipeline de normalização.

## 6. Decisões tomadas por mim (preencher lacunas; não estão na issue)

- **D1 — Formato do envelope de segredo:** `v1|<key_id hex 8 chars>|<nonce b64url>|<ciphertext b64url>`, componentes separados por `|`, key de 32 bytes carregada de `LINX_ENCRYPTION_KEY` (hex 64 ou base64). Reuso do `AESGCM` e do conceito de `key_id` de `crypto.py`, mas envelope **texto** distinto do blob binário do `app_key` (não conflita). Nonce 12 bytes.
- **D2 — Formato do `ingest_token`:** `linx_ingest_` + `base64url(32 bytes, sem padding)` (mesmo padrão de `linx_live_` em `api_keys.py`). Token completo aparece só na criação/rotação.
- **D3 — Pepper do `ingest_token_hash`:** reutilizar o pepper de chave da Issue 1 (`LINX_KEY_PEPPER`), evitando um novo segredo; hash `HMAC-SHA256(pepper, ingest_token)`.
- **D4 — `config` da conexão tipado por provedor:** Pydantic por `provider_type` (TTN: `base_url`+`api_key`+`application_id`; Everynet: análogo; generic: campos livres mínimos), serializado a JSON e criptografado em `config_encrypted`. Validação no create antes de criptografar.
- **D5 — Backfill do ChirpStack default:** dentro da migration `<rev3>` (cria tabela + backfill idempotente de uma conexão `chirpstack` default por app existente) e `<rev4>` (vínculo dos devices existentes à conexão default do app). Evita depender de "primeiro boot".
- **D6 — Escopos externos:** adicionar `network:read`/`network:write` à allowlist que a Issue 1 consolidar (hoje `api_keys.py`).
- **D7 — Gateway local:** além do `api-gateway.yaml` (Issue 1), garantir rota `/api/v1/ingest/` também em `linx_core/gateway/nginx.conf` (senão dev local cai no catch-all identity_api).

## 7. Modelo de dados

### `network_connections` (migration `<rev3>`)
```text
id UUID PK
tenant_id UUID FK tenant.id ON DELETE CASCADE
app_id UUID FK application.id ON DELETE CASCADE
name VARCHAR(100)
provider_type VARCHAR(32) CHECK IN ('chirpstack','ttn','everynet','generic_ingest')
config_encrypted BYTEA            -- JSON criptografado (URL + tokens)
ingest_token_hash BYTEA           -- HMAC-SHA256 + pepper (irreversível)
is_default BOOLEAN DEFAULT false
status VARCHAR(16) DEFAULT 'active'
created_at TIMESTAMPTZ
UNIQUE (app_id, name)
UNIQUE (ingest_token_hash)
```

### `devices` (ALTER, migration `<rev4>`)
```text
network_connection_id UUID NULL FK network_connections.id ON DELETE SET NULL
external_provider_device_id VARCHAR(128) NULL
UNIQUE (network_connection_id, external_provider_device_id)
```
`network_connection_id` nullable para não quebrar leitura antiga; backfill liga devices existentes à conexão `chirpstack` default do app.

## 8. Contratos

- Criar conexão (JWT): `POST /api/v1/tenant/{tenant_id}/applications/{app_id}/network-connections` → `201` com `ingest_token` exibido uma única vez; config mascarada em listagem.
- API externa (escopos `network:read`/`network:write`): `GET/POST/DELETE /api/v1/ext/v1/apps/{app_id}/network-connections[/{connection_id}]` + `POST .../rotate-ingest-token`. (Na arquitetura atual do repo, isso chega ao `control_api` via `routes/external/` após a Issue 1 substituir o `integration-edge`.)
- Ingestão: `POST /api/v1/ingest/v1/{provider_type}/{connection_id}` com `Authorization: Bearer linx_ingest_...` → `202 {"accepted":true,"event_id":"..."}`; token inválido `401`; `connection_id` inexistente `404`; provider divergente `404`.
- Evento canônico `CanonicalUplinkEvent`: `event` enumerado (`uplink`|`join`|`status`), `event_id`, `provider`, `app_id`, `dev_eui`, `timestamp`, `payload_raw`, `decoded`, `radio`, `network_connection_id`.

## 9. Decisões confirmadas pelo humano

1. **Adapters TTN/Everynet — profundidade:** interface completa; `ChirpStackAdapter` real; TTN/Everynet com `validate_connection` real e provision/downlink mínimos (HTTP), sem cobertura de conta real.
2. **Backfill ChirpStack default:** na migration (idempotente) — conforme D5.
3. **Pepper do `ingest_token_hash`:** reutilizar `LINX_KEY_PEPPER` — conforme D3.
4. **`config_encrypted`:** JSON do `config` inteiro num único blob criptografado — conforme D4.

## 10. Riscos e conflitos

- **Dependência crítica (RESOLVIDA):** Issue 1 (#375) foi **mergeada** (`21cd439`). Artefatos que #376 consome (`secrets.py`, `services/*`, `auth.py`, `routes/external/`, `config.py`) já existem no develop.
- **Conflito de migrations (RESOLVIDO):** head real `c5f70612f359` (add_webhook_tables). A Issue 1 (#375) **não** criou migrations, então não há cabeça dupla. #376 encadeia `<rev3>` (`down_revision = "c5f70612f359"`) → `<rev4>`.
- **`integration-edge` (#367) ainda existe** no repo (serviço + `routes/external.py`). A Issue 1 o remove/substitui; o plano de #376 assume a estrutura de pacote `routes/external/` da Issue 1.
- **`PikaPublisher` já faz confirms + `delivery_mode=2`.** Não duplicar; `messaging/publisher.py` é só façade de domínio (exchange/routing key canônicos + declaração da topologia).
