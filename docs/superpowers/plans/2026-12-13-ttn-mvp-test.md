# TTN MVP — Cadastrar Sensor no LINX e Receber Uplink

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) ou superpowers:executing-plans para implementar task-by-task. Steps usam checkbox (`- [ ]`).

**Goal:** Com uma conexão TTN configurada no LINX, cadastrar um sensor pelo endpoint externo existente e fazer o LINX provisioná-lo na TTN e receber o uplink no evento canônico.

**Architecture:** O `TtnAdapter` passa a criar o device OTAA nos quatro registries da TTN e a registrar o webhook da aplicação TTN apontando para o endpoint de ingestão existente. Nenhum endpoint novo é necessário no MVP: a conexão TTN é marcada como default e o `POST /apps/{app_id}/devices` já usa a conexão default.

**Tech Stack:** Python 3.12, FastAPI, `httpx2`, Pydantic v2, pytest; React/TypeScript para os campos do formulário de conexão; TTN v3 REST API.

**Spec:** `docs/superpowers/specs/2026-12-13-linx-sensor-management-api-design.md` (recorte MVP: provisionamento TTN + webhook; endpoints novos ficam fora).

---

## Escopo do MVP

**Entra:**
- Config TTN com parâmetros LoRaWAN.
- Provisionamento OTAA completo na TTN.
- Remoção completa do device na TTN.
- Webhook TTN automático na criação/rotação da conexão.
- Normalização de `join_accept`.
- Teste manual real na TTN.

**Fica fora:**
- `GET` unitário, `PATCH`, filtros e `network_connection_id` no create.
- Device profile opcional / migração nullable.
- Everynet e `generic_ingest` com provisionamento.
- Frontend novo de gestão de sensores.
- Troca de provedor de sensor existente.

**Pré-requisitos do teste:**
- App já possui ao menos um device profile ChirpStack (seed do fresh install atende).
- Conexão TTN marcada como `is_default=true`.
- `LINX_PUBLIC_BASE_URL` público e acessível pela TTN. Localhost não funciona com TTN Cloud; usar deploy público ou túnel (`cloudflared`, `ngrok`).
- API key TTN com permissão de leitura/escrita de aplicação, devices e webhooks.

## Global Constraints

- TTN v3: `Authorization: Bearer <api_key>`.
- `device_id` = `dev_eui` lowercase.
- Defaults: `frequency_plan_id="AU_915_928_FSB_2"`, `lorawan_version="1.0.3"`, `lorawan_phy_version="1.0.3-a"`.
- Webhook TTN: `base_url = {LINX_PUBLIC_BASE_URL}/api/v1/ingest/v1/ttn`, `uplink_message.path = /{connection_id}`, `join_accept.path = /{connection_id}`, header `Authorization: Bearer {ingest_token}`.
- Nunca persistir `api_key`, `app_key` ou `ingest_token` em texto claro.
- Não alterar o `ChirpStackAdapter`.
- Python: black 79, isort, flake8, mypy.

## Review Focus

- API key TTN sem permissão de webhook: criação da conexão deve falhar com 422, sem persistir conexão quebrada.
- `LINX_PUBLIC_BASE_URL` ausente/inválida: falhar antes de gravar conexão TTN.
- Falha no meio do OTAA: remover registries já criados em ordem reversa.
- Device já existente na TTN: erro claro, sem `502` genérico.
- Token rotacionado: webhook atualizado antes de trocar o hash.
- `join_accept`: evento `join`, não `uplink`.
- Webhook é por aplicação TTN; device removido no LINX passa a ser rejeitado na ingestão.

---

### Task 1: Configuração TTN com parâmetros LoRaWAN

**Files:**
- Modify: `linx_core/shared/src/linx_shared/schemas/network_connection.py`
- Test: `linx_core/shared/tests/test_network_connection_schema.py`
- Modify: `client/frontend/src/pages/applications/NetworkConnectionsCard.tsx`
- Test: `client/frontend/src/pages/applications/NetworkConnectionsCard.test.tsx`

**Interfaces:**
- Consumes: `TtnConnectionConfig` com `base_url`, `api_key`, `application_id`.
- Produces: campos `frequency_plan_id`, `lorawan_version`, `lorawan_phy_version` com defaults.

- [ ] **Step 1: Teste de schema**

```python
def test_ttn_config_fills_lora_defaults():
    config = validate_provider_config(
        "ttn",
        {
            "base_url": "https://eu1.cloud.thethings.network",
            "api_key": "secret",
            "application_id": "app-1",
        },
    )
    assert config["frequency_plan_id"] == "AU_915_928_FSB_2"
    assert config["lorawan_version"] == "1.0.3"
    assert config["lorawan_phy_version"] == "1.0.3-a"
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/shared run pytest tests/test_network_connection_schema.py -v`
Expected: FAIL — campos ausentes.

