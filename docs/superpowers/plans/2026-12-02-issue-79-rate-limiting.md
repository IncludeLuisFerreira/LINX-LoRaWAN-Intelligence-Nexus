# Rate Limiting (slowapi + Redis) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Aplicar limite global de 100 req/min por IP e limite compartilhado de 10 req/min nos dois endpoints de login, com contadores em Redis e resposta 429.

**Architecture:** O `identity_api` ganha um `Limiter` único do slowapi, com `application_limits` (bucket `global` compartilhado entre rotas) aplicado pelo `IdentityRateLimitMiddleware`, e `shared_limit` em uma dependência de `/auth/login` + `/auth/token` que roda antes da validação do body. O storage é `memory://` em dev/teste e Redis no Compose/K8s, com timeouts curtos e chamadas ao storage em threadpool. O IP real vem do `ProxyHeadersMiddleware` do uvicorn, configurado apenas com a rede do proxy; a porta do Compose fica em loopback por default.

**Tech Stack:** Python 3.12, FastAPI 0.141, slowapi 0.1.10, limits 5.x, redis 5.x, pytest 9, Docker Compose, Kubernetes/k3s, Redis 7.

**Spec:** `docs/superpowers/specs/2026-12-02-issue-79-rate-limiting-design.md`

**Base branch:** `origin/develop` (`1640145`).
**Branch:** `feat/79-rate-limiting`.

## Global Constraints

- `slowapi == 0.1.10` (pin exato: o middleware de compatibilidade usa helpers
  privados desta versão); `redis >=5.0,<6.0` e `limits >=5.8.0,<6.0.0`
  (dependência direta para não pular major em updates futuros).
- Não instalar `slowapi[redis]` (o extra pina `redis<4`).
- Limite global: `100/minute`; login/token: `10/minute`.
- Storage em produção: apenas `redis://` ou `rediss://`; `memory://` deve falhar no startup.
- `swallow_errors=True`: Redis fora do ar não pode gerar 500.
- `/health` (GET e HEAD) isento de rate limit.
- Redis interno, sem `ports`/NodePort; sem senha ou persistência nesta issue.
- `FORWARDED_ALLOW_IPS` nunca pode ser `*`.
- Nenhum certificado, chave ou segredo versionado.
- Commits em português, Conventional Commits, com `(#79)`.
- `git add` explícito, arquivo por arquivo; sem merge automático.

## Review Focus

- **Cliente atrás dos dois nginx:** o limite deve usar o IP do cliente, não o IP do proxy. Coberto pelos testes de `ProxyHeadersMiddleware` na Task 5.
- **Redis indisponível:** a requisição deve continuar (sem 500) e logar a falha. Coberto na Task 5.
- **Duas réplicas do `identity_api`:** o contador precisa ser compartilhado no Redis, não por processo. Verificação de deploy nas Tasks 6 e 7.
- **Probes de saúde:** `/health` não pode retornar 429 nem consumir o bucket global. Coberto na Task 3.
- **Login por duas rotas:** `/auth/login` e `/auth/token` precisam compartilhar o mesmo contador; cinco tentativas em cada devem esgotar o limite. Coberto na Task 4.

---

### Task 1: Dependências slowapi e redis

**Files:**
- Modify: `linx_core/services/identity_api/pyproject.toml`
- Modify: `linx_core/services/identity_api/poetry.lock`

**Interfaces:**
- Consumes: ambiente Poetry do `identity_api`.
- Produces: pacotes `slowapi` e `redis` importáveis; versões registradas no lock.

- [ ] **Step 1: Adicionar as dependências**

Run:

```bash
cd linx_core/services/identity_api
poetry add "slowapi>=0.1.10,<0.2.0" "redis>=5.0,<6.0" "limits>=5.8.0,<6.0.0"
```

Expected: `pyproject.toml` lista `slowapi`, `redis` e `limits`;
`poetry.lock` atualiza sem erro de resolução.

- [ ] **Step 2: Verificar as versões instaladas**

Run:

```bash
poetry run python -c "from importlib.metadata import version; print(version('slowapi'), version('redis'))"
```

Expected: `0.1.10` (ou 0.1.x >= 0.1.10) e `5.x`.

- [ ] **Step 3: Confirmar que o slowapi importa sem o extra redis**

Run:

```bash
poetry run python -c "from slowapi import Limiter; from slowapi.util import get_remote_address; print(Limiter, get_remote_address)"
```

Expected: imprime as classes/funções, sem ImportError.

- [ ] **Step 4: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-79-rate-limiting
git add linx_core/services/identity_api/pyproject.toml \
  linx_core/services/identity_api/poetry.lock
