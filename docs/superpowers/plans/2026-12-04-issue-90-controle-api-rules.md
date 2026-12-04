# Issue #90 — `controle_api` + `POST /api/v1/rules` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Criar o serviço `controle_api` com `POST /api/v1/rules`, persistência no PostgreSQL global, replicação gRPC `SyncRule` com retry durável, autenticação JWT sem tabelas de usuário e roteamento de borda que preserva `/api/v1/...`.

**Architecture:** Novo microserviço FastAPI `linx_core/services/controle_api/` com pacote, config, migrations e testes próprios. A regra é persistida na tabela `rule`; uma tentativa imediata de `SyncRule` e um loop de retry no lifespan reenviam regras `pending`. O JWT é validado por uma função pura no `linx_shared` usando apenas a chave pública. Um gateway nginx no `linx_core` publica `8000` e roteia `/api/v1/auth` para o `identity_api`, `/api/v1/rules` para o `controle_api` e o restante para o `identity_api`; o frontend passa a usar `BACKEND_URL=http://gateway:8000`.

**Tech Stack:** Python 3.12, FastAPI 0.141.x, SQLAlchemy 2.x, psycopg 3, Alembic, grpcio 1.x, PyJWT, nginx 1.27, Docker Compose, pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-issue-90-controle-api-rules-design.md`

## Global Constraints

- Branch: `feat/90-controle-api-rules`, criada a partir de `origin/develop` atualizado.
- Working tree compartilhado: `git add` sempre explícito, arquivo por arquivo; nunca `git add .`, `git add -A` ou `git commit -a`.
- Proibidos: `git clean`, `git reset --hard`, `git restore .`, `git stash` e `push --force` fora da própria PR.
- Python `>=3.12,<4.0`; FastAPI `>=0.141.1,<0.142.0`; SQLAlchemy `>=2.0.52,<3.0.0`; psycopg `>=3.3.4,<4.0.0`; Alembic `>=1.19.1,<2.0.0`; grpcio `>=1.84,<2.0.0`; PyJWT `>=2.10.1,<3.0.0`.
- Nome canônico do serviço: `controle_api` (pacote `controle_api`; diretório `linx_core/services/controle_api/`).
- URL externa imutável: o browser continua chamando `/api/v1/...` no mesmo host; o gateway publica `${GATEWAY_BIND_IP:-127.0.0.1}:8000`.
- Anti-corruption layer: `controle_api` não importa nem consulta `linx_shared.models.user`/`tenant_user`; só valida o JWT.
- `rule` tem FK para `tenant.id` e `application.id`; a migration do `controle_api` roda depois da cadeia do `identity_api` (retry no entrypoint e ordem explícita no CI).
- Sem receptor `SyncRule` no tenant nesta issue (#98). Testes usam servidor gRPC fake; E2E real é pendência documentada.
- Toda tarefa termina com testes/lint verdes e um commit Conventional Commits em português com `(#90)`.
- **Diretório dos comandos:** rodar da raiz do repositório. `poetry -C <pkg>` aponta para o pacote e executa o comando com o diretório do pacote como cwd; por isso paths como `tests/` e `alembic.ini` são relativos ao pacote. Exceção: no YAML do CI o `working-directory` já é `linx_core`, então os comandos de lá usam `-C services/...`.
- Lint por pacote (da raiz do repositório):
  - `poetry -C linx_core/shared run black --check src tests`
  - `poetry -C linx_core/shared run isort --check-only src tests`
  - `poetry -C linx_core/shared run flake8 src tests`
  - `poetry -C linx_core/shared run mypy src tests`
  - o mesmo com `-C linx_core/services/controle_api` para o serviço novo.
- Banco de teste local (se necessário): `docker run --rm -d --name linx90-db -e POSTGRES_USER=linx -e POSTGRES_PASSWORD=ci-db-pass -e POSTGRES_DB=linx -p 55432:5432 postgres:15-alpine`; usar `DATABASE_URL=postgresql+psycopg://linx:ci-db-pass@localhost:55432/linx`. Remover com `docker rm -f linx90-db` ao final.

## Review Focus

1. **JWT hostile input:** token com `alg=none`, assinatura HS256, expirado, `type != access` ou sem `sub` deve retornar `401`; nenhuma consulta às tabelas de usuário pode acontecer.
2. **`SyncRule` rejeitado ou inalcançável:** `Ack.ok=false` e erro de transporte devem manter a regra persistida com erro/tentativa e retry — nunca marcar `synced` silenciosamente.
3. **Janela de crash após o insert:** regra `pending` com `next_sync_attempt_at=NULL` deve ser elegível pelo loop de retry.
4. **Aplicação/tenant inválidos:** aplicação inexistente retorna `404`; `tenant_id` divergente retorna `422`; nenhuma regra órfã é criada.
5. **Roteamento por path:** `/api/v1/auth/...` e `/api/v1/rules` devem chegar a serviços distintos através do gateway, inclusive vindo do browser; prefixos parecidos não podem trocar de upstream.

---

### Task 0: Branch, spec e plano

**Files:**
- Create: `docs/superpowers/specs/2026-12-04-issue-90-controle-api-rules-design.md`
- Create: `docs/superpowers/plans/2026-12-04-issue-90-controle-api-rules.md`

**Interfaces:**
- Consumes: design aprovado em 2026-12-04.
- Produces: branch `feat/90-controle-api-rules` com spec e plano versionados.

- [ ] **Step 1: Confirmar que a branch nasceu de `origin/develop` atualizado**

Run:
```bash
git fetch origin
git merge-base HEAD origin/develop
git rev-parse origin/develop
git status --short
```
Expected: os dois hashes são iguais; o único untracked é a spec/plano desta task.

- [ ] **Step 2: Commitar spec e plano**

```bash
git add docs/superpowers/specs/2026-12-04-issue-90-controle-api-rules-design.md docs/superpowers/plans/2026-12-04-issue-90-controle-api-rules.md
git commit -m "docs(superpowers): registra spec e plano do controle_api (#90)"
```

- [ ] **Step 3: Confirmar o commit**

Run: `git show --stat --oneline HEAD`
Expected: apenas os dois arquivos de documentação.

---

### Task 1: Validação JWT compartilhada

**Files:**
- Modify: `linx_core/shared/pyproject.toml`
- Modify: `linx_core/shared/poetry.lock` (gerado por `poetry lock`)
- Create: `linx_core/shared/src/linx_shared/auth.py`
- Test: `linx_core/shared/tests/test_auth.py`

**Interfaces:**
- Consumes: nada de tasks anteriores.
- Produces:
  - `linx_shared.auth.JWT_ALGORITHM: str = "RS256"`
  - `linx_shared.auth.ACCESS_TOKEN_TYPE: str = "access"`
  - `linx_shared.auth.InvalidAccessToken(ValueError)`
  - `linx_shared.auth.decode_access_token(token: str, public_key: str) -> dict[str, Any]`

- [ ] **Step 1: Adicionar a dependência `pyjwt[crypto]`**

Em `linx_core/shared/pyproject.toml`, adicionar em `dependencies`:
```toml
    "pyjwt[crypto] (>=2.10.1,<3.0.0)",
```
Depois:
```bash
poetry -C linx_core/shared lock
```
Expected: `shared/poetry.lock` atualizado sem erro.

- [ ] **Step 2: Escrever os testes que falham**

Em `linx_core/shared/tests/test_auth.py`:
```python
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from linx_shared.auth import (
    JWT_ALGORITHM,
    InvalidAccessToken,
    decode_access_token,
)


def _key_pair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


def _token(private_pem: str, **overrides):
    now = datetime.now(timezone.utc)
    claims = {
        "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
    }
    claims.update(overrides)
    return jwt.encode(claims, private_pem, algorithm=JWT_ALGORITHM)


def test_decode_access_token_returns_claims():
    private_pem, public_pem = _key_pair()
    claims = decode_access_token(_token(private_pem), public_pem)
    assert claims["type"] == "access"
    assert claims["sub"].startswith("3f1b6d3a")


def test_decode_rejects_expired_token():
    private_pem, public_pem = _key_pair()
    token = _token(private_pem, exp=1)
    with pytest.raises(InvalidAccessToken):
        decode_access_token(token, public_pem)


def test_decode_rejects_wrong_type():
    private_pem, public_pem = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token(_token(private_pem, type="refresh"), public_pem)


def test_decode_rejects_missing_sub():
    private_pem, public_pem = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token(_token(private_pem, sub=None), public_pem)


def test_decode_rejects_wrong_key():
    private_pem, _ = _key_pair()
    _, other_public = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token(_token(private_pem), other_public)


def test_decode_rejects_hs256_algorithm_confusion():
    _, public_pem = _key_pair()
    token = jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "type": "access",
            "exp": int(datetime.now(timezone.utc).timestamp()) + 60,
        },
        "not-the-rsa-key",
        algorithm="HS256",
    )
    with pytest.raises(InvalidAccessToken):
        decode_access_token(token, public_pem)


def test_decode_rejects_alg_none():
    _, public_pem = _key_pair()
    token = jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "type": "access",
            "exp": int(datetime.now(timezone.utc).timestamp()) + 60,
        },
        key=None,
        algorithm="none",
    )
    with pytest.raises(InvalidAccessToken):
        decode_access_token(token, public_pem)


def test_decode_rejects_missing_exp():
    private_pem, public_pem = _key_pair()
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "type": "access",
            "iat": int(now.timestamp()),
        },
        private_pem,
        algorithm=JWT_ALGORITHM,
    )
    with pytest.raises(InvalidAccessToken):
        decode_access_token(token, public_pem)


def test_decode_rejects_malformed_token():
    _, public_pem = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token("not-a-jwt", public_pem)
```

- [ ] **Step 3: Rodar e ver falhar**

Run:
```bash
poetry -C linx_core/shared run pytest tests/test_auth.py -v
```
Expected: FAIL com `ModuleNotFoundError: No module named 'linx_shared.auth'`.

- [ ] **Step 4: Implementar `linx_shared/auth.py`**

```python
from typing import Any

import jwt

JWT_ALGORITHM = "RS256"
ACCESS_TOKEN_TYPE = "access"
REQUIRED_CLAIMS = ("exp", "sub", "type")


class InvalidAccessToken(ValueError):
    """Token ausente, inválido, expirado ou de tipo errado."""


def decode_access_token(token: str, public_key: str) -> dict[str, Any]:
    """Valida um access JWT RS256 e devolve as claims.

    Não consulta banco nem tabelas de usuário: a identidade é só o token.
    """
    try:
        claims = jwt.decode(
            token,
            public_key,
            algorithms=[JWT_ALGORITHM],
            options={"require": list(REQUIRED_CLAIMS)},
        )
    except jwt.PyJWTError as exc:
        raise InvalidAccessToken("invalid access token") from exc

    if claims.get("type") != ACCESS_TOKEN_TYPE:
        raise InvalidAccessToken("token is not an access token")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise InvalidAccessToken("token subject is missing")
    return claims
```

- [ ] **Step 5: Rodar os testes e o lint**

Run:
```bash
poetry -C linx_core/shared run pytest tests/test_auth.py -v
poetry -C linx_core/shared run black --check src tests
poetry -C linx_core/shared run isort --check-only src tests
poetry -C linx_core/shared run flake8 src tests
poetry -C linx_core/shared run mypy src tests
```
Expected: testes PASS; lint sem erros.

- [ ] **Step 6: Commit**

```bash
git add linx_core/shared/pyproject.toml linx_core/shared/poetry.lock linx_core/shared/src/linx_shared/auth.py linx_core/shared/tests/test_auth.py
git commit -m "feat(shared): valida access JWT RS256 no linx_shared (#90)"
```

---

### Task 2: Scaffold do `controle_api` com config, auth e health

**Files:**
- Create: `linx_core/services/controle_api/pyproject.toml`
- Create: `linx_core/services/controle_api/poetry.lock` (gerado)
- Create: `linx_core/services/controle_api/Dockerfile`
- Create: `linx_core/services/controle_api/docker-entrypoint.sh`
- Create: `linx_core/services/controle_api/src/controle_api/__init__.py`
- Create: `linx_core/services/controle_api/src/controle_api/config.py`
- Create: `linx_core/services/controle_api/src/controle_api/auth.py`
- Create: `linx_core/services/controle_api/src/controle_api/main.py`
- Test: `linx_core/services/controle_api/tests/conftest.py`
- Test: `linx_core/services/controle_api/tests/test_health.py`
- Test: `linx_core/services/controle_api/tests/test_auth.py`

**Interfaces:**
- Consumes: `linx_shared.auth.decode_access_token` da Task 1.
- Produces:
  - `controle_api.config.settings` (`ControleSettings`)
  - `controle_api.auth.bearer_scheme`
  - `controle_api.auth.require_access_token(credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)) -> dict[str, Any]`
  - `controle_api.main.create_app() -> FastAPI`
  - `controle_api.main.app`

- [ ] **Step 1: Criar o `pyproject.toml` do serviço**

Copiar o padrão de `linx_core/services/identity_api/pyproject.toml`, ajustando:
```toml
[project]
name = "controle-api"
description = "Serviço de plano de controle do SaaS (regras e provisionamento)."

[tool.poetry]
packages = [{include="controle_api", from="src"}]

[tool.poetry.dependencies]
linx-shared = { path = "../../shared", develop = true }
fastapi = ">=0.141.1,<0.142.0"
uvicorn = { version = ">=0.52.4,<0.53.0", extras = ["standard"] }
sqlalchemy = ">=2.0.52,<3.0.0"
psycopg = { version = ">=3.3.4,<4.0.0", extras = ["binary"] }
alembic = ">=1.19.1,<2.0.0"
grpcio = ">=1.84.0,<2.0.0"
pydantic = ">=2.13.5,<3.0.0"
```
Manter o mesmo bloco de dev dependencies, `black`/`isort`/`mypy`/`flake8`/`taskipy` do `identity_api`, com `line-length = 79`, e adicionar `httpx = ">=0.28.0,<1.0.0"` ao grupo `dev` (necessário para `fastapi.testclient.TestClient`).

Run:
```bash
poetry -C linx_core/services/controle_api lock
poetry -C linx_core/services/controle_api install
```
Expected: `.venv` criado e lock gerado.

- [ ] **Step 2: Escrever os testes de config, auth e health**

`tests/conftest.py` deve definir as envs **antes** de importar `controle_api`:
```python
import os
from collections.abc import Generator

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def _generate_jwt_keys() -> tuple[str, str]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


JWT_PRIVATE_KEY, JWT_PUBLIC_KEY = _generate_jwt_keys()
os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://linx:ci-db-pass@localhost:55432/linx"
)
os.environ["JWT_PUBLIC_KEY"] = JWT_PUBLIC_KEY
os.environ["RULE_SYNC_WORKER_ENABLED"] = "false"


@pytest.fixture
def db_session() -> Generator[object, None, None]:
    from linx_shared.db.base import engine, get_db
    from sqlalchemy.orm import Session

    from controle_api.main import app

    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")

    def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    yield session
    app.dependency_overrides.pop(get_db, None)
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def jwt_private_key() -> str:
    return JWT_PRIVATE_KEY


@pytest.fixture
def access_token(jwt_private_key: str) -> str:
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "email": "operador@example.com",
            "is_admin": False,
            "type": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )


@pytest.fixture
def auth_headers(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}
```

`tests/test_auth.py`:
```python
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import HTTPException

from controle_api.auth import require_access_token


def _request(token: str):
    from fastapi.security import HTTPAuthorizationCredentials

    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def test_valid_access_token_returns_claims(jwt_private_key):
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "type": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )
    assert require_access_token(_request(token))["type"] == "access"


def test_missing_credentials_returns_401():
    with pytest.raises(HTTPException) as exc:
        require_access_token(None)
    assert exc.value.status_code == 401


def test_invalid_token_returns_401():
    with pytest.raises(HTTPException) as exc:
        require_access_token(_request("not-a-jwt"))
    assert exc.value.status_code == 401
```

`tests/test_health.py`:
```python
from fastapi.testclient import TestClient

from controle_api.main import app


def test_health_checks_database(db_session):
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": True}
```

- [ ] **Step 3: Rodar e ver falhar**

Run:
```bash
poetry -C linx_core/services/controle_api run pytest tests/test_auth.py tests/test_health.py -v
```
Expected: FAIL com `ModuleNotFoundError`/`ImportError` dos módulos do serviço.

- [ ] **Step 4: Implementar config, auth e main**

`config.py`:
```python
from typing import Literal

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from linx_shared.core.config import Settings, require_connection_string, require_secret
from pydantic import Field, field_validator


class ControleSettings(Settings):
    environment: Literal["development", "staging", "production"] = "development"
    jwt_public_key: str = Field(default="", repr=False)
    tenant_agent_grpc_target: str = ""
    tenant_agent_grpc_port: int = 50053
    tenant_agent_grpc_timeout_seconds: float = 5.0
    tenant_agent_service_token: str = Field(default="", repr=False)
    rule_sync_worker_enabled: bool = True
    rule_sync_interval_seconds: float = 30.0
    rule_sync_max_attempts: int = 5
    rule_sync_backoff_seconds: float = 10.0
    rule_sync_backoff_max_seconds: float = 3600.0

    @field_validator("environment", mode="before")
    @classmethod
    def _normalize_environment(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"development", "staging", "production"}:
            raise ValueError("ENVIRONMENT must be development, staging or production.")
        return normalized

    @field_validator("jwt_public_key")
    @classmethod
    def _validate_jwt_public_key(cls, value: str) -> str:
        normalized = value.replace("\\n", "\n").strip()
        normalized = require_secret("JWT_PUBLIC_KEY", normalized)
        try:
            key = serialization.load_pem_public_key(normalized.encode("utf-8"))
        except (TypeError, ValueError) as exc:
            raise ValueError("JWT_PUBLIC_KEY must be a valid PEM public key.") from exc
        if not isinstance(key, rsa.RSAPublicKey):
            raise ValueError("JWT_PUBLIC_KEY must be an RSA public key.")
        if key.key_size < 2048:
            raise ValueError("JWT_PUBLIC_KEY must be at least 2048 bits.")
        return normalized

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        return require_connection_string("DATABASE_URL", value, ("linx:linx",))

    @field_validator(
        "rule_sync_interval_seconds",
        "tenant_agent_grpc_timeout_seconds",
        "rule_sync_backoff_seconds",
        "rule_sync_backoff_max_seconds",
    )
    @classmethod
    def _validate_positive_float(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("value must be greater than zero")
        return value

    @field_validator("rule_sync_max_attempts", "tenant_agent_grpc_port")
    @classmethod
    def _validate_positive_int(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("value must be greater than zero")
        return value


settings = ControleSettings()
```

`auth.py`:
```python
from typing import Any

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from linx_shared.auth import InvalidAccessToken, decode_access_token

from controle_api.config import settings

AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}
bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers=AUTH_HEADERS,
    )


def require_access_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, Any]:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()
    try:
        return decode_access_token(credentials.credentials, settings.jwt_public_key)
    except InvalidAccessToken as exc:
        raise _unauthorized() from exc
```

`main.py` (sem o router ainda; ele entra na Task 5):
```python
from fastapi import Depends, FastAPI, Response, status
from linx_shared.db.base import get_db
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from controle_api.config import settings


def create_app() -> FastAPI:
    expose_docs = settings.environment != "production"
    application = FastAPI(
        title="LINX Control Plane API",
        docs_url="/docs" if expose_docs else None,
        redoc_url="/redoc" if expose_docs else None,
        openapi_url="/openapi.json" if expose_docs else None,
    )

    @application.get("/health")
    def health(response: Response, db: Session = Depends(get_db)) -> dict:
        try:
            db.execute(text("SELECT 1"))
            db_ok = True
        except SQLAlchemyError:
            db_ok = False
        if not db_ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "ok" if db_ok else "degraded", "db": db_ok}

    return application


app = create_app()
```

`docker-entrypoint.sh` (por enquanto só sobe o uvicorn; a migration entra na Task 3):
```sh
#! /bin/sh
set -e
echo "Starting uvicorn..."
exec python -m uvicorn controle_api.main:app --host 0.0.0.0 --port 8000
```

`Dockerfile`: copiar o padrão do `identity_api`, trocando os paths para
`services/controle_api`, expondo `8000` e usando o entrypoint local.

- [ ] **Step 5: Rodar testes e lint**

Run:
```bash
poetry -C linx_core/services/controle_api run pytest tests/test_auth.py tests/test_health.py -v
poetry -C linx_core/services/controle_api run black --check src tests
poetry -C linx_core/services/controle_api run isort --check-only src tests
poetry -C linx_core/services/controle_api run flake8 src tests
poetry -C linx_core/services/controle_api run mypy src tests
```
Expected: PASS e lint limpo. O teste de health exige o Postgres local/CI.

- [ ] **Step 6: Commit**

```bash
git add linx_core/services/controle_api/pyproject.toml linx_core/services/controle_api/poetry.lock linx_core/services/controle_api/Dockerfile linx_core/services/controle_api/docker-entrypoint.sh linx_core/services/controle_api/src/controle_api/__init__.py linx_core/services/controle_api/src/controle_api/config.py linx_core/services/controle_api/src/controle_api/auth.py linx_core/services/controle_api/src/controle_api/main.py linx_core/services/controle_api/tests/conftest.py linx_core/services/controle_api/tests/test_health.py linx_core/services/controle_api/tests/test_auth.py
git commit -m "feat(controle_api): cria serviço com config, auth e healthcheck (#90)"
```

---

### Task 3: Modelo `Rule`, schemas e migration própria

**Files:**
- Create: `linx_core/services/controle_api/src/controle_api/models.py`
- Create: `linx_core/services/controle_api/src/controle_api/schemas.py`
- Create: `linx_core/services/controle_api/alembic.ini`
- Create: `linx_core/services/controle_api/migrations/env.py`
- Create: `linx_core/services/controle_api/migrations/script.py.mako`
- Create: `linx_core/services/controle_api/migrations/README`
- Create: `linx_core/services/controle_api/migrations/versions/0001_create_rule_table.py`
- Modify: `linx_core/services/controle_api/docker-entrypoint.sh`
- Modify: `.gitignore`
- Test: `linx_core/services/controle_api/tests/test_schemas.py`
- Test: `linx_core/services/controle_api/tests/test_rule_model.py`

**Interfaces:**
- Consumes: `linx_shared.db.base_class.Base`, `linx_shared.models.tenant.Tenant`, `linx_shared.models.application.Application`.
- Produces:
  - `controle_api.models.Rule` com colunas `id`, `tenant_id`, `application_id`, `sensor_field`, `operator`, `threshold`, `action_type`, `sync_status`, `sync_attempts`, `last_sync_error`, `next_sync_attempt_at`, `synced_at`, `created_at`, `updated_at`.
  - `controle_api.schemas.RuleCreate` e `controle_api.schemas.RuleResponse`.
  - Cadeia Alembic com `version_table="alembic_version_controle_api"`.

- [ ] **Step 1: Escrever os testes de schema e modelo**

`tests/test_schemas.py`:
```python
import math
from uuid import uuid4

import pytest
from pydantic import ValidationError

from controle_api.schemas import RuleCreate


def test_rule_create_accepts_valid_payload():
    payload = RuleCreate(
        application_id=uuid4(),
        sensor_field=" temperatura ",
        operator=">",
        threshold=40.0,
        action_type="downlink",
    )
    assert payload.sensor_field == "temperatura"
    assert payload.tenant_id is None


@pytest.mark.parametrize("operator", [">", "<", "==", "!="])
def test_rule_create_accepts_all_operators(operator):
    assert RuleCreate(
        application_id=uuid4(),
        sensor_field="temp",
        operator=operator,
        threshold=1,
        action_type="telegram",
    ).operator == operator


@pytest.mark.parametrize("action", ["downlink", "telegram", "email"])
def test_rule_create_accepts_all_actions(action):
    assert RuleCreate(
        application_id=uuid4(),
        sensor_field="temp",
        operator=">",
        threshold=1,
        action_type=action,
    ).action_type == action


def test_rule_create_rejects_invalid_operator():
    with pytest.raises(ValidationError):
        RuleCreate(
            application_id=uuid4(),
            sensor_field="temp",
            operator=">=",
            threshold=1,
            action_type="downlink",
        )


def test_rule_create_rejects_blank_sensor_field():
    with pytest.raises(ValidationError):
        RuleCreate(
            application_id=uuid4(),
            sensor_field="   ",
            operator=">",
            threshold=1,
            action_type="downlink",
        )


def test_rule_create_rejects_non_finite_threshold():
    with pytest.raises(ValidationError):
        RuleCreate(
            application_id=uuid4(),
            sensor_field="temp",
            operator=">",
            threshold=math.nan,
            action_type="downlink",
        )
```

`tests/test_rule_model.py`:
```python
from uuid import uuid4

from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from controle_api.models import Rule


def test_rule_defaults(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.flush()

    rule = Rule(
        tenant_id=tenant.id,
        application_id=application.id,
        sensor_field="temperatura",
        operator=">",
        threshold=40.0,
        action_type="downlink",
    )
    db_session.add(rule)
    db_session.commit()
    db_session.refresh(rule)

    assert rule.sync_status == "pending"
    assert rule.sync_attempts == 0
    assert rule.next_sync_attempt_at is None
    assert rule.id is not None
```

- [ ] **Step 2: Rodar e ver falhar**

Run:
```bash
poetry -C linx_core/services/controle_api run pytest tests/test_schemas.py tests/test_rule_model.py -v
```
Expected: FAIL com `ModuleNotFoundError` de `controle_api.schemas`/`models` e tabela `rule` inexistente.

- [ ] **Step 3: Implementar `models.py` e `schemas.py`**

`models.py`:
```python
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

import linx_shared.models  # noqa: F401  # registra Tenant/Application no metadata
from linx_shared.db.base_class import Base

RULE_OPERATORS = (">", "<", "==", "!=")
RULE_ACTION_TYPES = ("downlink", "telegram", "email")
RULE_SYNC_STATUSES = ("pending", "synced", "failed")


class Rule(Base):
    __tablename__ = "rule"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant.id", ondelete="CASCADE"),
        nullable=False,
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        nullable=False,
    )
    sensor_field: Mapped[str] = mapped_column(String(100), nullable=False)
    operator: Mapped[str] = mapped_column(String(2), nullable=False)
    threshold: Mapped[float] = mapped_column(Float, nullable=False)
    action_type: Mapped[str] = mapped_column(String(20), nullable=False)
    sync_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    sync_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_sync_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_sync_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        CheckConstraint(
            "operator IN ('>', '<', '==', '!=')",
            name="ck_rule_operator",
        ),
        CheckConstraint(
            "action_type IN ('downlink', 'telegram', 'email')",
            name="ck_rule_action_type",
        ),
        CheckConstraint(
            "sync_status IN ('pending', 'synced', 'failed')",
            name="ck_rule_sync_status",
        ),
    )
```

`schemas.py`:
```python
import math
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from linx_shared.core.uuid4 import UUID4


class RuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID4 | None = None
    application_id: UUID4
    sensor_field: str = Field(min_length=1, max_length=100)
    operator: Literal[">", "<", "==", "!="]
    threshold: float
    action_type: Literal["downlink", "telegram", "email"]

    @field_validator("sensor_field")
    @classmethod
    def _strip_sensor_field(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("sensor_field must not be blank")
        return cleaned

    @field_validator("threshold")
    @classmethod
    def _finite_threshold(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("threshold must be finite")
        return value


class RuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    tenant_id: UUID4
    application_id: UUID4
    sensor_field: str
    operator: str
    threshold: float
    action_type: str
    sync_status: str
    sync_attempts: int
    synced_at: datetime | None
    created_at: datetime
    updated_at: datetime
```

- [ ] **Step 4: Criar a configuração Alembic e a migration**

`alembic.ini`:
```ini
[alembic]
script_location = %(here)s/migrations
prepend_sys_path = %(here)s/src
sqlalchemy.url =

[loggers]
keys = root,sqlalchemy,alembic

[handlers]
keys = console

[formatters]
keys = generic

[logger_root]
level = WARNING
handlers = console
qualname =

[logger_sqlalchemy]
level = WARNING
handlers =
qualname = sqlalchemy.engine

[logger_alembic]
level = INFO
handlers =
qualname = alembic

[handler_console]
class = StreamHandler
args = (sys.stderr,)
level = NOTSET
formatter = generic

[formatter_generic]
format = %(levelname)-5.5s [%(name)s] %(message)s
datefmt = %H:%M:%S
```

`migrations/env.py` deve ser uma cópia adaptada de
`linx_core/services/identity_api/migrations/env.py`, com:
```python
import controle_api.models  # noqa: F401
import linx_shared.models  # noqa: F401
from alembic import context
from linx_shared.core.config import settings
from linx_shared.db.base_class import Base
from linx_shared.db.migration_lock import (
    acquire_migration_lock,
    release_migration_lock,
)
from sqlalchemy import engine_from_config, pool

config = context.config
config.set_main_option("sqlalchemy.url", settings.database_url)
target_metadata = Base.metadata
VERSION_TABLE = "alembic_version_controle_api"

# Nos dois context.configure abaixo, passar:
#   version_table=VERSION_TABLE
# Manter o advisory lock e o try/finally do env.py do identity_api.
```

`migrations/script.py.mako` e `migrations/README`: copiar do `identity_api`.

`migrations/versions/0001_create_rule_table.py`:
```python
"""create rule table

Revision ID: a1b2c3d4e5f6
Revises:
Create Date: 2026-12-04

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rule",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tenant_id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("sensor_field", sa.String(length=100), nullable=False),
        sa.Column("operator", sa.String(length=2), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("action_type", sa.String(length=20), nullable=False),
        sa.Column(
            "sync_status", sa.String(length=20), server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "sync_attempts", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("last_sync_error", sa.Text(), nullable=True),
        sa.Column("next_sync_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "operator IN ('>', '<', '==', '!=')", name="ck_rule_operator"
        ),
        sa.CheckConstraint(
            "action_type IN ('downlink', 'telegram', 'email')",
            name="ck_rule_action_type",
        ),
        sa.CheckConstraint(
            "sync_status IN ('pending', 'synced', 'failed')",
            name="ck_rule_sync_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenant.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["application_id"], ["application.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_rule_sync_due", "rule", ["sync_status", "next_sync_attempt_at"]
    )
    op.create_index("ix_rule_application_id", "rule", ["application_id"])


def downgrade() -> None:
    op.drop_index("ix_rule_application_id", table_name="rule")
    op.drop_index("ix_rule_sync_due", table_name="rule")
    op.drop_table("rule")
```

Atualizar `docker-entrypoint.sh` para o loop de migration (30 tentativas, 3 s):
```sh
#! /bin/sh
set -e

echo "Applying controle_api migrations..."
max_attempts=30
attempt=1
until python -m alembic -c /app/services/controle_api/alembic.ini upgrade head; do
    if [ "$attempt" -ge "$max_attempts" ]; then
        echo "ERROR: migrations failed after ${max_attempts} attempts. Aborting." >&2
        exit 1
    fi
    echo "Migration failed (tables not ready?). Retrying in 3s... (${attempt}/${max_attempts})"
    attempt=$((attempt + 1))
    sleep 3
done

echo "Starting uvicorn..."
exec python -m uvicorn controle_api.main:app --host 0.0.0.0 --port 8000
```

Adicionar `linx_core/controle_api.env` ao `.gitignore` (segredo local).

- [ ] **Step 5: Aplicar a migration no banco de teste e rodar os testes**

Run:
```bash
export DATABASE_URL=postgresql+psycopg://linx:ci-db-pass@localhost:55432/linx
poetry -C linx_core/services/identity_api run alembic -c ../../alembic.ini upgrade head
poetry -C linx_core/services/controle_api run alembic -c alembic.ini upgrade head
poetry -C linx_core/services/controle_api run pytest tests/test_schemas.py tests/test_rule_model.py -v
```
Expected: as duas migrations aplicam (identity primeiro, depois controle); testes PASS.

- [ ] **Step 6: Rodar lint e commit**

Run o lint do pacote (commands em Global Constraints).

```bash
git add linx_core/services/controle_api/src/controle_api/models.py linx_core/services/controle_api/src/controle_api/schemas.py linx_core/services/controle_api/alembic.ini linx_core/services/controle_api/migrations/env.py linx_core/services/controle_api/migrations/script.py.mako linx_core/services/controle_api/migrations/README linx_core/services/controle_api/migrations/versions/0001_create_rule_table.py linx_core/services/controle_api/docker-entrypoint.sh linx_core/services/controle_api/tests/test_schemas.py linx_core/services/controle_api/tests/test_rule_model.py .gitignore
git commit -m "feat(controle_api): adiciona modelo e migration de regras (#90)"
```

---

### Task 4: Cliente gRPC, resolução de destino e retry durável

**Files:**
- Create: `linx_core/services/controle_api/src/controle_api/grpc_client.py`
- Create: `linx_core/services/controle_api/src/controle_api/sync.py`
- Create: `linx_core/services/controle_api/src/controle_api/dependencies.py`
- Test: `linx_core/services/controle_api/tests/test_grpc_client.py`
- Test: `linx_core/services/controle_api/tests/test_sync.py`

**Interfaces:**
- Consumes: `controle_api.models.Rule`, `controle_api.config.settings`, `linx_shared.grpc.linx_agent_pb2(_grpc)` e `linx_shared.models.application_instance.ApplicationInstance`.
- Produces:
  - `controle_api.grpc_client.RuleSyncError(RuntimeError)`
  - `controle_api.grpc_client.TenantAgentTargetResolver.resolve(application_id: UUID, db: Session) -> str`
  - `controle_api.grpc_client.RuleSyncClient.sync(rule: Rule, db: Session) -> None`
  - `controle_api.sync.RuleSyncService.sync_rule(rule_id: UUID, session: Session) -> Rule`
  - `controle_api.sync.RuleSyncService.retry_pending(session: Session) -> int`
  - `controle_api.sync.RuleSyncService.retry_once() -> int`
  - `controle_api.dependencies.get_rule_sync_service() -> RuleSyncService`

- [ ] **Step 1: Escrever os testes do cliente gRPC**

`tests/test_grpc_client.py` deve subir um servidor gRPC real em `127.0.0.1:0`:
```python
from concurrent import futures
from uuid import uuid4

import grpc
import pytest
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc

from controle_api.grpc_client import RuleSyncClient, RuleSyncError


class FakeTenantServicer(linx_agent_pb2_grpc.AgentBridgeServicer):
    def __init__(self, ack):
        self.ack = ack
        self.requests = []

    def SyncRule(self, request, context):
        self.requests.append(request)
        return self.ack


@pytest.fixture
def fake_tenant_server():
    servicer = FakeTenantServicer(linx_agent_pb2.Ack(ok=True))
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        yield servicer, f"127.0.0.1:{port}"
    finally:
        server.stop(0)


class FakeRule:
    id = uuid4()
    sensor_field = "temperatura"
    operator = ">"
    threshold = 40.0
    action_type = "downlink"


def test_sync_rule_sends_proto_payload(fake_tenant_server):
    servicer, target = fake_tenant_server
    client = RuleSyncClient(target_override=target, timeout=2.0)
    client.sync(FakeRule(), db=None)
    assert len(servicer.requests) == 1
    request = servicer.requests[0]
    assert request.id == str(FakeRule.id)
    assert request.sensor_field == "temperatura"
    assert request.operator == ">"
    assert request.threshold == 40.0
    assert request.action_type == "downlink"


def test_sync_rule_treats_ack_false_as_failure():
    servicer = FakeTenantServicer(
        linx_agent_pb2.Ack(ok=False, error="regra inválida")
    )
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        client = RuleSyncClient(target_override=f"127.0.0.1:{port}", timeout=2.0)
        with pytest.raises(RuleSyncError, match="regra inválida"):
            client.sync(FakeRule(), db=None)
    finally:
        server.stop(0)


def test_sync_rule_transport_error_becomes_rule_sync_error():
    client = RuleSyncClient(target_override="127.0.0.1:1", timeout=0.2)
    with pytest.raises(RuleSyncError):
        client.sync(FakeRule(), db=None)
```

Adicionar em `tests/test_grpc_client.py` os testes do resolver:
```python
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.tenant import Tenant

from controle_api.grpc_client import TenantAgentTargetResolver
from controle_api.config import settings


def test_resolver_uses_explicit_override(monkeypatch):
    monkeypatch.setattr(settings, "tenant_agent_grpc_target", "tenant:50053")
    assert TenantAgentTargetResolver().resolve(uuid4(), db=None) == "tenant:50053"


def test_resolver_uses_application_instance(db_session, monkeypatch):
    monkeypatch.setattr(settings, "tenant_agent_grpc_target", "")
    monkeypatch.setattr(settings, "tenant_agent_grpc_port", 50053)
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.flush()
    db_session.add(ApplicationInstance(app_id=application.id, host="tenant-a"))
    db_session.commit()
    assert (
        TenantAgentTargetResolver().resolve(application.id, db_session)
        == "tenant-a:50053"
    )


def test_resolver_without_host_raises(db_session, monkeypatch):
    monkeypatch.setattr(settings, "tenant_agent_grpc_target", "")
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.commit()
    with pytest.raises(RuleSyncError, match="endpoint unavailable"):
        TenantAgentTargetResolver().resolve(application.id, db_session)
```

- [ ] **Step 2: Escrever os testes de retry**

`tests/test_sync.py`:
```python
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from controle_api.grpc_client import RuleSyncError
from controle_api.models import Rule
from controle_api.sync import RuleSyncService


class FakeClient:
    def __init__(self, errors=None):
        self.errors = list(errors or [])
        self.calls = []

    def sync(self, rule, db):
        self.calls.append(rule.id)
        if self.errors:
            raise RuleSyncError(self.errors.pop(0))


def _rule(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.flush()
    rule = Rule(
        tenant_id=tenant.id,
        application_id=application.id,
        sensor_field="temperatura",
        operator=">",
        threshold=40.0,
        action_type="downlink",
    )
    db_session.add(rule)
    db_session.commit()
    db_session.refresh(rule)
    return rule


def test_sync_success_marks_synced(db_session):
    rule = _rule(db_session)
    service = RuleSyncService(client=FakeClient(), max_attempts=5)
    result = service.sync_rule(rule.id, db_session)
    assert result.sync_status == "synced"
    assert result.sync_attempts == 1
    assert result.synced_at is not None
    assert result.last_sync_error is None


def test_sync_failure_keeps_rule_pending_for_retry(db_session):
    rule = _rule(db_session)
    service = RuleSyncService(
        client=FakeClient(["gRPC indisponível"]),
        max_attempts=5,
        backoff_seconds=10,
    )
    result = service.sync_rule(rule.id, db_session)
    assert result.sync_status == "pending"
    assert result.sync_attempts == 1
    assert result.last_sync_error == "gRPC indisponível"
    assert result.next_sync_attempt_at is not None


def test_sync_exhaustion_marks_failed(db_session):
    rule = _rule(db_session)
    service = RuleSyncService(
        client=FakeClient(["erro"] * 2), max_attempts=1, backoff_seconds=10
    )
    result = service.sync_rule(rule.id, db_session)
    assert result.sync_status == "failed"
    assert result.next_sync_attempt_at is None


def test_retry_pending_picks_null_next_attempt(db_session):
    rule = _rule(db_session)
    rule.sync_status = "pending"
    rule.sync_attempts = 1
    rule.next_sync_attempt_at = None
    db_session.commit()

    service = RuleSyncService(client=FakeClient(), max_attempts=5)
    assert service.retry_pending(db_session) == 1
    db_session.refresh(rule)
    assert rule.sync_status == "synced"


def test_retry_pending_skips_future_attempt(db_session):
    rule = _rule(db_session)
    rule.sync_status = "pending"
    rule.sync_attempts = 1
    rule.next_sync_attempt_at = datetime.now(timezone.utc) + timedelta(hours=1)
    db_session.commit()

    service = RuleSyncService(client=FakeClient(), max_attempts=5)
    assert service.retry_pending(db_session) == 0
```

- [ ] **Step 3: Rodar e ver falhar**

Run:
```bash
poetry -C linx_core/services/controle_api run pytest tests/test_grpc_client.py tests/test_sync.py -v
```
Expected: FAIL com `ModuleNotFoundError` de `grpc_client`/`sync`.

- [ ] **Step 4: Implementar `grpc_client.py`, `sync.py` e `dependencies.py`**

`grpc_client.py`:
```python
import logging
from uuid import UUID

import grpc
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc
from linx_shared.models.application_instance import ApplicationInstance
from sqlalchemy import select
from sqlalchemy.orm import Session

from controle_api.config import settings
from controle_api.models import Rule

logger = logging.getLogger(__name__)


class RuleSyncError(RuntimeError):
    """Falha de replicação que deve ser persistida e tentada novamente."""


class TenantAgentTargetResolver:
    def resolve(self, application_id: UUID, db: Session | None) -> str:
        if settings.tenant_agent_grpc_target:
            return settings.tenant_agent_grpc_target
        if db is None:
            raise RuleSyncError("tenant agent endpoint unavailable")
        instance = db.scalar(
            select(ApplicationInstance).where(
                ApplicationInstance.app_id == application_id
            )
        )
        if instance is None or not instance.host:
            raise RuleSyncError("tenant agent endpoint unavailable")
        return f"{instance.host}:{settings.tenant_agent_grpc_port}"


class RuleSyncClient:
    def __init__(
        self,
        resolver: TenantAgentTargetResolver | None = None,
        target_override: str | None = None,
        timeout: float | None = None,
        service_token: str | None = None,
    ) -> None:
        self._resolver = resolver or TenantAgentTargetResolver()
        self._target_override = target_override
        self._timeout = (
            timeout
            if timeout is not None
            else settings.tenant_agent_grpc_timeout_seconds
        )
        self._service_token = (
            service_token
            if service_token is not None
            else settings.tenant_agent_service_token
        )

    def _metadata(self) -> list[tuple[str, str]]:
        if not self._service_token:
            return []
        return [("authorization", f"Bearer {self._service_token}")]

    def sync(self, rule: Rule, db: Session | None) -> None:
        target = self._target_override or self._resolver.resolve(
            rule.application_id, db
        )
        request = linx_agent_pb2.Rule(
            id=str(rule.id),
            sensor_field=rule.sensor_field,
            operator=rule.operator,
            threshold=rule.threshold,
            action_type=rule.action_type,
        )
        channel = grpc.insecure_channel(target)
        try:
            stub = linx_agent_pb2_grpc.AgentBridgeStub(channel)
            ack = stub.SyncRule(
                request,
                timeout=self._timeout,
                metadata=self._metadata(),
            )
        except grpc.RpcError as exc:
            code = exc.code() if hasattr(exc, "code") else "UNKNOWN"
            details = exc.details() if hasattr(exc, "details") else str(exc)
            raise RuleSyncError(
                f"SyncRule failed ({code}): {details}"
            ) from exc
        finally:
            channel.close()

        if not ack.ok:
            raise RuleSyncError(ack.error or "SyncRule rejected")
```

`sync.py`:
```python
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from linx_shared.db.base import SessionLocal
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from controle_api.config import settings
from controle_api.grpc_client import RuleSyncClient, RuleSyncError
from controle_api.models import Rule

logger = logging.getLogger(__name__)


class RuleSyncService:
    def __init__(
        self,
        client: RuleSyncClient | None = None,
        session_factory=SessionLocal,
        max_attempts: int | None = None,
        backoff_seconds: float | None = None,
        backoff_max_seconds: float | None = None,
        now=None,
    ) -> None:
        self._client = client or RuleSyncClient()
        self._session_factory = session_factory
        self._max_attempts = max_attempts or settings.rule_sync_max_attempts
        self._backoff_seconds = (
            backoff_seconds
            if backoff_seconds is not None
            else settings.rule_sync_backoff_seconds
        )
        self._backoff_max_seconds = (
            backoff_max_seconds
            if backoff_max_seconds is not None
            else settings.rule_sync_backoff_max_seconds
        )
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _backoff(self, attempts: int) -> timedelta:
        seconds = min(
            self._backoff_seconds * (2 ** max(attempts - 1, 0)),
            self._backoff_max_seconds,
        )
        return timedelta(seconds=seconds)

    def sync_rule(self, rule_id: UUID, session: Session) -> Rule:
        rule = session.get(Rule, rule_id)
        if rule is None:
            raise LookupError(f"rule {rule_id} not found")
        rule.sync_attempts += 1
        try:
            self._client.sync(rule, session)
        except RuleSyncError as exc:
            now = self._now()
            rule.last_sync_error = str(exc)[:2000]
            if rule.sync_attempts >= self._max_attempts:
                rule.sync_status = "failed"
                rule.next_sync_attempt_at = None
                logger.error(
                    "rule sync exhausted rule_id=%s attempts=%s error=%s",
                    rule.id,
                    rule.sync_attempts,
                    exc,
                )
            else:
                rule.sync_status = "pending"
                rule.next_sync_attempt_at = now + self._backoff(
                    rule.sync_attempts
                )
                logger.warning(
                    "rule sync failed; retry scheduled rule_id=%s attempts=%s "
                    "next=%s error=%s",
                    rule.id,
                    rule.sync_attempts,
                    rule.next_sync_attempt_at,
                    exc,
                )
            session.commit()
            session.refresh(rule)
            return rule

        rule.sync_status = "synced"
        rule.synced_at = self._now()
        rule.last_sync_error = None
        rule.next_sync_attempt_at = None
        session.commit()
        session.refresh(rule)
        logger.info(
            "rule synced rule_id=%s attempts=%s", rule.id, rule.sync_attempts
        )
        return rule

    def retry_pending(self, session: Session) -> int:
        due = or_(
            Rule.next_sync_attempt_at.is_(None),
            Rule.next_sync_attempt_at <= self._now(),
        )
        rules = session.scalars(
            select(Rule)
            .where(
                Rule.sync_status == "pending",
                Rule.sync_attempts < self._max_attempts,
                due,
            )
            .order_by(Rule.created_at)
            .limit(100)
            .with_for_update(skip_locked=True)
        ).all()
        for rule in rules:
            try:
                self.sync_rule(rule.id, session)
            except Exception:
                logger.exception("rule retry crashed rule_id=%s", rule.id)
                session.rollback()
        return len(rules)

    def retry_once(self) -> int:
        with self._session_factory() as session:
            return self.retry_pending(session)

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.to_thread(self.retry_once)
            except Exception:
                logger.exception("rule sync loop cycle failed")
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=settings.rule_sync_interval_seconds,
                )
            except TimeoutError:
                continue
```

`dependencies.py`:
```python
from functools import lru_cache

from controle_api.sync import RuleSyncService


@lru_cache
def _build_rule_sync_service() -> RuleSyncService:
    return RuleSyncService()


def get_rule_sync_service() -> RuleSyncService:
    return _build_rule_sync_service()
```

- [ ] **Step 5: Rodar testes e lint**

Run:
```bash
poetry -C linx_core/services/controle_api run pytest tests/test_grpc_client.py tests/test_sync.py -v
```
Expected: PASS (o teste de transporte pode levar ~0,2 s). Rodar o lint do pacote.

- [ ] **Step 6: Commit**

```bash
git add linx_core/services/controle_api/src/controle_api/grpc_client.py linx_core/services/controle_api/src/controle_api/sync.py linx_core/services/controle_api/src/controle_api/dependencies.py linx_core/services/controle_api/tests/test_grpc_client.py linx_core/services/controle_api/tests/test_sync.py
git commit -m "feat(controle_api): replica regras via gRPC com retry durável (#90)"
```

---

### Task 5: Rota `POST /api/v1/rules` e lifespan do worker

**Files:**
- Create: `linx_core/services/controle_api/src/controle_api/routes/__init__.py`
- Create: `linx_core/services/controle_api/src/controle_api/routes/rules.py`
- Modify: `linx_core/services/controle_api/src/controle_api/main.py`
- Test: `linx_core/services/controle_api/tests/test_rules.py`
- Test: `linx_core/services/controle_api/tests/test_main.py`

**Interfaces:**
- Consumes: `controle_api.auth.require_access_token`, `controle_api.schemas.RuleCreate/RuleResponse`, `controle_api.models.Rule`, `controle_api.dependencies.get_rule_sync_service`, `linx_shared.models.application.Application`.
- Produces:
  - `POST /api/v1/rules` com resposta `201` e `RuleResponse`.
  - `controle_api.routes.rules.router`.
  - Loop de retry iniciado no lifespan quando `RULE_SYNC_WORKER_ENABLED=true`.

- [ ] **Step 1: Escrever os testes da rota**

`tests/test_rules.py`:
```python
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from controle_api.dependencies import get_rule_sync_service
from controle_api.grpc_client import RuleSyncError
from controle_api.main import app
from controle_api.models import Rule
from controle_api.sync import RuleSyncService


class FakeSyncClient:
    def __init__(self, error: str | None = None):
        self.error = error
        self.calls = []

    def sync(self, rule, db):
        self.calls.append(rule.id)
        if self.error:
            raise RuleSyncError(self.error)


@pytest.fixture
def tenant_application(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.commit()
    return tenant, application


def _override_sync(service: RuleSyncService):
    app.dependency_overrides[get_rule_sync_service] = lambda: service


def _payload(application_id, **overrides):
    payload = {
        "application_id": str(application_id),
        "sensor_field": "temperatura",
        "operator": ">",
        "threshold": 40.0,
        "action_type": "downlink",
    }
    payload.update(overrides)
    return payload


def test_create_rule_requires_jwt(db_session):
    with TestClient(app) as client:
        response = client.post("/api/v1/rules", json=_payload(uuid4()))
    assert response.status_code == 401


def test_create_rule_persists_and_syncs(db_session, auth_headers, tenant_application):
    tenant, application = tenant_application
    fake = FakeSyncClient()
    _override_sync(RuleSyncService(client=fake))
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=auth_headers,
                json=_payload(application.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 201
    body = response.json()
    assert body["tenant_id"] == str(tenant.id)
    assert body["application_id"] == str(application.id)
    assert body["sync_status"] == "synced"
    assert body["sync_attempts"] == 1

    rule = db_session.get(Rule, body["id"])
    assert rule is not None
    assert rule.tenant_id == tenant.id
    assert fake.calls == [rule.id]


def test_create_rule_returns_201_when_sync_fails(db_session, auth_headers, tenant_application):
    _, application = tenant_application
    _override_sync(RuleSyncService(client=FakeSyncClient("gRPC indisponível")))
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=auth_headers,
                json=_payload(application.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 201
    body = response.json()
    assert body["sync_status"] == "pending"
    assert body["sync_attempts"] == 1
    rule = db_session.get(Rule, body["id"])
    assert rule is not None
    assert rule.last_sync_error == "gRPC indisponível"


def test_create_rule_rejects_tenant_mismatch(db_session, auth_headers, tenant_application):
    _, application = tenant_application
    response = TestClient(app).post(
        "/api/v1/rules",
        headers=auth_headers,
        json=_payload(application.id, tenant_id=str(uuid4())),
    )
    assert response.status_code == 422


def test_create_rule_unknown_application_returns_404(db_session, auth_headers):
    response = TestClient(app).post(
        "/api/v1/rules",
        headers=auth_headers,
        json=_payload(uuid4()),
    )
    assert response.status_code == 404


def test_create_rule_invalid_payload_returns_422(db_session, auth_headers, tenant_application):
    _, application = tenant_application
    response = TestClient(app).post(
        "/api/v1/rules",
        headers=auth_headers,
        json=_payload(application.id, operator=">="),
    )
    assert response.status_code == 422
```

`tests/test_main.py`:
```python
from fastapi.testclient import TestClient

from controle_api.main import app


def test_openapi_lists_rules_route(db_session):
    with TestClient(app) as client:
        response = client.get("/openapi.json")
    assert response.status_code == 200
    assert "/api/v1/rules" in response.json()["paths"]
```

- [ ] **Step 2: Rodar e ver falhar**

Run:
```bash
poetry -C linx_core/services/controle_api run pytest tests/test_rules.py tests/test_main.py -v
```
Expected: FAIL — rota inexistente / 404.

- [ ] **Step 3: Implementar `routes/rules.py`**

```python
import logging

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from controle_api.auth import require_access_token
from controle_api.dependencies import get_rule_sync_service
from controle_api.models import Rule
from controle_api.schemas import RuleCreate, RuleResponse
from controle_api.sync import RuleSyncService

router = APIRouter(prefix="/api/v1/rules", tags=["Rule"])
logger = logging.getLogger(__name__)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=RuleResponse)
def create_rule(
    payload: RuleCreate,
    _claims: dict = Depends(require_access_token),
    db: Session = Depends(get_db),
    sync_service: RuleSyncService = Depends(get_rule_sync_service),
) -> Rule:
    application = db.get(Application, payload.application_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )

    if payload.tenant_id is not None and payload.tenant_id != application.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="tenant_id does not match the application tenant",
        )

    rule = Rule(
        tenant_id=application.tenant_id,
        application_id=application.id,
        sensor_field=payload.sensor_field,
        operator=payload.operator,
        threshold=payload.threshold,
        action_type=payload.action_type,
    )
    db.add(rule)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist rule!",
        ) from None
    db.refresh(rule)

    return sync_service.sync_rule(rule.id, db)
```

- [ ] **Step 4: Ligar o router e o loop no `main.py`**

Adicionar imports e, dentro de `create_app()`:
```python
from contextlib import asynccontextmanager
import asyncio

from controle_api.dependencies import get_rule_sync_service
from controle_api.routes.rules import router as rules_router

@asynccontextmanager
async def lifespan(app: FastAPI):
    stop_event = asyncio.Event()
    task = None
    if settings.rule_sync_worker_enabled:
        service = get_rule_sync_service()
        task = asyncio.create_task(service.run_forever(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        if task is not None:
            await task
```
Passar `lifespan=lifespan` ao `FastAPI(...)` e incluir:
```python
application.include_router(rules_router, dependencies=[Depends(require_access_token)])
```
A dependency no `include_router` garante `401` antes do body; a rota também declara `_claims`, o que é redundante mas mantém o tipo explícito. Se o teste indicar dupla execução, remover a dependency do `include_router` e manter só a da rota.

- [ ] **Step 5: Rodar todos os testes do serviço e lint**

Run:
```bash
poetry -C linx_core/services/controle_api run pytest -v
poetry -C linx_core/services/controle_api run black --check src tests
poetry -C linx_core/services/controle_api run isort --check-only src tests
poetry -C linx_core/services/controle_api run flake8 src tests
poetry -C linx_core/services/controle_api run mypy src tests
```
Expected: PASS; lint limpo. Se o worker tentar rodar nos testes, confirmar que `RULE_SYNC_WORKER_ENABLED=false` no conftest.

- [ ] **Step 6: Commit**

```bash
git add linx_core/services/controle_api/src/controle_api/routes/__init__.py linx_core/services/controle_api/src/controle_api/routes/rules.py linx_core/services/controle_api/src/controle_api/main.py linx_core/services/controle_api/tests/test_rules.py linx_core/services/controle_api/tests/test_main.py
git commit -m "feat(controle_api): implementa POST /api/v1/rules (#90)"
```

---

### Task 6: Compose, gateway, frontend, CI e documentação

**Files:**
- Create: `linx_core/gateway/nginx.conf`
- Create: `linx_core/gateway/proxy_common.conf`
- Create: `linx_core/controle_api.env.example`
- Modify: `linx_core/docker-compose.yml`
- Modify: `linx_core/.env.example`
- Modify: `.github/workflows/backend-ci.yml`
- Modify: `client/docker-compose.yml`
- Modify: `client/.env.example`
- Modify: `client/README.md`
- Modify: `linx_core/README.md`
- Modify: `docs/comunicacao_entre_servicos.md`
- Modify: `.gitignore` (se ainda não coberto na Task 3)

**Interfaces:**
- Consumes: imagem/serviço do `controle_api`, `BACKEND_URL` do frontend.
- Produces:
  - Serviço Compose `controle_api` (interno, `8000`).
  - Serviço Compose `gateway` (host `8000`; rotas por path; header `X-Routed-To`).
  - `frontend` na rede `linx-network`; `BACKEND_URL=http://gateway:8000`.
  - CI cobrindo o novo pacote.

- [ ] **Step 1: Criar o gateway nginx**

`linx_core/gateway/proxy_common.conf`:
```nginx
proxy_http_version 1.1;
proxy_set_header Host $host;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto $scheme;
```

`linx_core/gateway/nginx.conf`:
```nginx
resolver 127.0.0.11 valid=10s ipv6=off;

server {
    listen 8000;
    server_name _;
    server_tokens off;

    location = /healthz {
        access_log off;
        return 200 "ok\n";
    }

    location = /api/v1/rules {
        set $upstream controle_api:8000;
        add_header X-Routed-To controle_api always;
        include /etc/nginx/proxy_common.conf;
        proxy_pass http://$upstream;
    }

    location ^~ /api/v1/rules/ {
        set $upstream controle_api:8000;
        add_header X-Routed-To controle_api always;
        include /etc/nginx/proxy_common.conf;
        proxy_pass http://$upstream;
    }

    location ^~ /api/v1/auth/ {
        set $upstream identity_api:8000;
        add_header X-Routed-To identity_api always;
        include /etc/nginx/proxy_common.conf;
        proxy_pass http://$upstream;
    }

    location / {
        set $upstream identity_api:8000;
        add_header X-Routed-To identity_api always;
        include /etc/nginx/proxy_common.conf;
        proxy_pass http://$upstream;
    }
}
```

- [ ] **Step 2: Adicionar `controle_api` e `gateway` ao Compose**

Em `linx_core/docker-compose.yml`:

- Remover o bloco `ports:` do `identity_api` e manter o healthcheck.
- Adicionar `controle_api`:
```yaml
  controle_api:
    build:
      context: .
      dockerfile: services/controle_api/Dockerfile
    restart: unless-stopped
    env_file:
      - .env
      - controle_api.env
    environment:
      - DATABASE_URL=postgresql+psycopg://${POSTGRES_USER:-linx}:${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}@db:5432/${POSTGRES_DB:-linx}
      - TENANT_AGENT_GRPC_TARGET=${TENANT_AGENT_GRPC_TARGET:-}
      - TENANT_AGENT_GRPC_PORT=${TENANT_AGENT_GRPC_PORT:-50053}
      - TENANT_AGENT_GRPC_TIMEOUT_SECONDS=${TENANT_AGENT_GRPC_TIMEOUT_SECONDS:-5}
      - TENANT_AGENT_SERVICE_TOKEN=${TENANT_AGENT_SERVICE_TOKEN:-}
      - RULE_SYNC_WORKER_ENABLED=${RULE_SYNC_WORKER_ENABLED:-true}
      - RULE_SYNC_INTERVAL_SECONDS=${RULE_SYNC_INTERVAL_SECONDS:-30}
      - RULE_SYNC_MAX_ATTEMPTS=${RULE_SYNC_MAX_ATTEMPTS:-5}
      - RULE_SYNC_BACKOFF_SECONDS=${RULE_SYNC_BACKOFF_SECONDS:-10}
      - RULE_SYNC_BACKOFF_MAX_SECONDS=${RULE_SYNC_BACKOFF_MAX_SECONDS:-3600}
    depends_on:
      db:
        condition: service_healthy
    networks:
      - default
      - linx-network
    expose:
      - "8000"
    healthcheck:
      test:
        - CMD
        - python
        - -c
        - "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 20s
```
- Adicionar `gateway`:
```yaml
  gateway:
    image: nginx:1.27-alpine
    restart: unless-stopped
    volumes:
      - ./gateway/nginx.conf:/etc/nginx/conf.d/default.conf:ro
      - ./gateway/proxy_common.conf:/etc/nginx/proxy_common.conf:ro
    ports:
      - "${GATEWAY_BIND_IP:-127.0.0.1}:8000:8000"
    depends_on:
      identity_api:
        condition: service_healthy
      controle_api:
        condition: service_healthy
    networks:
      - default
      - linx-network
    healthcheck:
      test: ["CMD", "wget", "-q", "--spider", "http://127.0.0.1:8000/healthz"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 5s
```

- [ ] **Step 3: Atualizar os `.env.example` e o frontend**

`linx_core/controle_api.env.example`:
```dotenv
# Chave pública RSA (PEM) correspondente ao JWT_PRIVATE_KEY do identity_api.
# Gere a partir da privada:
#   openssl pkey -in jwt_private.pem -pubout -out jwt_public.pem
# Para uma linha só, troque as quebras por \n.
JWT_PUBLIC_KEY=change-me-in-production
```
Adicionar `linx_core/controle_api.env` ao `.gitignore`.

Em `linx_core/.env.example`:
- substituir `IDENTITY_API_BIND_IP` por `GATEWAY_BIND_IP=127.0.0.1`;
- documentar `TENANT_AGENT_*` e `RULE_SYNC_*` com os defaults da spec;
- remover a menção de que o `identity_api` publica `8000` no host.

Em `client/.env.example`, trocar:
```dotenv
BACKEND_URL=http://gateway:8000
```
Em `client/docker-compose.yml`, adicionar ao serviço `frontend`:
```yaml
    networks:
      - default
      - linx-network
```
E declarar no fim:
```yaml
networks:
  linx-network:
    external: true
    name: ${LINX_NETWORK:-linx-network}
```
(o Compose já tem `volumes`; adicionar `networks` sem remover os existentes).

- [ ] **Step 4: Atualizar o CI**

Em `.github/workflows/backend-ci.yml`:
- adicionar `services/controle_api` à matriz `lint` e à matriz `test`;
- no job `test`, adicionar `poetry -C services/controle_api install`;
- depois das migrations do `identity_api`, adicionar:
```yaml
      - name: Apply controle_api migrations
        run: poetry -C services/controle_api run alembic -c alembic.ini upgrade head
```
  (o `poetry -C` executa com o diretório do pacote como cwd; por isso
  `alembic.ini` é relativo a `services/controle_api`, e não a `linx_core`).
- manter o `--cov=src --cov-fail-under=70` para o pacote novo.

- [ ] **Step 5: Validar gateway e Compose**

Run:
```bash
cp linx_core/.env.example linx_core/.env
cp linx_core/identity_api.env.example linx_core/identity_api.env
cp linx_core/controle_api.env.example linx_core/controle_api.env
docker run --rm -v "$PWD/linx_core/gateway:/etc/nginx/conf.d:ro" nginx:1.27-alpine nginx -t
docker compose -f linx_core/docker-compose.yml config >/dev/null
```
Expected: `nginx: configuration file ... test is successful`; `docker compose config` sem erro. Os `.env`/`*.env` criados são ignorados pelo Git; removê-los ao final se não forem usados.

- [ ] **Step 6: Documentar**

Atualizar:
- `linx_core/README.md`: adicionar `controle_api` na estrutura/serviços, `POST /api/v1/rules`, `gateway`, porta `8000`, migrations próprias e variáveis.
- `client/README.md`: `BACKEND_URL=http://gateway:8000` e rede `linx-network`.
- `docs/comunicacao_entre_servicos.md`: tabela de serviços (gateway em `8000`, `identity_api` interno), rota `/api/v1/rules`, e nota de que o `SyncRule` receptor é a #98.

- [ ] **Step 7: Commit**

```bash
git add linx_core/gateway/nginx.conf linx_core/gateway/proxy_common.conf linx_core/controle_api.env.example linx_core/docker-compose.yml linx_core/.env.example .github/workflows/backend-ci.yml client/docker-compose.yml client/.env.example client/README.md linx_core/README.md docs/comunicacao_entre_servicos.md .gitignore
git commit -m "feat(devops): sobe controle_api e roteia a borda para o gateway (#90)"
```

---

### Task 7: Verificação final e PR

**Files:**
- Nenhum arquivo novo; apenas verificação e PR.

**Interfaces:**
- Consumes: todas as tasks anteriores.
- Produces: evidência de teste, PR aberta vinculando `#90`.

- [ ] **Step 1: Rodar a suíte completa e lint dos pacotes tocados**

Run:
```bash
poetry -C linx_core/shared run pytest -q
poetry -C linx_core/services/controle_api run pytest --cov=src --cov-report=term-missing --cov-fail-under=70
poetry -C linx_core/shared run black --check src tests
poetry -C linx_core/shared run isort --check-only src tests
poetry -C linx_core/shared run flake8 src tests
poetry -C linx_core/shared run mypy src tests
poetry -C linx_core/services/controle_api run black --check src tests
poetry -C linx_core/services/controle_api run isort --check-only src tests
poetry -C linx_core/services/controle_api run flake8 src tests
poetry -C linx_core/services/controle_api run mypy src tests
```
Expected: tudo PASS; cobertura do `controle_api` ≥ 70%.

- [ ] **Step 2: Verificar roteamento no Compose**

Gerar um par de chaves real para o teste local (o placeholder dos exemplos é
rejeitado no startup):
```bash
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out /tmp/linx90-jwt.pem
openssl pkey -in /tmp/linx90-jwt.pem -pubout -out /tmp/linx90-jwt.pub
python - <<'PY'
from pathlib import Path
priv = Path('/tmp/linx90-jwt.pem').read_text().replace('\n', '\\n')
pub = Path('/tmp/linx90-jwt.pub').read_text().replace('\n', '\\n')
Path('linx_core/identity_api.env').write_text(f'JWT_PRIVATE_KEY={priv}\nAPP_KEY_ENCRYPTION_KEY={"11" * 32}\n')
Path('linx_core/controle_api.env').write_text(f'JWT_PUBLIC_KEY={pub}\n')
PY
```
Subir banco e serviços necessários (ou a stack completa, se o ambiente permitir):
```bash
docker compose -f linx_core/docker-compose.yml up -d db controle_api identity_api gateway
```
Conferir:
```bash
curl -i -X POST http://127.0.0.1:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' -d '{}'
# esperado: X-Routed-To: identity_api (401/422)

curl -i -X POST http://127.0.0.1:8000/api/v1/rules \
  -H 'Content-Type: application/json' \
  -d '{"application_id":"00000000-0000-4000-8000-000000000000","sensor_field":"t","operator":">","threshold":1,"action_type":"downlink"}'
# esperado: X-Routed-To: controle_api (401)
```
Expected: headers distintos; a URL externa é a mesma (`/api/v1/...`).

- [ ] **Step 3: Verificar persistência e retry sem o tenant real**

Com um JWT válido (gerado com a chave privada do `identity_api`), criar uma
regra apontando `TENANT_AGENT_GRPC_TARGET=127.0.0.1:1` e conferir:
```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/rules \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"application_id":"<uuid>","sensor_field":"temperatura","operator":">","threshold":40,"action_type":"downlink"}'
# esperado: 201 com sync_status=pending
docker compose -f linx_core/docker-compose.yml logs --tail=50 controle_api
# esperado: log "rule sync failed; retry scheduled" com rule_id
```
Conferir no Postgres:
```bash
docker compose -f linx_core/docker-compose.yml exec db \
  psql -U linx -d linx -c "select id, sync_status, sync_attempts, last_sync_error from rule;"
```
Expected: regra persistida, `pending`, tentativa registrada, erro não vazio.
Para o sucesso real do `SyncRule`, o receptor da #98 precisa existir; o teste
com servidor fake da Task 4 cobre o payload e o `Ack`.

- [ ] **Step 4: Revisar o diff e os arquivos stageados**

Run:
```bash
git status --short
git diff --stat
git diff --cached --stat
```
Expected: apenas arquivos da issue #90; nenhum arquivo de outro agente.

- [ ] **Step 5: Push e PR**

```bash
git push -u origin feat/90-controle-api-rules
gh pr create --base develop --head feat/90-controle-api-rules \
  --title "feat(controle_api): serviço controle_api + POST /api/v1/rules (#90)" \
  --body-file /tmp/opencode/pr-90.md
```
No corpo da PR, incluir:
- o que foi feito e por quê;
- lista de arquivos alterados;
- passos de teste manual (incluindo o JWT e o `TENANT_AGENT_GRPC_TARGET`);
- o que o CI cobre (`backend-ci.yml`, paths `linx_core/**`; frontend não é
  validado por esse workflow);
- pendência explícita: E2E real do `SyncRule` no tenant depende da #98;
- limitações: autorização por tenant, at-most-once/at-least-once e endpoint
  do tenant via `application_instances.host` (não preenchido pelo provisioner
  atual).
- **Sem merge automático.**
