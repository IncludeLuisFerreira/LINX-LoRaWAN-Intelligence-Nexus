# Exchange canônica por tenant (#438) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mover a exchange canônica de eventos de `linx.events` para `linx.telemetry.{app_id}.events`, mantendo a credencial derivada do tenant isolada ao próprio namespace.

**Architecture:** A exchange canônica passa a ser derivada do `app_id` dentro do prefixo `linx.telemetry`, que já é coberto pela regex de permissão do usuário `tenant.{app_id}`. A fila `linx.telemetry.{app_id}.canonical` e a routing key `tenant.{app_id}.canonical` permanecem iguais. Publisher compartilhado, `telemetry_consumer`, `telemetry_edge` e testes de integração passam a usar a exchange por tenant, com credenciais derivadas reais nos serviços do cliente.

**Tech Stack:** Python 3.12+, Pika/pika-compat, pydantic-settings, pytest, RabbitMQ, Docker Compose (integração).

**Spec:** `docs/superpowers/specs/2026-12-27-438-canonical-exchange-tenant-design.md`

## Global Constraints

- Exchange canônica: `linx.telemetry.{app_id}.events`, tipo `topic`, durável.
- Fila canônica: `linx.telemetry.{app_id}.canonical`, durável.
- Routing key e binding key: `tenant.{app_id}.canonical`.
- Regex de permissão do tenant inalterada: `^linx\.telemetry\.{app_id}(\.|$)`; nenhuma permissão adicional.
- Nenhum código de runtime, default de configuração ou teste deve referenciar `linx.events`.
- `app_id` vazio/whitespace em `canonical_exchange` levanta `ValueError`.
- Respeitar `black`/`isort` com linha de 79 caracteres, `flake8` e `mypy`.
- Sem migration de banco ou renomeação de fila; mensagens já enfileiradas permanecem compatíveis.
- Testes de integração com broker real usam credencial derivada real (`tenant.{app_id}` e senha HMAC-SHA256 base64url truncada em 40 caracteres).

## Review Focus

- Credencial do tenant A tentando declarar, publicar ou consumir exchange/fila canônica do tenant B: toda operação deve ser negada pelo RabbitMQ, nunca cair no namespace alheio.
- `canonical_exchange` com `app_id` vazio ou só espaços: deve levantar `ValueError`, sem gerar nome de exchange malformado.
- Serviços `telemetry_consumer` e `telemetry_edge` no stack de integração: devem subir e operar com `RABBIT_URL` derivada, não com o usuário administrativo; falha de provisionamento precisa aparecer cedo no `conftest`.
- Evento canônico publicado com credencial derivada do tenant: deve chegar à fila canônica e aos dois consumidores (consumer e edge) sem `ACCESS_REFUSED`.
- Bindings antigos em `linx.events`: código novo não deve recriá-los nem depender deles; apenas a limpeza operacional documentada os menciona.

---

### Task 1: Helper compartilhado e topologia canônica por tenant

**Files:**
- Modify: `linx_core/shared/src/linx_shared/messaging/events.py`
- Modify: `linx_core/shared/src/linx_shared/messaging/topology.py`
- Modify: `linx_core/shared/src/linx_shared/messaging/publisher.py`
- Modify: `linx_core/shared/tests/test_canonical_publisher.py`
- Modify: `linx_core/shared/tests/test_rabbitmq.py`

**Interfaces:**
- Produces: `canonical_exchange(app_id: str) -> str` em `linx_shared.messaging.events`, retornando `linx.telemetry.{app_id}.events`.
- Produces: `CanonicalTopology.exchange` e `CanonicalEventPublisher.publish` usando `canonical_exchange(app_id)`.
- Remove: `CANONICAL_EXCHANGE` (`linx.events`).

- [ ] **Step 1: Escrever os testes falhando**

Em `linx_core/shared/tests/test_canonical_publisher.py`, adicionar `import pytest`,
trocar o import `CANONICAL_EXCHANGE` por `canonical_exchange` e atualizar as
expectativas para `f"linx.telemetry.{APP_ID}.events"`; adicionar:

