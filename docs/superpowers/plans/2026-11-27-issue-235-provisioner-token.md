# Separar credencial do gRPC do docker_provisioner — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Container de tenant comprometido não consegue usar a credencial que recebe (`SERVICE_TOKEN`) para autenticar o gRPC do `docker_provisioner`.

**Architecture:** Novo segredo `PROVISIONER_SERVICE_TOKEN` autentica exclusivamente o gRPC `DockerProvisioner`. O `SERVICE_TOKEN` continua sendo injetado no container do tenant (inalterado) e protegendo o REST da `identity_api`. `jobs_worker` e `identity_api` passam a usar o token novo no client gRPC.

**Tech Stack:** Python 3.12, FastAPI, gRPC, pydantic-settings, pytest.

**Spec:** `docs/superpowers/specs/2026-11-27-issue-235-provisioner-token-design.md`

## Global Constraints

- `require_secret` (`linx_shared/core/config.py:25`) rejeita vazio e placeholders (`changeme`, `change-me-in-production`, etc.); mensagem contém o nome da env.
- `docker_provisioner` valida segredos em `ensure_service_token()` (RuntimeError, não ValidationError); `identity_api`/`jobs_worker` validam via `field_validator` (ValidationError).
- `service_token` é campo da base `Settings`; o token novo é campo novo na mesma base.
- Tokens de teste seguem o padrão `test-*-token-0123456789abcdef` (>= 32 chars).
- Commits em português, `git add` explícito por arquivo, sem `git add .`.
- Comandos de teste: `env -u VIRTUAL_ENV poetry -C <servico> run pytest -q` (ou `-C shared`).

## Review Focus

1. **`SERVICE_TOKEN` (do tenant) NÃO autentica o gRPC** — o `authorize` do provisioner deve recusar o Bearer com `SERVICE_TOKEN`. Teste em Task 1.
2. **Provisão continua injetando `SERVICE_TOKEN` no container** — a separação não pode cortar a injeção (`docker_service.py:424`). Teste existente `test_provision_application_returns_public_fields` continua passando; validar injeção em Task 1.
3. **`identity_api` sem provisioner não quebra** — `provisioner_grpc_host` vazio (default) desabilita deprovision e não deve exigir o token novo. Teste em Task 3.
4. **`jobs_worker` deixa de exigir `SERVICE_TOKEN`** — remover o `field_validator` de `service_token` não pode quebrar o startup nem os testes de config. Teste em Task 2.
5. **Nenhum segredo real em `.env.example` / secrets de exemplo** — só placeholder. Verificação em Task 4.

---

### Task 1: Token novo no docker_provisioner (auth gRPC separada)

**Files:**
- Modify: `linx_core/shared/src/linx_shared/core/config.py:77-84` (adicionar campo na base `Settings`)
- Modify: `linx_core/services/docker_provisioner/src/docker_provisioner/server.py:46-86` (`ensure_service_token`, `authorize`)
- Modify: `linx_core/services/docker_provisioner/tests/conftest.py`
- Modify: `linx_core/services/docker_provisioner/tests/test_server.py`

**Interfaces:**
- Produces: `Settings.provisioner_service_token: str` (base, default `""`, lido de `PROVISIONER_SERVICE_TOKEN`). Consumido por Tasks 2 e 3.

- [ ] **Step 1: Escrever os testes que falham**

Em `test_server.py`, adicionar constante `PROVISIONER_TOKEN = "test-provisioner-token-0123456789abcdef"`, fixture autouse `provisioner_service_token` (monkeypatch `settings.provisioner_service_token = PROVISIONER_TOKEN`), trocar `AUTH_METADATA` para `Bearer {PROVISIONER_TOKEN}`, e os testes:

```python
def test_authorize_rejects_service_token():
    # Token do tenant (injetado) NÃO autentica o gRPC.
    context = FakeContext(
        metadata=[("authorization", "Bearer test-service-token-0123456789abcdef")]
    )
    with pytest.raises(AbortError):
        authorize(context)
    assert context.aborted[0] == grpc.StatusCode.UNAUTHENTICATED
```