- [ ] **Step 3: Implementar**

```python
frequency_plan_id: str = Field(default="AU_915_928_FSB_2", min_length=1)
lorawan_version: str = Field(default="1.0.3", min_length=1)
lorawan_phy_version: str = Field(default="1.0.3-a", min_length=1)
```

- [ ] **Step 4: Rodar e ver passar**

Run: `poetry -C linx_core/shared run pytest tests/test_network_connection_schema.py -v`
Expected: PASS.

- [ ] **Step 5: UI opcional, mas recomendada**

No modal TTN, adicionar inputs `Frequency plan`, `LoRaWAN version`, `LoRaWAN PHY version` com os mesmos defaults. Teste do card deve verificar que os valores entram em `config`.

- [ ] **Step 6: Rodar frontend**

Run: `cd client/frontend && npm run test -- --run src/pages/applications/NetworkConnectionsCard.test.tsx`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add linx_core/shared/src/linx_shared/schemas/network_connection.py \
  linx_core/shared/tests/test_network_connection_schema.py \
  client/frontend/src/pages/applications/NetworkConnectionsCard.tsx \
  client/frontend/src/pages/applications/NetworkConnectionsCard.test.tsx
git commit -m "feat(ttn): parâmetros LoRaWAN na conexão (#<issue>)"
```

### Task 2: Provisionamento OTAA completo e remoção

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/providers/ttn_adapter.py`
- Modify: `linx_core/services/control_api/src/control_api/services/device_service.py`
- Test: `linx_core/services/control_api/tests/test_ttn_adapter.py`

**Interfaces:**
- Consumes: `TtnConnectionConfig` da Task 1; `DeviceCreate`.
- Produces: `TtnAdapter.provision_device` com 4 chamadas; `_device_id(dev_eui) -> str`; `deprovision_device` com 4 DELETEs.

- [ ] **Step 1: Testes do adapter**

Adicionar em `test_ttn_adapter.py`:

```python
def test_provision_creates_identity_join_network_application_in_order():
    # handler grava method/url/json
    # assert ordem: POST IS, PUT JS, PUT NS, PUT AS
    # assert IS ids.device_id == DEV_EUI
    # assert JS root_keys.app_key.key == APP_KEY
    # assert NS frequency_plan_id == "AU_915_928_FSB_2"
    # assert NS supports_join is True

def test_provision_rolls_back_on_network_failure():
    # NS 500; assert DELETE AS/NS/JS/IS tentados

def test_deprovision_deletes_as_ns_js_is_in_order():
    # assert 4 DELETEs na ordem AS, NS, JS, IS
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_ttn_adapter.py -v`
Expected: FAIL — provision atual faz só Identity Server.

- [ ] **Step 3: Implementar provisionamento**

Ordem e URLs:

1. `POST {base}/api/v3/applications/{application_id}/devices` — Identity Server.
2. `PUT {base}/api/v3/js/applications/{application_id}/devices/{device_id}` — Join Server.
3. `PUT {base}/api/v3/ns/applications/{application_id}/devices/{device_id}` — Network Server.
4. `PUT {base}/api/v3/as/applications/{application_id}/devices/{device_id}` — Application Server.

Payloads:

- Identity: `end_device.ids` com `device_id`, `dev_eui`, `join_eui`; `field_mask.paths` com `ids.dev_eui`, `ids.join_eui`.
- Join: `end_device.ids` + `root_keys.app_key.key = app_key`; `field_mask.paths` inclui `root_keys.app_key.key`.
- Network: `supports_join=true`, `lorawan_version`, `lorawan_phy_version`, `frequency_plan_id`, `ids`; `field_mask.paths` com esses campos.
- Application: `end_device.ids`; `field_mask.paths` com `ids.device_id`, `ids.dev_eui`, `ids.join_eui`.

Rollback em falha após Identity: DELETE AS, NS, JS, IS, cada um best effort.

- [ ] **Step 4: Implementar remoção**

`deprovision_device` executa DELETE AS → NS → JS → IS. Ignorar 404. `send_downlink` usa `_device_id(dev_eui)` na URL.

- [ ] **Step 5: Ajustar mensagem de erro do serviço**

Em `device_service.py`, trocar mensagens fixas “ChirpStack” por `connection.provider_type`:
`Failed to provision device in {connection.provider_type}: ...`.