```python
def test_canonical_exchange_is_namespaced_by_app() -> None:
    assert canonical_exchange(APP_ID) == f"linx.telemetry.{APP_ID}.events"
    assert canonical_queue(APP_ID) == f"linx.telemetry.{APP_ID}.canonical"
    assert canonical_routing_key(APP_ID) == f"tenant.{APP_ID}.canonical"


def test_canonical_exchange_rejects_blank_app_id() -> None:
    with pytest.raises(ValueError):
        canonical_exchange("   ")
```

Em `linx_core/shared/tests/test_rabbitmq.py`, adicionar:

```python
import re

from linx_shared.messaging.events import canonical_exchange


def test_canonical_exchange_matches_only_tenant_namespace():
    regex = tenant_namespace_regex("app-a")
    assert re.match(regex, canonical_exchange("app-a"))
    assert not re.match(regex, canonical_exchange("app-b"))
```

- [ ] **Step 2: Rodar os testes para ver falhar**

Run: `poetry -C linx_core/shared run pytest tests/test_canonical_publisher.py tests/test_rabbitmq.py -q`

Expected: FAIL com `ImportError: cannot import name 'canonical_exchange'` ou
assertion esperando `linx.events`.

- [ ] **Step 3: Implementar**

Em `events.py`, remover `CANONICAL_EXCHANGE = "linx.events"` e adicionar:

```python
def canonical_exchange(app_id: str) -> str:
    """Exchange canônica da aplicação: ``linx.telemetry.{app_id}.events``."""
    return f"{CANONICAL_QUEUE_PREFIX}.{_clean_app_id(app_id)}.events"
```

Manter `CANONICAL_EXCHANGE_TYPE = "topic"`. Em `topology.py`, importar
`canonical_exchange` e usar `exchange=canonical_exchange(cleaned)` em
`canonical_topology`. Em `publisher.py`, importar `canonical_exchange` e
publicar em `canonical_exchange(str(event.app_id))`. Atualizar docstrings que
mencionam `linx.events` para `linx.telemetry.{app_id}.events`.

- [ ] **Step 4: Rodar os testes para ver passar**

Run: `poetry -C linx_core/shared run pytest tests/test_canonical_publisher.py tests/test_rabbitmq.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/shared/src/linx_shared/messaging/events.py \
  linx_core/shared/src/linx_shared/messaging/topology.py \
  linx_core/shared/src/linx_shared/messaging/publisher.py \
  linx_core/shared/tests/test_canonical_publisher.py \
  linx_core/shared/tests/test_rabbitmq.py
git commit -m "fix(messaging): deriva exchange canônica por tenant (#438)"
```

---

### Task 2: `telemetry_consumer` usa a exchange canônica do tenant

**Files:**
- Modify: `client/services/telemetry_consumer/src/telemetry_consumer/config.py`
- Modify: `client/services/telemetry_consumer/tests/test_config.py`
- Modify: `client/services/telemetry_consumer/tests/test_consumer.py`

**Interfaces:**
- Consumes: `canonical_exchange(app_id: str) -> str` da Task 1.
- Produces: `ConsumerSettings.canonical_exchange_name` derivando `linx.telemetry.{app_id}.events`.

- [ ] **Step 1: Escrever os testes falhando**

Em `client/services/telemetry_consumer/tests/test_config.py`, adicionar:

```python
def test_canonical_exchange_name_is_derived_from_app_id():
    settings = ConsumerSettings(app_id="app-1")
    assert settings.canonical_exchange_name == "linx.telemetry.app-1.events"
    assert settings.canonical_queue_name == "linx.telemetry.app-1.canonical"
    assert settings.canonical_binding_key == "tenant.app-1.canonical"
```

Em `client/services/telemetry_consumer/tests/test_consumer.py`, atualizar
`test_open_declares_topology` para esperar
`consumer._canonical_exchange.name == "linx.telemetry.app-1.events"`.

- [ ] **Step 2: Rodar os testes para ver falhar**

Run: `poetry -C client/services/telemetry_consumer run pytest tests/test_config.py::test_canonical_exchange_name_is_derived_from_app_id tests/test_consumer.py::test_open_declares_topology -q`

Expected: FAIL com `linx.events`.