Estender `test_authorize_rejects_when_token_not_configured` para monkeypatch `settings.provisioner_service_token = ""`, e `test_authorize_accepts_valid_bearer_token` passa a usar `PROVISIONER_TOKEN`. Adicionar em `test_server.py` os casos de `ensure_service_token` para o token novo (blank, placeholder, short, strong), espelhando os existentes de `service_token`.

- [ ] **Step 2: Rodar para ver falhar**

Run: `env -u VIRTUAL_ENV poetry -C services/docker_provisioner run pytest -q tests/test_server.py`
Expected: FAIL — `authorize` ainda compara `service_token`; `settings.provisioner_service_token` inexistente.

- [ ] **Step 3: Implementar**

Em `config.py`, dentro de `class Settings`, adicionar campo:

```python
provisioner_service_token: str = ""
```

Em `server.py`:
- `authorize`: trocar `expected = settings.service_token` por `expected = settings.provisioner_service_token` (linha 73); ajustar a mensagem de log da linha 75 para `PROVISIONER_SERVICE_TOKEN`.
- `ensure_service_token`: validar os dois tokens (`service_token` e `provisioner_service_token`) com as mesmas regras (não-vazio, não placeholder, >= `MIN_SERVICE_TOKEN_LENGTH`), extraindo um helper `_validate_secret(token: str, name: str) -> None` que levanta `RuntimeError` com o nome certo.

- [ ] **Step 4: Rodar para ver passar**

Run: `env -u VIRTUAL_ENV poetry -C services/docker_provisioner run pytest -q`
Expected: PASS — todos os testes de `test_server.py`, `test_docker_service.py` (injeção inalterada) e `test_config` verdes.

- [ ] **Step 5: Commit**

```bash
git add linx_core/shared/src/linx_shared/core/config.py linx_core/services/docker_provisioner/src/docker_provisioner/server.py linx_core/services/docker_provisioner/tests/conftest.py linx_core/services/docker_provisioner/tests/test_server.py
git commit -m "security(docker_provisioner): auth gRPC com PROVISIONER_SERVICE_TOKEN separado (#235)"
```

---

### Task 2: jobs_worker usa o token novo

**Files:**
- Modify: `linx_core/services/jobs_worker/src/jobs_worker/config.py:34-37`
- Modify: `linx_core/services/jobs_worker/src/jobs_worker/handlers/provision_application.py:54`
- Modify: `linx_core/services/jobs_worker/tests/conftest.py:17-20`
- Modify: `linx_core/services/jobs_worker/tests/test_startup_config.py`

**Interfaces:**
- Consumes: `Settings.provisioner_service_token` (Task 1).
- Produces: `WorkerSettings.provisioner_service_token` validado por `require_secret("PROVISIONER_SERVICE_TOKEN", value)`; handler lê `settings.provisioner_service_token`.

- [ ] **Step 1: Escrever os testes que falham**

`conftest.py`: trocar `os.environ.setdefault("SERVICE_TOKEN", ...)` por `os.environ.setdefault("PROVISIONER_SERVICE_TOKEN", "test-provisioner-token-0123456789abcdef")`.

`test_startup_config.py`:
- `_valid_env`: trocar `monkeypatch.setenv("SERVICE_TOKEN", ...)` por `monkeypatch.setenv("PROVISIONER_SERVICE_TOKEN", "test-provisioner-token-0123456789abcdef")`.
- `test_startup_accepts_full_config`: assertar `settings.provisioner_service_token == "test-provisioner-token-0123456789abcdef"` (remover assert de `service_token`).
- Renomear/reescrever `test_startup_rejects_missing_service_token` → `test_startup_rejects_missing_provisioner_service_token` (`monkeypatch.delenv("PROVISIONER_SERVICE_TOKEN")`, `pytest.raises(ValidationError, match="PROVISIONER_SERVICE_TOKEN")`).
- `test_startup_rejects_placeholder_service_token` → placeholder do `PROVISIONER_SERVICE_TOKEN`.

- [ ] **Step 2: Rodar para ver falhar**

Run: `env -u VIRTUAL_ENV poetry -C services/jobs_worker run pytest -q tests/test_startup_config.py`
Expected: FAIL — validador ainda é de `SERVICE_TOKEN`; campo `provisioner_service_token` sem validador.