- [ ] **Step 6: Rodar e ver passar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_ttn_adapter.py tests/test_device_service.py -v`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add linx_core/services/control_api/src/control_api/providers/ttn_adapter.py \
  linx_core/services/control_api/src/control_api/services/device_service.py \
  linx_core/services/control_api/tests/test_ttn_adapter.py
git commit -m "feat(ttn): provisionamento OTAA e remoção completa (#<issue>)"
```

### Task 3: Webhook TTN automático

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/providers/base.py`
- Modify: `linx_core/services/control_api/src/control_api/providers/ttn_adapter.py`
- Modify: `linx_core/services/control_api/src/control_api/config.py`
- Modify: `linx_core/services/control_api/src/control_api/services/network_connection_service.py`
- Modify: `linx_core/services/control_api/tests/conftest.py`
- Modify: `linx_core/control_api.env.example`
- Modify: `linx_core/docker-compose.yml`
- Modify: `infra/kubernetes/base/linx-config.yaml`
- Test: `linx_core/services/control_api/tests/test_ttn_adapter.py`
- Test: `linx_core/services/control_api/tests/test_network_connections_routes.py`

**Interfaces:**
- Produces:
  - `ControleSettings.linx_public_base_url: str = ""`.
  - `NetworkProviderAdapter.configure_ingest(connection, ingest_token) -> None` default no-op.
  - `NetworkProviderAdapter.deprovision_ingest(connection) -> None` default no-op.
  - `TtnAdapter.configure_ingest` e `deprovision_ingest`.

- [ ] **Step 1: Testes do adapter**

```python
def test_configure_ingest_puts_ttn_webhook(monkeypatch):
    monkeypatch.setattr(settings, "linx_public_base_url", "https://api.linx.test")
    # assert PUT /api/v3/as/webhooks/{app}/linx-{connection.id}
    # assert webhook.base_url == "https://api.linx.test/api/v1/ingest/v1/ttn"
    # assert webhook.headers["Authorization"] == "Bearer linx_ingest_..."
    # assert webhook.uplink_message.path == f"/{connection.id}"
    # assert webhook.join_accept.path == f"/{connection.id}"

def test_configure_ingest_requires_public_base_url(monkeypatch):
    monkeypatch.setattr(settings, "linx_public_base_url", "")
    # ProviderValidationError

def test_deprovision_ingest_ignores_404():
    # DELETE webhook 404; não levanta
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_ttn_adapter.py -v`
Expected: FAIL — métodos inexistentes.

- [ ] **Step 3: Implementar setting e adapter**

`config.py`:

```python
linx_public_base_url: str = ""
```

`base.py`: métodos concretos default no-op.

`TtnAdapter.configure_ingest`:
- exigir `settings.linx_public_base_url` absoluta `http(s)`;
- `webhook_id = f"linx-{connection.id}"`;
- `PUT {base}/api/v3/as/webhooks/{application_id}/{webhook_id}` com:

```json
{
  "webhook": {
    "ids": {
      "application_ids": {"application_id": "<app>"},
      "webhook_id": "linx-<connection_id>"
    },
    "base_url": "<public>/api/v1/ingest/v1/ttn",
    "format": "json",
    "headers": {"Authorization": "Bearer <ingest_token>"},
    "uplink_message": {"path": "/<connection_id>"},
    "join_accept": {"path": "/<connection_id>"}
  },
  "field_mask": {
    "paths": [
      "base_url",
      "format",
      "headers",
      "uplink_message.path",
      "join_accept.path"
    ]
  }
}
```

`TtnAdapter.deprovision_ingest`: DELETE webhook; 404 é sucesso.

- [ ] **Step 4: Testes do serviço**

Em `test_network_connections_routes.py`, alterar `NoopAdapter` para gravar `configure_ingest`/`deprovision_ingest`. Testar:

```python
def test_create_ttn_connection_registers_webhook_before_commit(...):
    # assert configure chamado com (connection.id, token)
    # assert conexão persistida

def test_create_ttn_connection_aborts_when_webhook_fails(...):
    # configure levanta ProviderValidationError
    # assert 422 e nenhuma conexão persistida

def test_rotate_updates_webhook_with_new_token(...):
    # assert configure chamado antes da troca do hash
```

- [ ] **Step 5: Implementar no serviço**

`NetworkConnectionService.create`:
- criar `NetworkConnection(id=uuid.uuid4(), ...)`;
- após `validate_connection`, chamar `configure_ingest(connection, token)`;
- `ProviderError` → `InvalidProviderConfigError` (422);
- só então `db.add`/`commit`.

`rotate_ingest_token`:
- gerar token;
- chamar `configure_ingest(connection, token)`;
- se falhar, não alterar `ingest_token_hash`.

`delete`:
- chamar `deprovision_ingest(connection)` best effort antes de deletar.

- [ ] **Step 6: Rodar e ver passar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_network_connections_routes.py tests/test_ttn_adapter.py -v`
Expected: PASS.