- [ ] **Step 3: Implementar**

Em `config.py`, importar `canonical_exchange` de
`linx_shared.messaging.events` e mudar:

```python
    @property
    def canonical_exchange_name(self) -> str:
        return canonical_exchange(self.app_id)
```

- [ ] **Step 4: Rodar os testes para ver passar**

Run: `poetry -C client/services/telemetry_consumer run pytest tests/test_config.py::test_canonical_exchange_name_is_derived_from_app_id tests/test_consumer.py::test_open_declares_topology -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/services/telemetry_consumer/src/telemetry_consumer/config.py \
  client/services/telemetry_consumer/tests/test_config.py \
  client/services/telemetry_consumer/tests/test_consumer.py
git commit -m "fix(telemetry-consumer): usa exchange canônica por tenant (#438)"
```

---

### Task 3: `telemetry_edge` usa a exchange canônica do tenant

**Files:**
- Modify: `client/services/telemetry_edge/src/telemetry_edge/config.py`
- Modify: `client/services/telemetry_edge/src/telemetry_edge/consumer.py`
- Modify: `client/services/telemetry_edge/tests/test_config.py`
- Modify: `client/services/telemetry_edge/tests/test_consumer.py`

**Interfaces:**
- Consumes: `canonical_exchange(app_id: str) -> str` da Task 1.
- Produces: `ConsumerSettings.canonical_exchange` derivando `linx.telemetry.{app_id}.events`.
- Produces: `declare_topology(amqp, channel, *, queue_name, exchange_name, binding_key, canonical_exchange_name, canonical_binding_key=None)` com `canonical_exchange_name` obrigatório.

- [ ] **Step 1: Escrever os testes falhando**

Em `client/services/telemetry_edge/tests/test_config.py`, atualizar
`test_defaults_are_tenant_scoped` para
`assert settings.canonical_exchange == "linx.telemetry.app-a.events"`.

Em `client/services/telemetry_edge/tests/test_consumer.py`, atualizar
`test_binds_edge_queue_to_tenant_exchange` para esperar os exchanges
`["linx.telemetry.app-1", "linx.telemetry.app-1.events"]` e o binding
`("linx.telemetry.app-1.events", "tenant.app-1.canonical")`.

- [ ] **Step 2: Rodar os testes para ver falhar**

Run: `poetry -C client/services/telemetry_edge run pytest tests/test_config.py::test_defaults_are_tenant_scoped tests/test_consumer.py::test_binds_edge_queue_to_tenant_exchange -q`

Expected: FAIL com `linx.events`.

- [ ] **Step 3: Implementar**

Em `config.py`, importar `canonical_exchange` de
`linx_shared.messaging.events` e mudar:

```python
    @property
    def canonical_exchange(self) -> str:
        return canonical_exchange(self.app_id)
```

Em `consumer.py`, remover o default `"linx.events"` do parâmetro
`canonical_exchange_name` de `declare_topology`, tornando-o obrigatório, e
atualizar os docstrings de `declare_topology`/`_decode_canonical` para
`linx.telemetry.{app_id}.events`. O chamador
`TelemetryConsumer.declare_topology` continua passando
`self._settings.canonical_exchange`.

- [ ] **Step 4: Rodar os testes para ver passar**

Run: `poetry -C client/services/telemetry_edge run pytest tests/test_config.py::test_defaults_are_tenant_scoped tests/test_consumer.py::test_binds_edge_queue_to_tenant_exchange -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/services/telemetry_edge/src/telemetry_edge/config.py \
  client/services/telemetry_edge/src/telemetry_edge/consumer.py \
  client/services/telemetry_edge/tests/test_config.py \
  client/services/telemetry_edge/tests/test_consumer.py
git commit -m "fix(telemetry-edge): usa exchange canônica por tenant (#438)"
```

---

### Task 4: Testes de broker real para namespace canônico

**Files:**
- Modify: `client/services/telemetry_consumer/tests/test_isolation_integration.py`

**Interfaces:**
- Consumes: `canonical_exchange`, `canonical_queue` e `canonical_routing_key` de `linx_shared.messaging.events`.
- Consumes: helpers existentes `_tenant_url(app_id)` e fixture `two_apps`.

