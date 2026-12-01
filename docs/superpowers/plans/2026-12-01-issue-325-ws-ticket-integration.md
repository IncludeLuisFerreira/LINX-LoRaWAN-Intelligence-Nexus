# Issue #325 — Ticket de WebSocket na Integração: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fazer a suíte de integração autenticar o WebSocket de telemetria com ticket JWT `type=ws` real, fechando o único check vermelho da PR #326.

**Architecture:** O `conftest.py` da integração gera um par RSA efêmero em memória, exporta a chave pública para o `telemetry_consumer` via interpolação do compose e assina um ticket de 60 s por conexão. Nenhum código de produção muda; o REST continua usando `TELEMETRY_SERVICE_TOKEN`.

**Tech Stack:** Python 3.12, pytest, PyJWT[crypto], websockets, Docker Compose, Poetry 2.4.1.

**Spec:** `docs/superpowers/specs/2026-12-01-issue-325-ws-ticket-integration-design.md`

## Global Constraints

- Chave privada apenas em memória; nunca commitar PEM nem escrever em disco.
- Ticket: RS256, `type=ws`, `sub` não vazio, `app_id` igual ao da conexão, TTL de 60 s.
- REST `/telemetry` continua exigindo `X-Service-Token` com `TELEMETRY_SERVICE_TOKEN`.
- Código de produção (`client/services/telemetry_consumer/src/**`) intocado.
- Commits em português, Conventional Commits, referenciando `(#325)`.
- Sem merge automático; push apenas da branch `fix/325-auth-hardening`.

## Review Focus

- PEM exportado como linha única com `\n` precisa ser normalizado pelo `ConsumerSettings`; o teste que prova é o connect WS com sucesso.
- Ticket precisa usar o `APP_ID` da fixture, não um literal; `test_uplink_mqtt_reaches_frontend_contracts` prova.
- REST não pode ser migrado para ticket por engano; `rest_get` continua com `X-Service-Token` e os testes REST existentes provam.
- Ticket expirado/de outro app não entra nesta suíte (já coberto em `telemetry_consumer/tests/test_routers.py`); não duplicar.

---

### Task 1: Harness de integração com ticket WS

**Files:**
- Modify: `tests/integration/pyproject.toml`
- Modify: `tests/integration/poetry.lock` (gerado)
- Modify: `tests/integration/telemetry/conftest.py`
- Modify: `tests/integration/telemetry/docker-compose.stack.yml`
- Modify: `tests/integration/telemetry/README.md`
- Test: `tests/integration/telemetry/test_telemetry_pipeline.py`

**Interfaces:**
- Consumes: `ConsumerSettings.jwt_public_key` (normaliza `\n` e falha fechado), `WS /ws/telemetry/{app_id}?ticket=`.
- Produces: fixture `ws_open()` sem parâmetros, abrindo conexão autenticada para `APP_ID`; helper interno `_ws_ticket(app_id: str) -> str`.

- [ ] **Step 1: Confirmar a falha atual**

Run: `tests/integration/run.sh -q`
Expected: `2 failed, 7 passed`, com `ConnectionClosedError: received 4401` nos dois testes de pipeline.

- [ ] **Step 2: Adicionar a dependência e regenerar o lock**

Em `tests/integration/pyproject.toml`, adicionar em `dependencies`:

```toml
    "pyjwt[crypto] (>=2.10.1,<3.0.0)",
```

Run: `cd tests/integration && poetry lock`
Expected: `poetry.lock` atualizado sem erro.

- [ ] **Step 3: Gerar chave e ticket no conftest**

Em `tests/integration/telemetry/conftest.py`, adicionar `from urllib.parse import quote`, `import jwt`, `from cryptography.hazmat.primitives import serialization` e `from cryptography.hazmat.primitives.asymmetric import rsa`; no nível do módulo:

```python
_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_KEY_PEM = _private_key.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption(),
).decode("utf-8")
PUBLIC_KEY_PEM = _private_key.public_key().public_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PublicFormat.SubjectPublicKeyInfo,
).decode("utf-8")

# O compose interpola esta variável do processo; linha única evita problema
# com PEM multilinha. O ConsumerSettings normaliza "\n" para quebra real.
os.environ["JWT_PUBLIC_KEY"] = PUBLIC_KEY_PEM.replace("\n", "\\n")
```

Adicionar helper:

```python
def _ws_ticket(app_id: str, ttl_seconds: int = 60) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "sub": "integration-user",
            "type": "ws",
            "app_id": app_id,
            "iat": now,
            "exp": now + ttl_seconds,
        },
        PRIVATE_KEY_PEM,
        algorithm="RS256",
    )
```

Substituir `ws_open` por:

```python
@pytest.fixture
def ws_open() -> Any:
    """Abre uma conexão WS autenticada com ticket efêmero."""

    def _open(timeout: float = 10.0) -> Any:
        ticket = quote(_ws_ticket(APP_ID), safe="")
        url = (
            f"{CONSUMER_HTTP.replace('http', 'ws')}"
            f"/ws/telemetry/{APP_ID}?ticket={ticket}"
        )
        return ws_connect(url, open_timeout=timeout)

    return _open
```

- [ ] **Step 4: Injetar a chave pública no consumer**

Em `tests/integration/telemetry/docker-compose.stack.yml`, no serviço `telemetry_consumer`, adicionar ao `environment`:

```yaml
      - JWT_PUBLIC_KEY=${JWT_PUBLIC_KEY:-}
```

Sem a variável, o consumer sobe com chave vazia e o WS falha fechado (`4401`);
os comandos manuais do README continuam subindo a stack.

- [ ] **Step 5: Rodar a suíte e confirmar verde**

Run: `tests/integration/run.sh -q`
Expected: `9 passed`.

- [ ] **Step 6: Documentar o fluxo no README**

Em `tests/integration/telemetry/README.md`, na seção de montagem, registrar: o `telemetry_consumer` valida ticket RS256 `type=ws`; a suíte gera par RSA efêmero em memória e o exporta como `JWT_PUBLIC_KEY` para o compose; o REST continua com `X-Service-Token`.

- [ ] **Step 7: Commit**

```bash
git add tests/integration/pyproject.toml tests/integration/poetry.lock \
  tests/integration/telemetry/conftest.py \
  tests/integration/telemetry/docker-compose.stack.yml \
  tests/integration/telemetry/README.md
git commit -m "test(integration): autentica WebSocket com ticket (#325)"
```

---

### Task 2: Validação final da Fase 1

**Files:**
- Verify only; no edits expected.

**Interfaces:**
- Consumes: árvore da branch `fix/325-auth-hardening` após Task 1.
- Produces: evidência de validação para atualizar a PR #326.

- [ ] **Step 1: Rodar suítes afetadas**

```bash
cd linx_core/services/identity_api && poetry run pytest -q
cd ../../../client/services/telemetry_consumer && poetry run pytest -q
cd ../../../middleware/services/client_agent && poetry run pytest -q
cd ../../../linx_core/services/docker_provisioner && poetry run pytest -q
cd ../../../linx_core/shared && poetry run pytest -q
```

Expected: todas passam (números iguais ou melhores que os da PR: 326, 97+6 skipped, 34, 57, 198+1 skipped).

- [ ] **Step 2: Rodar linters do identity_api**

```bash
cd linx_core/services/identity_api
poetry run black --check src tests
poetry run isort --check-only src tests
poetry run flake8 src tests
poetry run mypy src tests
```

Expected: todos limpos.

- [ ] **Step 3: Conferir que nenhum PEM entrou no commit**

Run: `git grep -n "BEGIN .*PRIVATE KEY" -- ':!*.lock'`
Expected: nenhum resultado (chaves geradas só em memória).

- [ ] **Step 4: Atualizar a PR #326**

Adicionar comentário com o resultado da suíte de integração e o commit novo. Não fazer merge.
