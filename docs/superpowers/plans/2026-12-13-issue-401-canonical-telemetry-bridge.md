# Bridge de eventos canônicos para o telemetry-edge — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** fazer o `telemetry_edge` consumir `CanonicalUplinkEvent` de `linx.events` (`tenant.{app_id}.canonical`), gravando no store central, SSE e webhooks como os envelopes legados.

**Architecture:** Estender config, topologia e decode do consumidor existente. Sem serviço novo, sem alterar o publisher canônico. Dedup continua no índice único do store.

**Tech Stack:** Python 3.12+, pydantic-settings, pika-compat, pytest, asyncpg.

**Spec:** `docs/superpowers/specs/2026-12-13-401-canonical-telemetry-bridge-design.md`

## Global Constraints

- Routing key canônica: `tenant.{app_id}.canonical`; exchange `linx.events`.
- Binding do exchange canônico: `tenant.*.canonical` (não `#`).
- Mensagem inválida: `ValueError` → log + `ack` (sem requeue).
- Mapping exato da tabela da spec; campos de proveniência sobrescrevem `decoded`.
- Nenhuma mudança no formato de `linx.events` ou no fluxo `linx.telemetry.{app}`.
- `black`/`isort` line-length 79; `flake8`/`mypy` limpos.

## Review Focus

- Payload canônico sem `decoded`: `payload` contém só `payload_raw`/`provider`/`network_connection_id`.
- `app_id` do corpo divergente da routing key: mensagem descartada, nunca grava em outro tenant.
- `radio` ausente ou com `rssi`/`snr` nulos: item aceito com `None`.
- Evento duplicado nos dois caminhos: store não duplica (índice único + `ON CONFLICT`), sem segundo fan-out.
- Mensagem em `linx.events` fora de `tenant.*.canonical`: não chega à fila (binding restrito).

---

### Task 1: Binding e decode canônicos

**Files:**
- Modify: `linx_core/services/telemetry_edge/src/telemetry_edge/config.py`
- Modify: `linx_core/services/telemetry_edge/src/telemetry_edge/consumer.py`
- Test: `linx_core/services/telemetry_edge/tests/test_consumer.py`

**Interfaces:**
- Produces: `Settings.canonical_exchange: str`, `Settings.canonical_binding_key: str`; `parse_canonical_routing_key(routing_key: str) -> tuple[str, str]` (retorna `(app_id, "canonical")`? — não: retorna `(app_id, event_type)` onde `event_type` vem do corpo) — **assinatura final:** `parse_canonical_routing_key(routing_key: str) -> str` devolve `app_id`.
- `decode_envelope(routing_key: str, body: bytes | str | dict) -> tuple[str, TelemetryItem]` mantém assinatura e passa a aceitar o formato canônico.

- [ ] **Step 1: escrever testes falhando**

Adicionar em `tests/test_consumer.py`:

```python
CANONICAL_APP_ID = "0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b"

CANONICAL_BODY = {
    "event": "uplink",
    "event_id": "8f14e45f-ceea-467a-9575-4b0c2a8d1f11",
    "provider": "ttn",
    "app_id": "0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b",
    "dev_eui": "aabbcc",
    "timestamp": "2026-12-12T10:00:00Z",
    "payload_raw": "AQID",
    "decoded": {"temperature": 21.5},
    "radio": {"rssi": -42, "snr": 9.5},
    "network_connection_id": "0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b",
}


def test_decodes_canonical_envelope():
    body = json.dumps(CANONICAL_BODY).encode()
    app_id, item = consumer.decode_envelope(
        f"tenant.{CANONICAL_APP_ID}.canonical", body
    )
    assert app_id == CANONICAL_APP_ID
    assert item.dev_eui == "aabbcc"
    assert item.event_type == "up"
    assert item.payload == {
        "temperature": 21.5,
        "payload_raw": "AQID",
        "provider": "ttn",
        "network_connection_id": "0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b",
    }
    assert item.rssi == -42
    assert item.snr == 9.5
    assert item.envelope_id == "8f14e45f-ceea-467a-9575-4b0c2a8d1f11"


def test_canonical_without_decoded_and_radio():
    body = dict(CANONICAL_BODY)
    body.pop("decoded")
    body.pop("radio")
    _, item = consumer.decode_envelope(
        f"tenant.{CANONICAL_APP_ID}.canonical", json.dumps(body).encode()
    )
    assert item.payload == {
        "payload_raw": "AQID",
        "provider": "ttn",
        "network_connection_id": "0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b",
    }
    assert item.rssi is None and item.snr is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda body: body.update(app_id="app-2"),
        lambda body: body.update(event="telemetry"),
        lambda body: body.pop("timestamp"),
        lambda body: body.update(decoded=["x"]),
        lambda body: body.update(dev_eui=""),
    ],
)
def test_canonical_rejects_invalid(mutate):
    body = dict(CANONICAL_BODY)
    mutate(body)
    with pytest.raises(ValueError):
        consumer.decode_envelope(
            f"tenant.{CANONICAL_APP_ID}.canonical", json.dumps(body).encode()
        )
```