- [ ] **Step 1: Escrever os testes**

Em `test_isolation_integration.py`, importar:

```python
from linx_shared.messaging.events import (
    canonical_exchange,
    canonical_queue,
    canonical_routing_key,
)
```

Adicionar o helper e os testes:

```python
def _declare_canonical(channel, app_id: str):
    exchange = amqp.Exchange(
        channel,
        canonical_exchange(app_id),
        exchange_type="topic",
        durable=True,
    )
    exchange.declare()
    queue = amqp.Queue(
        channel,
        canonical_queue(app_id),
        durable=True,
        auto_delete=False,
    )
    queue.declare()
    queue.bind(exchange, routing_key=canonical_routing_key(app_id))
    return exchange, queue


def test_tenant_publishes_and_consumes_own_canonical_namespace(two_apps):
    app_a, _ = two_apps
    connection = amqp.Connection(_tenant_url(app_a))
    channel = connection.channel()
    channel.enable_publisher_confirms()
    exchange, queue = _declare_canonical(channel, app_a)
    message = amqp.Message(channel, json.dumps({"app_id": app_a}).encode())
    assert message.publish(exchange, canonical_routing_key(app_a))
    received = next(iter(queue.consume(no_ack=True)), None)
    assert received is not None
    connection.close()


def _provisioned_canonical_b(app_b: str) -> None:
    conn_b = amqp.Connection(_tenant_url(app_b))
    try:
        _declare_canonical(conn_b.channel(), app_b)
    finally:
        conn_b.close()


def test_tenant_a_cannot_publish_to_tenant_b_canonical_exchange(two_apps):
    app_a, app_b = two_apps
    _provisioned_canonical_b(app_b)
    conn_a = amqp.Connection(_tenant_url(app_a))
    try:
        channel = conn_a.channel()
        channel.enable_publisher_confirms()
        with pytest.raises(Exception):
            amqp.Message(channel, b"{}").publish(
                canonical_exchange(app_b),
                canonical_routing_key(app_b),
            )
    finally:
        conn_a.close()


def test_tenant_a_cannot_declare_or_consume_tenant_b_canonical_queue(two_apps):
    app_a, app_b = two_apps
    _provisioned_canonical_b(app_b)

    conn_declare = amqp.Connection(_tenant_url(app_a))
    try:
        with pytest.raises(Exception):
            amqp.Exchange(
                conn_declare.channel(),
                canonical_exchange(app_b),
                exchange_type="topic",
                durable=True,
            ).declare()
    finally:
        conn_declare.close()

    conn_read = amqp.Connection(_tenant_url(app_a))
    try:
        queue = amqp.Queue(
            conn_read.channel(),
            canonical_queue(app_b),
            durable=True,
            auto_delete=False,
        )
        with pytest.raises(Exception):
            next(iter(queue.consume(no_ack=True)), None)
    finally:
        conn_read.close()
```

Usar conexões separadas em cada tentativa negada para que o fechamento do
canal por `ACCESS_REFUSED` não mascare a operação seguinte. Antes de rodar,
subir um RabbitMQ local (ou usar o serviço do `telemetry-consumer-ci`) e
exportar as variáveis `RABBITMQ_ISOLATION_*`.

- [ ] **Step 2: Rodar os testes**

Run: `poetry -C client/services/telemetry_consumer run pytest tests/test_isolation_integration.py -q`

Expected: PASS com broker real configurado; sem as variáveis de broker, os
testes são pulados e não contam como verificação.

- [ ] **Step 3: Commit**

```bash
git add client/services/telemetry_consumer/tests/test_isolation_integration.py
git commit -m "test(telemetry-consumer): valida isolamento da exchange canônica (#438)"
```

---

### Task 5: Stack de integração com credencial derivada do tenant

**Files:**
- Modify: `tests/integration/telemetry/docker-compose.stack.yml`
- Modify: `tests/integration/telemetry/conftest.py`
- Modify: `tests/integration/telemetry/test.env`
- Modify: `tests/integration/telemetry/test_tenant_endpoint_contract.py`