- [ ] **Step 7: Configurar ambiente**

Adicionar:
- `linx_core/control_api.env.example`: `LINX_PUBLIC_BASE_URL=https://api.seudominio.com`
- `linx_core/docker-compose.yml` (`control_api`): `- LINX_PUBLIC_BASE_URL=${LINX_PUBLIC_BASE_URL:-}`
- `infra/kubernetes/base/linx-config.yaml`: `LINX_PUBLIC_BASE_URL: "https://api.seudominio.com"`
- `tests/conftest.py`: `os.environ.setdefault("LINX_PUBLIC_BASE_URL", "https://linx.example.test")`

- [ ] **Step 8: Commit**

```bash
git add linx_core/services/control_api/src/control_api/providers/base.py \
  linx_core/services/control_api/src/control_api/providers/ttn_adapter.py \
  linx_core/services/control_api/src/control_api/config.py \
  linx_core/services/control_api/src/control_api/services/network_connection_service.py \
  linx_core/services/control_api/tests/conftest.py \
  linx_core/services/control_api/tests/test_ttn_adapter.py \
  linx_core/services/control_api/tests/test_network_connections_routes.py \
  linx_core/control_api.env.example \
  linx_core/docker-compose.yml \
  infra/kubernetes/base/linx-config.yaml
git commit -m "feat(ttn): webhook automático de uplink na conexão (#<issue>)"
```

### Task 4: Normalizar `join_accept` e documentar teste real

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/ingest/providers/ttn.py`
- Test: `linx_core/services/control_api/tests/test_normalizer.py`
- Create: `docs/integracoes/ttn.md`

**Interfaces:**
- Consumes: payload de webhook TTN.
- Produces: `event="join"` quando `join_accept` existir.

- [ ] **Step 1: Teste do normalizador**

```python
def test_normalize_ttn_join_accept():
    event = normalize(
        "ttn",
        {
            "end_device_ids": {"dev_eui": "0102030405060708"},
            "join_accept": {"session_key_id": "..."},
            "received_at": "2026-12-11T12:34:56.789Z",
        },
        APP_ID,
        CONNECTION_ID,
    )
    assert event.event == "join"
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_normalizer.py -v`
Expected: FAIL — vira `uplink`.

- [ ] **Step 3: Implementar**

```python
event = (
    "join"
    if raw.get("event") == "join" or "join_accept" in raw
    else "uplink"
)
```

- [ ] **Step 4: Rodar e ver passar**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_normalizer.py -v`
Expected: PASS.

- [ ] **Step 5: Escrever runbook**

`docs/integracoes/ttn.md`:
- criar app TTN + API key;
- configurar `LINX_PUBLIC_BASE_URL` público;
- criar conexão TTN no LINX com `base_url`, `api_key`, `application_id`, parâmetros LoRaWAN;
- marcar conexão como default;
- cadastrar sensor via `POST /api/v1/ext/v1/apps/{app_id}/devices` ou UI;
- conferir device nos quatro registries e webhook `linx-<connection_id>`;
- simular/enviar uplink;
- conferir telemetria no LINX;
- troubleshooting 401/404/422/502.

- [ ] **Step 6: Checklist manual na TTN**

- [ ] `LINX_PUBLIC_BASE_URL` acessível pela internet.
- [ ] Conexão TTN default criada; webhook aparece na TTN.
- [ ] Sensor criado no LINX; device aparece na TTN.
- [ ] Join OTAA do sensor aceito pela TTN.
- [ ] Uplink chega em `POST /api/v1/ingest/v1/ttn/{connection_id}`.
- [ ] Telemetria aparece no LINX.
- [ ] Rotacionar token; webhook atualizado; uplink continua.

- [ ] **Step 7: Rodar validações**

```bash
poetry -C linx_core/shared run pytest
poetry -C linx_core/services/control_api run pytest
cd client/frontend && npm run test -- --run && npm run lint
```

- [ ] **Step 8: Commit**

```bash
git add linx_core/services/control_api/src/control_api/ingest/providers/ttn.py \
  linx_core/services/control_api/tests/test_normalizer.py \
  docs/integracoes/ttn.md
git commit -m "fix(ttn): join_accept e runbook de teste (#<issue>)"
```

---

## Self-Review

- Cobertura MVP: config, provisionamento, remoção, webhook, normalização e teste manual.
- O endpoint externo existente já cria o sensor; basta a conexão TTN ser default.
- Não há endpoint novo, migração ou mudança de frontend obrigatória.
- Risco residual: commit local falhar depois do webhook TTN; reexecutar rotação. Webhook exige URL pública.