Atualizar `test_binds_central_queue` para esperar também o exchange canônico:

```python
    assert sorted(exchange.name for exchange in FakeExchange.instances) == [
        "linx.events",
        "linx.telemetry.app-1",
        "linx.telemetry.app-2",
    ]
    assert queue.bindings == [
        ("linx.telemetry.app-1", "#"),
        ("linx.telemetry.app-2", "#"),
        ("linx.events", "tenant.*.canonical"),
    ]
```

E um teste do binding canônico isolado:

```python
def test_binds_canonical_exchange_without_central_exchanges():
    telemetry_consumer = consumer.TelemetryConsumer(
        _settings(), handler=None, amqp=FakeAmqp
    )
    queue = telemetry_consumer.declare_topology(channel=object())
    assert queue.bindings == [("linx.events", "tenant.*.canonical")]
```

- [ ] **Step 2: rodar e ver falhar**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_consumer.py -q`
Expected: FAIL em `test_decodes_canonical_envelope` / bindings.

- [ ] **Step 3: implementar config**

Em `config.py`, importar `CANONICAL_EXCHANGE` de
`linx_shared.messaging.events` e adicionar:

```python
    canonical_exchange: str = CANONICAL_EXCHANGE
    canonical_binding_key: str = "tenant.*.canonical"
```

- [ ] **Step 4: implementar decode e binding**

Em `consumer.py`:

```python
from linx_shared.messaging.events import CANONICAL_EXCHANGE

_CANONICAL_EVENT_TYPES = {"uplink": "up", "join": "join", "status": "status"}


def parse_canonical_routing_key(routing_key: str) -> str:
    parts = (routing_key or "").split(".")
    if len(parts) != 3 or parts[0] != "tenant" or parts[2] != "canonical":
        raise ValueError(f"routing key canônica inválida: {routing_key!r}")
    app_id = parts[1]
    if not app_id:
        raise ValueError(f"routing key canônica inválida: {routing_key!r}")
    return app_id
```

`decode_envelope` decide:

```python
    if routing_key.split(".", 1)[0] == "tenant":
        return _decode_canonical(routing_key, body)
    # ... contrato legado atual
```

`_decode_canonical(routing_key, body)` implementa a tabela da spec com as
validações listadas, usando `models.parse_timestamp`.

`declare_topology` ganha o exchange canônico após os `exchanges`:

```python
    canonical_exchange = amqp.Exchange(
        channel,
        settings.canonical_exchange,
        exchange_type="topic",
        durable=True,
    )
    canonical_exchange.declare()
    queue.bind(canonical_exchange, routing_key=settings.canonical_binding_key)
```

(`declare_topology` recebe novos parâmetros `canonical_exchange: str` e
`canonical_binding_key: str`; `TelemetryConsumer.declare_topology` passa os
valores de `Settings`.)

- [ ] **Step 5: rodar testes e lint**

Run:
`poetry -C linx_core/services/telemetry_edge run pytest -q`
`poetry -C linx_core/services/telemetry_edge run black --check src tests`
`poetry -C linx_core/services/telemetry_edge run isort --check-only src tests`
`poetry -C linx_core/services/telemetry_edge run flake8 src tests`
`poetry -C linx_core/services/telemetry_edge run mypy src tests`
Expected: tudo verde.

- [ ] **Step 6: commit**

```bash
git add linx_core/services/telemetry_edge/src/telemetry_edge/config.py \
  linx_core/services/telemetry_edge/src/telemetry_edge/consumer.py \
  linx_core/services/telemetry_edge/tests/test_consumer.py
git commit -m "feat(telemetry): consome eventos canônicos no telemetry-edge (#401)"
```

### Task 2: Documentação do fluxo

**Files:**
- Modify: `docs/api-externa/integration-guide.md`
- Test: `docs` apenas (MkDocs strict em CI).

**Interfaces:**
- Consumes: comportamento da Task 1.

- [ ] **Step 1: adicionar nota na seção de telemetria**

Após a introdução da seção de telemetria/stream, registrar que eventos
ingeridos pela API externa (providers TTN/Everynet/generic) chegam ao
histórico, SSE e webhooks via exchange canônico `linx.events`, e que o
caminho ChirpStack antigo continua pelo exchange por aplicação.

- [ ] **Step 2: validar docs**

Run: `mkdocs build --strict` (se disponível) ou revisar links.
Expected: build ok / sem link quebrado.

- [ ] **Step 3: commit**

```bash
git add docs/api-externa/integration-guide.md
git commit -m "docs(api-externa): eventos canônicos no histórico/SSE/webhooks (#401)"
```