**Interfaces:**
- Produces: `RABBITMQ_TENANT_PASSWORD` exportada pelo `conftest.py` a partir de `APP_ID` + `RABBITMQ_TENANT_SECRET`.
- Produces: usuário/pedido de permissão provisionados via management API antes de subir `telemetry_consumer`/`telemetry_edge`.
- Compose: `telemetry_consumer` e `telemetry_edge` usam `amqp://tenant.${APP_ID}:${RABBITMQ_TENANT_PASSWORD}@rabbitmq:5672/%2f`; `routing` permanece administrativo.

- [ ] **Step 1: Alterar o compose para credencial derivada e ver o teste falhar**

Em `docker-compose.stack.yml`, trocar somente o `RABBIT_URL` de
`telemetry_consumer` e `telemetry_edge` para:

```yaml
- RABBIT_URL=amqp://tenant.${APP_ID}:${RABBITMQ_TENANT_PASSWORD}@rabbitmq:5672/%2f
```

Em `test.env`, remover `RABBITMQ_TENANT_PASS=it-tenant-pass` e deixar um
comentário de que `RABBITMQ_TENANT_PASSWORD` é derivada pelo `conftest.py`.

Run: `tests/integration/run.sh telemetry/test_tenant_endpoint_contract.py -k canonical -q`

Expected: FAIL porque o usuário `tenant.{APP_ID}` ainda não foi provisionado /
`RABBITMQ_TENANT_PASSWORD` não foi definida.

- [ ] **Step 2: Implementar o provisionamento e a senha derivada no `conftest.py`**

Adicionar imports `base64`, `hashlib`, `hmac`, `re` e o helper espelhando
`linx_shared.core.rabbitmq.derive_tenant_password`:

```python
def _derive_tenant_password(app_id: str, secret: str) -> str:
    digest = hmac.new(
        secret.encode(), app_id.encode(), hashlib.sha256
    ).digest()
    encoded = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return encoded[:40]
```

Depois de `APP_ID`, definir:

```python
TENANT_USER = f"tenant.{APP_ID}"
TENANT_RABBIT_PASSWORD = _derive_tenant_password(
    APP_ID, _ENV.get("RABBITMQ_TENANT_SECRET", "")
)
TENANT_NAMESPACE_REGEX = rf"^linx\.telemetry\.{re.escape(APP_ID)}(\.|$)"
os.environ["RABBITMQ_TENANT_PASSWORD"] = TENANT_RABBIT_PASSWORD
```

Adicionar `_provision_tenant_rabbitmq()` que:
1. aguarda `GET {RABBIT_MGMT}/api/overview` responder 200 com retry até 30s
   usando `httpx` e `auth=(MGMT_USER, MGMT_PASS)`;
2. faz `PUT {RABBIT_MGMT}/api/users/{TENANT_USER}` com
   `{"password": TENANT_RABBIT_PASSWORD, "tags": ""}`;
3. faz `PUT {RABBIT_MGMT}/api/permissions/%2F/{TENANT_USER}` com
   `{"configure": TENANT_NAMESPACE_REGEX, "write": TENANT_NAMESPACE_REGEX, "read": TENANT_NAMESPACE_REGEX}`;
4. levanta `RuntimeError` com status/corpo se qualquer PUT retornar `>= 400`.

No fixture `stack`, após subir o Mosquitto do infra e antes de subir
`SERVICES`:
- subir apenas `rabbitmq` com
  `compose("up", "-d", "--wait", "--wait-timeout", UP_TIMEOUT, "rabbitmq", check=False)`;
- em falha, imprimir stdout/stderr, `_dump_logs(iter(("rabbitmq",)))` e abortar
  com `pytest.exit`;
- chamar `_provision_tenant_rabbitmq()`;
- então executar o `compose("up", "-d", "--build", "--wait", ... *SERVICES)`
  existente.

Atualizar os docstrings de `publish_canonical` no `conftest.py` e do teste
`test_canonical_ingest_persists_and_serves_from_tenant_edge` em
`test_tenant_endpoint_contract.py` para citar a exchange por tenant
`linx.telemetry.{APP_ID}.events`/`linx.telemetry.<app_id>.events`.

- [ ] **Step 3: Rodar o teste de integração para ver passar**