- [ ] **Step 3: Implementar**

`config.py`: substituir o `field_validator("service_token")` por `field_validator("provisioner_service_token")` retornando `require_secret("PROVISIONER_SERVICE_TOKEN", value)`.

`handlers/provision_application.py:54`: `service_token=settings.provisioner_service_token`.

- [ ] **Step 4: Rodar para ver passar**

Run: `env -u VIRTUAL_ENV poetry -C services/jobs_worker run pytest -q`
Expected: PASS — `test_startup_config.py` e `test_provision_handler.py` (handler usa `client_factory` injetado, sem mudança) verdes.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/jobs_worker/src/jobs_worker/config.py linx_core/services/jobs_worker/src/jobs_worker/handlers/provision_application.py linx_core/services/jobs_worker/tests/conftest.py linx_core/services/jobs_worker/tests/test_startup_config.py
git commit -m "security(jobs_worker): client gRPC usa PROVISIONER_SERVICE_TOKEN (#235)"
```

---

### Task 3: identity_api usa o token novo (condicional)

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/config.py`
- Modify: `linx_core/services/identity_api/src/identity_api/dependencies.py:54`
- Modify: `linx_core/services/identity_api/tests/test_startup_config.py`

**Interfaces:**
- Consumes: `Settings.provisioner_service_token` (Task 1).
- Produces: `IdentitySettings.provisioner_service_token` validado **somente quando** `provisioner_grpc_host` não-vazio; `get_docker_provisioner_client` constrói o client com `service_token=settings.provisioner_service_token`.

- [ ] **Step 1: Escrever os testes que falham**

Em `test_startup_config.py` adicionar:

```python
def test_startup_accepts_provisioner_token_when_host_set(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("PROVISIONER_GRPC_HOST", "docker_provisioner:50052")
    monkeypatch.setenv("PROVISIONER_SERVICE_TOKEN", "test-provisioner-token-0123456789abcdef")
    settings = IdentitySettings(_env_file=None)
    assert settings.provisioner_service_token == "test-provisioner-token-0123456789abcdef"

def test_startup_rejects_missing_provisioner_token_when_host_set(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("PROVISIONER_GRPC_HOST", "docker_provisioner:50052")
    with pytest.raises(ValidationError, match="PROVISIONER_SERVICE_TOKEN"):
        IdentitySettings(_env_file=None)

def test_startup_allows_empty_provisioner_token_when_host_unset(monkeypatch):
    _valid_env(monkeypatch)  # provisioner_grpc_host default ""
    settings = IdentitySettings(_env_file=None)
    assert settings.provisioner_service_token == ""
```

- [ ] **Step 2: Rodar para ver falhar**

Run: `env -u VIRTUAL_ENV poetry -C services/identity_api run pytest -q tests/test_startup_config.py`
Expected: FAIL — campo/validação inexistentes.

- [ ] **Step 3: Implementar**

`config.py`: `provisioner_service_token: str = ""` já vem da base `Settings`; adicionar `model_validator(mode="after")` que, se `self.provisioner_grpc_host` não-vazio, chama `require_secret("PROVISIONER_SERVICE_TOKEN", self.provisioner_service_token)` (para o efeito de levantar `ValueError`; retornar `self`). Importar `model_validator` de pydantic.

`dependencies.py:54`: `service_token=settings.provisioner_service_token`.

- [ ] **Step 4: Rodar para ver passar**