git commit -m "feat(backend): adiciona slowapi e redis ao identity_api (#79)"
```

---

### Task 2: Configuração RATE_LIMIT_* e validação de produção

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/config.py`
- Test: `linx_core/services/identity_api/tests/test_startup_config.py`

**Interfaces:**
- Consumes: `IdentitySettings` existente e `_valid_env` dos testes.
- Produces: campos `rate_limit_storage_uri`, `rate_limit_default` e
  `rate_limit_login`; startup rejeita `memory://` em produção.

- [ ] **Step 1: Escrever os testes que falham**

Adicionar em `tests/test_startup_config.py`:

```python
def test_startup_accepts_memory_rate_limit_in_development(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "memory://")

    settings = IdentitySettings(_env_file=None)

    assert settings.rate_limit_storage_uri == "memory://"
    assert settings.rate_limit_default == "100/minute"
    assert settings.rate_limit_login == "10/minute"


def test_startup_rejects_memory_rate_limit_in_production(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "memory://")

    with pytest.raises(ValidationError, match="RATE_LIMIT_STORAGE_URI"):
        IdentitySettings(_env_file=None)


def test_startup_accepts_redis_rate_limit_in_production(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "RATE_LIMIT_STORAGE_URI", "redis://redis:6379/0"
    )

    settings = IdentitySettings(_env_file=None)

    assert settings.rate_limit_storage_uri == "redis://redis:6379/0"


def test_startup_rejects_invalid_rate_limit_storage(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "http://redis:6379/0")

    with pytest.raises(ValidationError, match="RATE_LIMIT_STORAGE_URI"):
        IdentitySettings(_env_file=None)


def test_startup_accepts_rediss_rate_limit_in_production(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URI", "rediss://redis:6379/0")

    settings = IdentitySettings(_env_file=None)

    assert settings.rate_limit_storage_uri == "rediss://redis:6379/0"


@pytest.mark.parametrize(
    ("env_name", "value"),
    [
        ("RATE_LIMIT_LOGIN", "10/minuto"),
        ("RATE_LIMIT_DEFAULT", "cem/minuto"),
    ],
)
def test_startup_rejects_invalid_rate_limit_string(
    monkeypatch, env_name, value
):
    _valid_env(monkeypatch)
    monkeypatch.setenv(env_name, value)

    with pytest.raises(ValidationError, match=env_name):
        IdentitySettings(_env_file=None)
```

- [ ] **Step 2: Rodar os testes para confirmar a falha**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest -q tests/test_startup_config.py -k rate_limit
```

Expected: FAIL; os campos ainda não existem (ou o default não é validado).

- [ ] **Step 3: Implementar os campos e validadores**

Em `config.py`, adicionar `from limits import parse` aos imports e os campos
em `IdentitySettings` perto das demais configurações de runtime:

```python
    rate_limit_storage_uri: str = Field(default="memory://", repr=False)
    rate_limit_default: str = "100/minute"
    rate_limit_login: str = "10/minute"