Run: `tests/integration/run.sh telemetry/test_tenant_endpoint_contract.py -k canonical -q`

Expected: PASS. O publisher roda dentro do container do `telemetry_consumer`
com a `RABBIT_URL` derivada do tenant, publica na exchange do próprio app e o
evento aparece no store e no endpoint do `telemetry_edge`.

- [ ] **Step 4: Commit**

```bash
git add tests/integration/telemetry/docker-compose.stack.yml \
  tests/integration/telemetry/conftest.py \
  tests/integration/telemetry/test.env \
  tests/integration/telemetry/test_tenant_endpoint_contract.py
git commit -m "test(integration): usa credencial derivada no fluxo canônico (#438)"
```

---

### Task 6: Documentação da topologia canônica por tenant

**Files:**
- Modify: `docs/telemetry-consumer/rabbitmq-isolation.md`
- Modify: `docs/runbooks/thingsboard-ui.md`
- Modify: `client/README.md`

**Interfaces:**
- Nenhum código; documenta exchange `linx.telemetry.{app_id}.events`, fila canônica, binding `tenant.{app_id}.canonical` e limpeza da exchange legada `linx.events`.

- [ ] **Step 1: Atualizar `rabbitmq-isolation.md`**

Adicionar à tabela de topologia:
- Exchange canônica `linx.telemetry.{app_id}.events` (`topic`, durável) como
  ponto de publicação do evento canônico.
- Fila canônica `linx.telemetry.{app_id}.canonical` e binding
  `tenant.{app_id}.canonical`.
Explicar que a regex `^linx\.telemetry\.{app_id}(\.|$)` já cobre a exchange e a
fila canônicas, e remover qualquer menção operacional atual a `linx.events`.

- [ ] **Step 2: Atualizar runbook e README do client**

Em `docs/runbooks/thingsboard-ui.md`, trocar as referências a `linx.events`
com `tenant.*.canonical` por `linx.telemetry.<app_id>.events` com
`tenant.<app_id>.canonical`; incluir nota de que `linx.events` é legado e seus
bindings/exchange órfãos podem ser removidos após a migração.

Em `client/README.md`, atualizar a frase da topologia canônica para citar
`linx.telemetry.<APP_ID>.events` em vez de `linx.events`.

- [ ] **Step 3: Verificar ausência de `linx.events` em runtime/docs vivas**

Run: `grep -rn "linx\.events" --include='*.py' --include='*.md' --include='*.yml' --include='*.yaml' --exclude-dir=.venv --exclude-dir=node_modules --exclude-dir=.git linx_core client tests docs/telemetry-consumer docs/runbooks`

Expected: apenas referências históricas em `docs/superpowers/**` ou notas
explícitas de legado/limpeza; nenhuma em código de runtime, defaults ou testes.

- [ ] **Step 4: Commit**

```bash
git add docs/telemetry-consumer/rabbitmq-isolation.md \
  docs/runbooks/thingsboard-ui.md \
  client/README.md
git commit -m "docs(telemetry): documenta exchange canônica por tenant (#438)"
```

---

## Verificação final

- [ ] Rodar lint/typecheck/testes dos pacotes compartilhados e dos dois serviços:

```bash
poetry -C linx_core/shared run pytest -q
poetry -C client/services/telemetry_consumer run pytest tests/test_config.py tests/test_consumer.py -q
poetry -C client/services/telemetry_edge run pytest tests/test_config.py tests/test_consumer.py -q
```

- [ ] Rodar os testes de isolamento com broker real e a suíte de integração de
  telemetria, com RabbitMQ/Docker disponíveis:

```bash
poetry -C client/services/telemetry_consumer run pytest tests/test_isolation_integration.py -q
tests/integration/run.sh telemetry/test_tenant_endpoint_contract.py -k canonical -q
```

- [ ] Rodar `black --check`, `isort --check-only`, `flake8` e `mypy` conforme
  os workflows de `linx_core/shared`, `telemetry_consumer` e `telemetry_edge`.

Resultado esperado: todos os comandos passam; nenhum serviço de cliente usa
`linx.events`; tenant A é negado ao acessar recursos canônicos do tenant B.