Run: `env -u VIRTUAL_ENV poetry -C services/identity_api run pytest -q`
Expected: PASS — `test_startup_config.py` verde; `test_applications.py` e demais usam dependency override e não constroem client real (host vazio no default).

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/identity_api/src/identity_api/config.py linx_core/services/identity_api/src/identity_api/dependencies.py linx_core/services/identity_api/tests/test_startup_config.py
git commit -m "security(identity_api): deprovision usa PROVISIONER_SERVICE_TOKEN (#235)"
```

---

### Task 4: Config e documentação (compose, env, k8s, READMEs)

**Files:**
- Modify: `linx_core/docker-compose.yml`
- Modify: `linx_core/.env.example`
- Modify: `infra/kubernetes/linx-secrets.example.env`
- Modify: `linx_core/README.md`
- Modify: `proto/README.md`
- Modify: `infra/kubernetes/README.md:149`

**Interfaces:**
- Consumes: `PROVISIONER_SERVICE_TOKEN` (definido nas Tasks 1–3).

- [ ] **Step 1: Atualizar compose**

`docker-compose.yml`:
- `docker_provisioner` (linha 83): manter `SERVICE_TOKEN` (injeção) e adicionar `- PROVISIONER_SERVICE_TOKEN=${PROVISIONER_SERVICE_TOKEN:?PROVISIONER_SERVICE_TOKEN must be set}`.
- `identity_api` (linha 32): manter `SERVICE_TOKEN` (REST) e adicionar `- PROVISIONER_SERVICE_TOKEN=${PROVISIONER_SERVICE_TOKEN:?PROVISIONER_SERVICE_TOKEN must be set}`.
- `jobs_worker` (linha 118): remover `- SERVICE_TOKEN=${SERVICE_TOKEN:?...}` e adicionar `- PROVISIONER_SERVICE_TOKEN=${PROVISIONER_SERVICE_TOKEN:?PROVISIONER_SERVICE_TOKEN must be set}`.

- [ ] **Step 2: Atualizar `.env.example`**

Adicionar após `SERVICE_TOKEN` (linha 9):

```
# Token que autentica a chamada gRPC ao docker_provisioner (mínimo 32 chars).
# Separado de SERVICE_TOKEN: este nunca é injetado no container do tenant.
# Gere com: openssl rand -hex 32
PROVISIONER_SERVICE_TOKEN=change-me-in-production
```

Ajustar o comentário da linha 6 (`SERVICE_TOKEN`) para deixar de citar "chamada gRPC".

- [ ] **Step 3: Atualizar segredos k8s**

`linfra/kubernetes/linx-secrets.example.env`: adicionar `PROVISIONER_SERVICE_TOKEN=change-me` após `SERVICE_TOKEN=change-me` (linha 21). `infra/kubernetes/README.md:149`: adicionar `PROVISIONER_SERVICE_TOKEN` à lista de segredos.

- [ ] **Step 4: Atualizar READMEs**

- `linx_core/README.md:132`: trocar `authorization: Bearer <SERVICE_TOKEN>` por `authorization: Bearer <PROVISIONER_SERVICE_TOKEN>`.
- `linx_core/README.md:445`: ajustar descrição de `SERVICE_TOKEN` (só plano de controle/tenant) e adicionar linha nova `PROVISIONER_SERVICE_TOKEN` (token gRPC do provisioner, mín. 32 chars).
- `linx_core/README.md:416`: adicionar `PROVISIONER_SERVICE_TOKEN` à lista do `cp .env.example .env`.
- `proto/README.md:113`: trocar `<SERVICE_TOKEN>` por `<PROVISIONER_SERVICE_TOKEN>`.

- [ ] **Step 5: Verificação (sem segredo real)**

Run: `grep -rn "PROVISIONER_SERVICE_TOKEN" linx_core/.env.example infra/kubernetes/linx-secrets.example.env`
Expected: apenas `change-me-in-production` / `change-me` (nenhum valor real).

- [ ] **Step 6: Commit**

```bash
git add linx_core/docker-compose.yml linx_core/.env.example infra/kubernetes/linx-secrets.example.env infra/kubernetes/README.md linx_core/README.md proto/README.md
git commit -m "docs(security): propaga PROVISIONER_SERVICE_TOKEN no compose/env/k8s (#235)"
```

---

## Self-Review

- **Spec coverage:** três fronteiras mapeadas; gRPC cortado (Task 1), consumidores migrados (Tasks 2–3), infra/docs (Task 4). Renomear token do tenant é non-goal — correto ficar de fora.
- **Step scan:** cada step tem um comando + resultado; assinaturas fixas; sem corpo transcript.
- **Type consistency:** `provisioner_service_token` é o único nome em todas as tasks; env `PROVISIONER_SERVICE_TOKEN` em todo lugar.
- **Review Focus:** os 5 itens têm teste/verificação nas Tasks 1–4.
- **Proportion:** plano é mais curto que o design e não reproduz corpos de código.