```

Adicionar os validadores de formato (`parse` vem de `limits`):

```python
    @field_validator("rate_limit_storage_uri")
    @classmethod
    def _validate_rate_limit_storage_uri(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned.startswith(("memory://", "redis://", "rediss://")):
            raise ValueError(
                "RATE_LIMIT_STORAGE_URI must start with memory://, "
                "redis:// or rediss://."
            )
        return cleaned

    @field_validator("rate_limit_default", "rate_limit_login")
    @classmethod
    def _validate_rate_limit_value(
        cls, value: str, info: ValidationInfo
    ) -> str:
        cleaned = (value or "").strip()
        env_name = {
            "rate_limit_default": "RATE_LIMIT_DEFAULT",
            "rate_limit_login": "RATE_LIMIT_LOGIN",
        }[info.field_name]
        try:
            parse(cleaned)
        except ValueError as exc:
            raise ValueError(
                f"{env_name} must be a valid rate limit string, "
                "e.g. '100/minute'."
            ) from exc
        return cleaned
```

Adicionar ao `@model_validator(mode="after")` a regra positiva de produção:

```python
        if self.environment == "production" and not (
            self.rate_limit_storage_uri.startswith(("redis://", "rediss://"))
        ):
            raise ValueError(
                "RATE_LIMIT_STORAGE_URI must use Redis (redis:// or "
                "rediss://) in production."
            )
```

- [ ] **Step 4: Rodar os testes para confirmar o verde**

Run:

```bash
poetry run pytest -q tests/test_startup_config.py -k rate_limit
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-79-rate-limiting
git add linx_core/services/identity_api/src/identity_api/config.py \
  linx_core/services/identity_api/tests/test_startup_config.py
git commit -m "feat(backend): configura rate limiting com Redis (#79)"
```

---

### Task 3: Limiter global, middleware e /health isento

**Files:**
- Create: `linx_core/services/identity_api/src/identity_api/rate_limit.py`
- Modify: `linx_core/services/identity_api/src/identity_api/main.py`
- Modify: `linx_core/services/identity_api/tests/conftest.py`
- Create: `linx_core/services/identity_api/tests/test_rate_limit.py`

**Interfaces:**
- Consumes: `settings.rate_limit_*` da Task 2.
- Produces: `identity_api.rate_limit.limiter` (instância `slowapi.Limiter`);
  `/health` isento; respostas 429 do limite global.
- Produces: fixtures `rate_limiter_enabled` e comportamento autouse que
  desabilita o limiter nos testes existentes.

- [ ] **Step 1: Preparar o isolamento dos testes**

Em `tests/conftest.py`, logo após os `os.environ.setdefault` existentes,
forçar storage em memória (testes nunca podem tocar Redis real):

```python
os.environ["RATE_LIMIT_STORAGE_URI"] = "memory://"
```

Adicionar as fixtures:

```python
@pytest.fixture(autouse=True)
def rate_limiter_disabled():
    from identity_api.rate_limit import limiter

    previous = limiter.enabled
    limiter.enabled = False
    limiter.reset()
    yield
    limiter.reset()
    limiter.enabled = previous


@pytest.fixture
def rate_limiter_enabled():
    from identity_api.rate_limit import limiter

    limiter.reset()
    limiter.enabled = True
    yield limiter
    limiter.enabled = False
    limiter.reset()
```

- [ ] **Step 2: Escrever os testes que falham**

Criar `tests/test_rate_limit.py`:

```python
from fastapi.testclient import TestClient
from linx_shared.db.base import get_db

from identity_api.main import app

client = TestClient(app)
REFRESH_URL = "/api/v1/auth/refresh"


class _OkSession:
    def execute(self, *args, **kwargs):
        return None


def test_global_limit_returns_429_after_100_requests(rate_limiter_enabled):
    for _ in range(100):
        response = client.post(REFRESH_URL)
        assert response.status_code == 401

    response = client.post(REFRESH_URL)

    assert response.status_code == 429
    assert response.headers["Retry-After"].isdigit()
    assert response.json()["error"].startswith("Rate limit exceeded")


def test_global_limit_bucket_is_shared_across_routes(rate_limiter_enabled):
    for _ in range(99):
        assert client.post(REFRESH_URL).status_code == 401

    assert client.get("/api/v1/user").status_code == 401

    assert client.post(REFRESH_URL).status_code == 429


def test_health_is_exempt_from_global_limit(rate_limiter_enabled):
    app.dependency_overrides[get_db] = lambda: _OkSession()
    try:
        for _ in range(101):
            assert client.get("/health").status_code == 200
    finally:
        app.dependency_overrides.pop(get_db, None)
```

- [ ] **Step 3: Rodar os testes para confirmar a falha**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest -q tests/test_rate_limit.py
```

Expected: FAIL/ERROR; `identity_api.rate_limit` ainda não existe.

- [ ] **Step 4: Criar o limiter**

Criar `src/identity_api/rate_limit.py`:

```python
from slowapi import Limiter
from slowapi.util import get_remote_address

from identity_api.config import settings

_STORAGE_OPTIONS = {
    "socket_connect_timeout": 1.0,
    "socket_timeout": 1.0,
}

limiter = Limiter(
    key_func=get_remote_address,
    application_limits=[settings.rate_limit_default],
    storage_uri=settings.rate_limit_storage_uri,
    storage_options=_STORAGE_OPTIONS,
    headers_enabled=True,
    swallow_errors=True,
    key_prefix="identity_api",
)
```

`application_limits` cria o bucket `global`, compartilhado entre rotas;
`default_limits` criaria um bucket por URL.

- [ ] **Step 5: Ligar o limiter na aplicação**

Em `main.py`, adicionar imports:

```python
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from identity_api.rate_limit import limiter
```

Dentro de `create_app()`, após a criação do `FastAPI(...)` e antes de
registrar as rotas:

```python
    application.state.limiter = limiter
    application.add_exception_handler(
        RateLimitExceeded, _rate_limit_exceeded_handler
    )
    application.add_middleware(SlowAPIMiddleware)
```

No endpoint `/health`, adicionar `@limiter.exempt` como decorator mais interno:

```python
    @application.get("/health")
    @application.head("/health", include_in_schema=False)
    @limiter.exempt
    def health(response: Response, db: Session = Depends(get_db)) -> dict:
        ...
```

- [ ] **Step 6: Rodar os testes para confirmar o verde**

Run:

```bash
poetry run pytest -q tests/test_rate_limit.py tests/test_main.py
```

Expected: PASS; o 101º refresh retorna 429 e 101 GETs em `/health` retornam 200.

- [ ] **Step 7: Rodar a suíte existente do identity_api**

Run:

```bash
poetry run pytest -q
```

Expected: PASS sem flakiness de rate limit (fixture autouse desabilita o limiter
nos testes que não são de limite).

- [ ] **Step 8: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-79-rate-limiting
git add linx_core/services/identity_api/src/identity_api/rate_limit.py \
  linx_core/services/identity_api/src/identity_api/main.py \
  linx_core/services/identity_api/tests/conftest.py \
  linx_core/services/identity_api/tests/test_rate_limit.py
git commit -m "feat(backend): aplica limite global por IP (#79)"
```

---

### Task 4: Limite compartilhado em /auth/login e /auth/token

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/routes/auth.py`
- Modify: `docs/openapi-stub.json`
- Test: `linx_core/services/identity_api/tests/test_auth.py`

**Interfaces:**
- Consumes: `identity_api.rate_limit.limiter` da Task 3; fixture
  `rate_limiter_enabled` do conftest.
- Produces: dependência `login_rate_limit` com
  `shared_limit("10/minute", scope="auth_login")` usada por `/login` e
  `/token`; 11ª tentativa retorna 429, inclusive com body inválido.

- [ ] **Step 1: Escrever os testes que falham**

Adicionar em `tests/test_auth.py`:

```python
def test_login_returns_429_on_eleventh_attempt(rate_limiter_enabled):
    _create_user()

    for _ in range(10):
        response = client.post(
            LOGIN_URL,
            json={"email": "user@example.com", "password": "wrong"},
        )
        assert response.status_code == 401

    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "wrong"},
    )

    assert response.status_code == 429
    assert response.headers["Retry-After"].isdigit()


def test_login_and_token_share_the_same_limit(rate_limiter_enabled):
    _create_user()

    for _ in range(5):
        response = client.post(
            LOGIN_URL,
            json={"email": "user@example.com", "password": "wrong"},
        )
        assert response.status_code == 401

    for _ in range(5):
        response = client.post(
            TOKEN_URL,
            data={"username": "user@example.com", "password": "wrong"},
        )
        assert response.status_code == 401

    response = client.post(
        TOKEN_URL,
        data={"username": "user@example.com", "password": "wrong"},
    )

    assert response.status_code == 429


def test_malformed_login_bodies_count_toward_limit(rate_limiter_enabled):
    malformed = {"email": "not-an-email", "password": "x"}

    for _ in range(10):
        assert client.post(LOGIN_URL, json=malformed).status_code == 422

    assert client.post(LOGIN_URL, json=malformed).status_code == 429
```

- [ ] **Step 2: Rodar os testes para confirmar a falha**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest -q tests/test_auth.py -k "429 or share"
```

Expected: FAIL; a 11ª tentativa ainda retorna 401 e bodies malformados não
consomem o contador.

- [ ] **Step 3: Aplicar o limite compartilhado como dependência**

Em `routes/auth.py`, garantir `Request` e `Response` no import do FastAPI e o
import do limiter:

```python
from identity_api.rate_limit import limiter
```

Criar a dependência antes das rotas:

```python
@limiter.shared_limit(
    identity_settings.rate_limit_login, scope="auth_login"
)
def login_rate_limit(request: Request, response: Response) -> None:
    return None
```

O `response: Response` é exigido pelo slowapi para injetar os headers
`X-RateLimit-*` quando a requisição não é bloqueada; nem `request` nem
`response` aparecem no contrato OpenAPI.

Alterar as rotas para depender dela, documentar o 429 e remover o decorator e
o parâmetro `request` dos handlers:

```python
@router.post(
    "/login",
    response_model=TokenResponse,
    responses={
        401: {"description": "Invalid credentials"},
        429: {"description": "Too many login attempts"},
    },
    dependencies=[Depends(login_rate_limit)],
)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> TokenResponse:
    ...
```

```python
@router.post(
    "/token",
    response_model=TokenResponse,
    responses={
        401: {"description": "Invalid credentials"},
        429: {"description": "Too many login attempts"},
    },
    dependencies=[Depends(login_rate_limit)],
)
def token(
    response: Response,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> TokenResponse:
    ...
```

O FastAPI resolve dependências antes de validar o body: um corpo malformado
retorna 422, mas consome o contador. Não adicionar o limite em `/refresh` nem
`/ws-ticket`: eles ficam cobertos apenas pelo limite global. Como o handler de
login/token não tem decorator, o middleware continua aplicando o bucket
global; a dependência checa somente o bucket `auth_login`.

- [ ] **Step 4: Rodar os testes para confirmar o verde**

Run:

```bash
poetry run pytest -q tests/test_auth.py -k "429 or share"
```

Expected: PASS; 5 tentativas em cada rota esgotam o contador compartilhado.

- [ ] **Step 5: Rodar a suíte de auth completa**

Run:

```bash
poetry run pytest -q tests/test_auth.py tests/test_auth_all_routers.py
```

Expected: PASS; login válido continua retornando 200 quando o limite não foi
esgotado.

Regenerar `docs/openapi-stub.json` porque as duas rotas ganharam a resposta
429 (o teste `test_openapi_stub_file_matches_live_spec` compara o arquivo com
`app.openapi()`):

```bash
cd linx_core/services/identity_api
poetry run python -c "
import json
from pathlib import Path
from identity_api.main import app
Path('../../../docs/openapi-stub.json').write_text(
    json.dumps(app.openapi(), indent=2, ensure_ascii=False) + '\n'
)
"
poetry run pytest -q tests/test_openapi.py
```

- [ ] **Step 6: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-79-rate-limiting
git add linx_core/services/identity_api/src/identity_api/routes/auth.py \
  linx_core/services/identity_api/tests/test_auth.py \
  docs/openapi-stub.json
git commit -m "feat(backend): limita login e token a 10 req/min (#79)"
```

---

### Task 5: Provas de proxy confiável e falha aberta do Redis

**Files:**
- Test: `linx_core/services/identity_api/tests/test_rate_limit.py`

**Interfaces:**
- Consumes: `uvicorn.middleware.proxy_headers.ProxyHeadersMiddleware` e
  `slowapi.Limiter` com `swallow_errors=True`.
- Produces: testes que fixam o comportamento de IP real e de indisponibilidade
  do storage.

- [ ] **Step 1: Adicionar o teste de proxy confiável**

Adicionar em `tests/test_rate_limit.py`:

```python
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


async def _client_ip(request: Request) -> PlainTextResponse:
    host = request.client.host if request.client else ""
    return PlainTextResponse(host)


_proxy_app = ProxyHeadersMiddleware(
    Starlette(routes=[Route("/", _client_ip)]),
    trusted_hosts="10.0.0.0/8",
)


def test_trusted_proxy_uses_forwarded_client_ip():
    proxy_client = TestClient(_proxy_app, client=("10.1.2.3", 12345))

    response = proxy_client.get(
        "/", headers={"X-Forwarded-For": "203.0.113.9"}
    )

    assert response.text == "203.0.113.9"


def test_trusted_proxy_uses_rightmost_untrusted_forwarded_ip():
    proxy_client = TestClient(_proxy_app, client=("10.1.2.3", 12345))

    response = proxy_client.get(
        "/", headers={"X-Forwarded-For": "6.6.6.6, 203.0.113.9"}
    )

    assert response.text == "203.0.113.9"


def test_untrusted_peer_ignores_forwarded_ip():
    direct_client = TestClient(
        _proxy_app, client=("203.0.113.50", 12345)
    )

    response = direct_client.get(
        "/", headers={"X-Forwarded-For": "198.51.100.7"}
    )

    assert response.text == "203.0.113.50"
```

- [ ] **Step 2: Adicionar o teste de falha aberta**

Adicionar em `tests/test_rate_limit.py`:

```python
import logging

from fastapi import FastAPI
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from identity_api.rate_limit import IdentityRateLimitMiddleware


def test_storage_failure_is_swallowed(caplog):
    caplog.set_level(logging.ERROR)
    failing_limiter = Limiter(
        key_func=get_remote_address,
        default_limits=["1/minute"],
        storage_uri="redis://127.0.0.1:1/0",
        swallow_errors=True,
    )
    failing_app = FastAPI()
    failing_app.state.limiter = failing_limiter
    failing_app.add_exception_handler(
        RateLimitExceeded, _rate_limit_exceeded_handler
    )
    failing_app.add_middleware(IdentityRateLimitMiddleware)

    @failing_app.get("/ping")
    def ping():
        return {"ok": True}

    response = TestClient(failing_app).get("/ping")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert "Failed to rate limit" in caplog.text
```

- [ ] **Step 3: Rodar os testes**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest -q tests/test_rate_limit.py -k "proxy or storage_failure"
```

Expected: PASS. O peer confiável usa `203.0.113.9`; em multi-hop
`6.6.6.6, 203.0.113.9` prevalece o direito não confiável; o peer não confiável
mantém o IP TCP; o storage quebrado é engolido e a rota responde 200.

- [ ] **Step 4: Rodar a suíte completa novamente**

Run:

```bash
poetry run pytest -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-79-rate-limiting
git add linx_core/services/identity_api/tests/test_rate_limit.py
git commit -m "test(backend): cobre IP atrás de proxy e falha aberta (#79)"
```

---

### Task 6: Redis no Compose e variáveis de ambiente

**Files:**
- Modify: `linx_core/docker-compose.yml`
- Modify: `linx_core/.env.example`

**Interfaces:**
- Consumes: `identity_api` da Task 3/4.
- Produces: serviço `redis` interno saudável; `identity_api` aponta para ele e
  confia nas redes Docker para `X-Forwarded-For`.

- [ ] **Step 1: Adicionar o serviço Redis**

Em `linx_core/docker-compose.yml`, antes de `identity_api`, adicionar:

```yaml
  redis:
    image: redis:7-alpine
    restart: unless-stopped
    # Contadores são efêmeros; sem snapshot/AOF e sem volume.
    command: ["redis-server", "--save", "", "--appendonly", "no"]
    expose:
      - "6379"
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 10s
      timeout: 3s
      retries: 5
      start_period: 5s
```

Não adicionar `ports`: o Redis não deve ser acessível fora da rede Docker.

- [ ] **Step 2: Configurar o identity_api**

No serviço `identity_api`, adicionar ao bloco `environment`:

```yaml
      - RATE_LIMIT_STORAGE_URI=redis://redis:6379/0
      - RATE_LIMIT_DEFAULT=${RATE_LIMIT_DEFAULT:-100/minute}
      - RATE_LIMIT_LOGIN=${RATE_LIMIT_LOGIN:-10/minute}
      # Apenas redes bridge do Docker; não confie em 10/8 ou 192.168/16.
      - FORWARDED_ALLOW_IPS=${FORWARDED_ALLOW_IPS:-172.16.0.0/12}
    ports:
      # Loopback por default para impedir spoof de X-Forwarded-For na LAN.
      - "${IDENTITY_API_BIND_IP:-127.0.0.1}:8000:8000"
```

Adicionar ao `depends_on`:

```yaml
      redis:
        condition: service_healthy
```

- [ ] **Step 3: Documentar as variáveis no .env.example**

Adicionar ao final de `linx_core/.env.example`:

```dotenv
# Rate limiting (#79). Em produção use Redis; memória serve para dev/teste.
# O Compose sobrescreve RATE_LIMIT_STORAGE_URI para redis://redis:6379/0.
RATE_LIMIT_STORAGE_URI=memory://
RATE_LIMIT_DEFAULT=100/minute
RATE_LIMIT_LOGIN=10/minute
# Bind da porta 8000 no host; loopback por default.
IDENTITY_API_BIND_IP=127.0.0.1
# Redes de proxies confiáveis para ler X-Forwarded-For. Nunca use "*".
# O Compose usa 172.16.0.0/12 (redes bridge); ajuste ao CIDR do proxy.
# FORWARDED_ALLOW_IPS=172.16.0.0/12
```

- [ ] **Step 4: Validar a configuração do Compose**

Run:

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-79-rate-limiting
docker compose -f linx_core/docker-compose.yml config -q
```

Expected: sem saída (config válida).

- [ ] **Step 5: Subir o Redis e verificar saúde**

Run:

```bash
docker compose -f linx_core/docker-compose.yml up -d redis
docker compose -f linx_core/docker-compose.yml exec redis redis-cli ping
```

Expected: `PONG`; `docker compose ps redis` mostra `healthy`.

- [ ] **Step 6: Commit**

```bash
git add linx_core/docker-compose.yml linx_core/.env.example
git commit -m "feat(devops): adiciona redis interno para rate limiting (#79)"
```

---

### Task 7: Redis e configuração no Kubernetes

**Files:**
- Create: `infra/kubernetes/base/redis.yaml`
- Modify: `infra/kubernetes/base/linx-config.yaml`
- Modify: `infra/kubernetes/base/identity-api.yaml`
- Modify: `infra/kubernetes/base/kustomization.yaml`

**Interfaces:**
- Consumes: imagem do `identity_api` com o pacote `redis` (Task 1).
- Produces: Redis ClusterIP `redis:6379`; `identity_api` espera o Redis e usa
  storage Redis em produção.

**Pré-requisito:** rebuildar/publicar a imagem `identity-api` com as dependências
da Task 1 antes de aplicar o Deployment; o init container importa `redis`.
Validar com `python -c "import redis"` na imagem. Aplicar Redis/ConfigMap antes
(ou junto) do Deployment e confirmar o rollout.

- [ ] **Step 1: Criar o manifesto do Redis**

Criar `infra/kubernetes/base/redis.yaml`:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: redis
  namespace: linx
spec:
  replicas: 1
  selector:
    matchLabels:
      app: redis
  template:
    metadata:
      labels:
        app: redis
    spec:
      containers:
        - name: redis
          image: redis:7-alpine
          imagePullPolicy: IfNotPresent
          args: ["redis-server", "--save", "", "--appendonly", "no"]
          ports:
            - name: redis
              containerPort: 6379
          readinessProbe:
            exec:
              command: ["redis-cli", "ping"]
            initialDelaySeconds: 3
            periodSeconds: 5
          livenessProbe:
            exec:
              command: ["redis-cli", "ping"]
            initialDelaySeconds: 10
            periodSeconds: 10
---
apiVersion: v1
kind: Service
metadata:
  name: redis
  namespace: linx
spec:
  selector:
    app: redis
  ports:
    - name: redis
      port: 6379
      targetPort: redis
```

- [ ] **Step 2: Apontar o ConfigMap para o Redis**

Em `infra/kubernetes/base/linx-config.yaml`, adicionar:

```yaml
  RATE_LIMIT_STORAGE_URI: "redis://redis.linx.svc.cluster.local:6379/0"
  RATE_LIMIT_DEFAULT: "100/minute"
  RATE_LIMIT_LOGIN: "10/minute"
  # Pod network do k3s. Ajuste ao CIDR real do ingress/proxy; nunca use "*".
  FORWARDED_ALLOW_IPS: "10.42.0.0/16"
```

- [ ] **Step 3: Adicionar o init container de espera**

Em `infra/kubernetes/base/identity-api.yaml`, dentro de `initContainers`,
depois do `wait-for-db`:

```yaml
        - name: wait-for-redis
          image: includeluisferreira/identity-api:dev
          imagePullPolicy: Always
          command:
            - python
            - -c
            - |
              import os
              import time
              import redis
              url = os.environ["RATE_LIMIT_STORAGE_URI"]
              deadline = time.time() + 30
              client = redis.from_url(
                  url, socket_connect_timeout=1, socket_timeout=1
              )
              try:
                  while time.time() < deadline:
                      try:
                          client.ping()
                          break
                      except Exception:
                          time.sleep(1)
                  else:
                      raise SystemExit("redis not ready")
              finally:
                  client.close()
          envFrom:
            - configMapRef:
                name: linx-config
```

- [ ] **Step 4: Incluir o Redis no kustomization**

Em `infra/kubernetes/base/kustomization.yaml`, adicionar `redis.yaml` após
`postgres.yaml`:

```yaml
  - redis.yaml
```

- [ ] **Step 5: Validar a renderização**

Run:

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-79-rate-limiting
kubectl kustomize infra/kubernetes/base >/dev/null
```

Expected: sem erro; o output contém `kind: Deployment` com `name: redis`.

- [ ] **Step 6: Commit**

```bash
git add infra/kubernetes/base/redis.yaml \
  infra/kubernetes/base/linx-config.yaml \
  infra/kubernetes/base/identity-api.yaml \
  infra/kubernetes/base/kustomization.yaml
git commit -m "feat(devops): redis e rate limiting no kubernetes (#79)"
```

---

### Task 8: Documentação e runbook

**Files:**
- Modify: `linx_core/README.md`
- Modify: `infra/kubernetes/README.md`

**Interfaces:**
- Consumes: comportamento das Tasks 2–7.
- Produces: instruções de configuração, verificação do 429 e resolução de
  problemas.

- [ ] **Step 1: Documentar no README do linx_core**

Adicionar uma seção após a descrição do `identity_api`:

```markdown
### Rate limiting (#79)

O `identity_api` aplica `100/minute` por IP em todas as rotas HTTP e
`10/minute` compartilhado entre `POST /api/v1/auth/login` e
`POST /api/v1/auth/token`. O `/health` é isento para não afetar probes.

- `RATE_LIMIT_STORAGE_URI`: `memory://` em dev/teste; Redis no Compose e no
  K8s. Em produção, só `redis://`/`rediss://` são aceitos no startup.
- `RATE_LIMIT_DEFAULT` e `RATE_LIMIT_LOGIN`: limites no formato do `limits`;
  valor inválido falha o startup.
- `IDENTITY_API_BIND_IP`: bind da porta 8000 no host (default `127.0.0.1`);
  só altere se um proxy realmente precisar da porta pelo host.
- `FORWARDED_ALLOW_IPS`: rede do proxy; no Compose o default é
  `172.16.0.0/12`. Nunca `*`.

Verificação rápida:

```bash
for i in $(seq 1 11); do
  curl -s -o /dev/null -w '%{http_code}\n' \
    -X POST http://localhost:8000/api/v1/auth/login \
    -H 'Content-Type: application/json' \
    -d '{"email":"naoexiste@example.com","password":"errada"}'
done
# dez 401 e o 11º 429
```
```

- [ ] **Step 2: Documentar no README do Kubernetes**

Adicionar uma seção `## Redis e rate limiting (#79)` com:

- Redis é Deployment/Service interno (`redis.linx.svc.cluster.local:6379`),
  sem persistência e sem NodePort.
- `linx-config` define `RATE_LIMIT_STORAGE_URI`, `RATE_LIMIT_DEFAULT`,
  `RATE_LIMIT_LOGIN` e `FORWARDED_ALLOW_IPS`.
- Rebuild/push da imagem `identity-api` antes do apply, validando
  `python -c "import redis"`.
- Aplicar Redis/ConfigMap antes (ou junto) do Deployment; confirmar o rollout.
- O init container `wait-for-redis` bloqueia o `identity_api` até o `PING`,
  com timeouts de 1s e `close()` no `finally`.
- Verificação:

```bash
kubectl -n linx exec deploy/redis -- redis-cli ping   # PONG
kubectl -n linx rollout status deploy/identity-api
kubectl -n linx exec deploy/redis -- redis-cli --scan --pattern '*identity_api*'
# chaves reais: LIMITS:LIMITER/identity_api/...
```

- [ ] **Step 3: Verificar as inserções**

Run:

```bash
grep -n "Rate limiting (#79)" linx_core/README.md
grep -n "Redis e rate limiting" infra/kubernetes/README.md
```

Expected: as duas linhas aparecem.

- [ ] **Step 4: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-79-rate-limiting
git add linx_core/README.md infra/kubernetes/README.md
git commit -m "docs(backend): documenta rate limiting e Redis (#79)"
```

---

### Task 9: Validação final

**Files:** nenhum (apenas verificação).

- [ ] **Step 1: Rodar a suíte completa do identity_api**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest -q
```

Expected: PASS. Se o Postgres local não estiver disponível, suba o `db` do
Compose e registre a falha de infraestrutura separadamente.

- [ ] **Step 2: Rodar linters e typecheck**

Run:

```bash
poetry run black --check src tests
poetry run isort --check-only src tests
poetry run flake8 src tests
poetry run mypy src tests
```

Expected: todos exit 0.

- [ ] **Step 3: Validar Compose e Kubernetes**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-79-rate-limiting
docker compose -f linx_core/docker-compose.yml config -q
kubectl kustomize infra/kubernetes/base >/dev/null
```

Expected: sem saída/erro.

- [ ] **Step 4: Confirmar que não há segredos/certificados no diff**

Run:

```bash
git grep -nE 'BEGIN (RSA )?PRIVATE KEY' -- ':!docs/**' || true
git status --short
git diff --stat origin/develop..HEAD
```

Expected: nenhuma chave privada; apenas arquivos das Tasks 1–8.

- [ ] **Step 5: Verificação manual com a stack no ar (opcional)**

```bash
docker compose -f linx_core/docker-compose.yml up -d db redis identity_api
for i in $(seq 1 11); do
  curl -s -o /dev/null -w '%{http_code}\n' \
    -X POST http://localhost:8000/api/v1/auth/login \
    -H 'Content-Type: application/json' \
    -d '{"email":"naoexiste@example.com","password":"errada"}'
done
```

Expected: dez `401` e o 11º `429`; `curl -sI http://localhost:8000/health`
continua `200`.

- [ ] **Step 6: Preparar o PR (somente com autorização explícita)**

```bash
git push -u origin feat/79-rate-limiting
gh pr create --base develop \
  --title "feat(backend): rate limiting com slowapi e Redis (#79)" \
  --body "Closes #79"
```

Expected: PR criada; não fazer merge automático.

---

## Self-Review

**1. Cobertura da spec:**
- Limite global 100/min → Task 3.
- Login/token 10/min compartilhado → Task 4.
- Redis compartilhado → Tasks 6 e 7.
- IP real atrás de proxy → Task 5 + config das Tasks 6/7.
- `/health` isento → Task 3.
- Produção recusa memória → Task 2.
- Falha aberta → Task 5.
- Documentação/runbook → Task 8.
- Validação final → Task 9.

**2. Placeholders:** nenhum `TBD`/`TODO`; todos os valores e nomes de campos
estão definidos.

**3. Consistência de nomes:**
- `rate_limit_storage_uri`, `rate_limit_default`, `rate_limit_login` usados
  iguais em config, limiter, Compose e K8s.
- `auth_login` é o mesmo `scope` em `/login` e `/token`.
- `identity_api.rate_limit.limiter` é o único import usado por `main.py` e
  `routes/auth.py`.
- Redis usa `redis://redis:6379/0` no Compose e
  `redis://redis.linx.svc.cluster.local:6379/0` no K8s.

**4. Review Focus coberto:** proxy (Task 5), Redis fora do ar (Task 5), duas
réplicas (verificação de deploy Tasks 6/7), probes (Task 3), contador
compartilhado (Task 4).

**5. Proporção:** o plano fixa interfaces, testes e decisões de deploy; não
transcreve o corpo dos endpoints nem do middleware.
