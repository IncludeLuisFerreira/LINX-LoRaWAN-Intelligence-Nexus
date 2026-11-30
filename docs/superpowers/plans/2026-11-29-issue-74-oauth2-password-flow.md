# OAuth2 Password Flow (JWT RS256) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implementar login OAuth2 com JSON (`/api/v1/auth/login`) e form (`/api/v1/auth/token`), emitindo access JWT RS256 de 15 min e refresh JWT RS256 de 7 dias em cookie `httpOnly`, com chave privada obrigatória no startup.

**Architecture:** Dois endpoints públicos compartilham `_authenticate` e `_issue_session` em `identity_api/routes/auth.py`. `identity_api/security.py` concentra argon2id, claims e assinatura RS256 via PyJWT. `identity_api/config.py` valida `JWT_PRIVATE_KEY` (PEM RSA >= 2048 bits) na construção de `IdentitySettings`, garantindo fail-fast. O `auth_router` é incluído sem `X-Service-Token`; os demais routers continuam protegidos.

**Tech Stack:** Python 3.12, FastAPI 0.141, SQLAlchemy 2.x, PyJWT (`pyjwt[crypto]`), `python-multipart`, argon2-cffi, pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-issue-74-oauth2-password-flow-design.md`

## Global Constraints

- Python `>=3.12,<4.0`; CI usa Python 3.12.
- FastAPI `>=0.141.1,<0.142.0`.
- **PyJWT**, não `python-jose`.
- Algoritmo JWT: `RS256`; chave RSA mínima de 2048 bits.
- Um par de chaves por ambiente; `JWT_PUBLIC_KEY` do `client_agent` deve corresponder ao `JWT_PRIVATE_KEY` do `identity_api`.
- `JWT_PRIVATE_KEY` fica em env/Secret dedicado do `identity_api`; nunca no `.env`/`linx-secrets` compartilhado.
- Access TTL: `900` segundos. Refresh TTL: `604800` segundos.
- Refresh token **nunca** no corpo JSON; somente cookie `refresh_token`.
- Cookie: `HttpOnly`, `SameSite=Lax`, `Path=/api/v1/auth`, `Max-Age=604800`; `Secure` apenas com `ENVIRONMENT=production`.
- `401` genérico (`"Invalid email or password"` + `WWW-Authenticate: Bearer`) para e-mail inexistente, senha errada ou usuário inativo.
- Argon2id permanece; não migrar para bcrypt.
- Nenhum `permissions` claim; `jti` apenas no refresh token.
- Nenhuma migration de banco.
- Rotas de auth públicas; todos os outros routers mantêm `X-Service-Token`.
- Não commitar os 5 arquivos de docs pendentes de outras issues.

## Review Focus

- **Chave JWT ausente/inválida:** o serviço deve recusar o startup, não falhar só no primeiro login. Teste em Task 1.
- **Payload de login malformado:** JSON inválido/e-mail inválido/senha vazia ou >128 chars deve retornar `422`, nunca `500`. Teste em Task 3.
- **Usuário inexistente/inativo/senha errada:** mesma resposta `401`, sem cookie e sem vazar existência da conta. Teste em Task 3.
- **Contrato do token/cookie:** `exp-iat` exato, RS256, `type`, `jti` só no refresh, refresh fora do JSON, flags do cookie. Teste em Tasks 2 e 3.
- **Par de chaves divergente:** o token assinado com `JWT_PRIVATE_KEY` deve validar com a pública correspondente; teste em Task 2 e rollout documentado em Task 5.
- **Isolamento da rota pública:** `/auth/*` não pode exigir `X-Service-Token`, e os demais routers não podem perder a proteção. Teste em Task 3 e Task 5.

---

### Task 1: Configuração JWT e dependências

**Files:**
- Modify: `linx_core/services/identity_api/pyproject.toml`
- Modify: `linx_core/services/identity_api/poetry.lock` (gerado)
- Modify: `linx_core/services/identity_api/src/identity_api/config.py`
- Modify: `linx_core/services/identity_api/tests/conftest.py`
- Modify: `linx_core/services/identity_api/tests/test_startup_config.py`

**Interfaces:**
- Consumes: nada de tasks anteriores.
- Produces: `IdentitySettings.jwt_private_key: str` normalizado (PEM real, `\n` convertido). Validação levanta `pydantic.ValidationError` contendo `JWT_PRIVATE_KEY` quando ausente, placeholder, PEM inválido, chave não-RSA ou RSA < 2048 bits.

- [ ] **Step 1: Adicionar dependências**

Em `linx_core/services/identity_api/pyproject.toml`, adicionar ao `[tool.poetry.dependencies]`:

```toml
pyjwt = { version = ">=2.10.1,<3.0.0", extras = ["crypto"] }
python-multipart = ">=0.0.20,<0.1.0"
```

Run:

```bash
cd linx_core/services/identity_api
poetry lock
poetry install
```

Expected: lock atualizado, `pyjwt` e `python-multipart` instalados no `.venv`.

- [ ] **Step 2: Gerar chave RSA de teste no `conftest.py`**

Em `linx_core/services/identity_api/tests/conftest.py`, antes dos imports de `identity_api`, adicionar:

```python
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

def _generate_jwt_private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")

if "JWT_PRIVATE_KEY" not in os.environ:
    os.environ["JWT_PRIVATE_KEY"] = _generate_jwt_private_key()
```

- [ ] **Step 3: Escrever testes de configuração que falham**

Em `tests/test_startup_config.py`, adicionar `import os` e os testes:

```python
def test_startup_accepts_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    settings = IdentitySettings(_env_file=None)
    assert settings.jwt_private_key.startswith("-----BEGIN PRIVATE KEY-----")


def test_startup_rejects_missing_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.delenv("JWT_PRIVATE_KEY", raising=False)
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_placeholder_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("JWT_PRIVATE_KEY", "change-me-in-production")
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_invalid_pem_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("JWT_PRIVATE_KEY", "not-a-pem")
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_normalizes_escaped_newlines_in_jwt_private_key(monkeypatch):
    _valid_env(monkeypatch)
    escaped = os.environ["JWT_PRIVATE_KEY"].replace("\n", "\\n")
    monkeypatch.setenv("JWT_PRIVATE_KEY", escaped)
    settings = IdentitySettings(_env_file=None)
    assert "\n" in settings.jwt_private_key
    assert "\\n" not in settings.jwt_private_key
```

Atualizar `_valid_env` para fixar a chave válida do ambiente:

```python
monkeypatch.setenv("JWT_PRIVATE_KEY", os.environ["JWT_PRIVATE_KEY"])
```

Adicionar também um teste de chave não-RSA:

```python
def test_startup_rejects_non_rsa_jwt_private_key(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    _valid_env(monkeypatch)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    monkeypatch.setenv("JWT_PRIVATE_KEY", pem)
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)


def test_startup_rejects_small_rsa_jwt_private_key(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    _valid_env(monkeypatch)
    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    monkeypatch.setenv("JWT_PRIVATE_KEY", pem)
    with pytest.raises(ValidationError, match="JWT_PRIVATE_KEY"):
        IdentitySettings(_env_file=None)
```

- [ ] **Step 4: Rodar os testes e verificar falha**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_startup_config.py -q
```

Expected: FAIL nos testes novos porque `IdentitySettings` ainda aceita `jwt_private_key` vazio/inválido e não normaliza `\n`.

- [ ] **Step 5: Implementar a validação em `config.py`**

Adicionar imports:

```python
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
```

Adicionar o campo em `IdentitySettings`:

```python
jwt_private_key: str = ""
```

Adicionar o validador:

```python
@field_validator("jwt_private_key")
@classmethod
def _validate_jwt_private_key(cls, value: str) -> str:
    normalized = value.replace("\\n", "\n").strip()
    normalized = require_secret("JWT_PRIVATE_KEY", normalized)
    try:
        key = serialization.load_pem_private_key(
            normalized.encode("utf-8"), password=None
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "JWT_PRIVATE_KEY must be a valid PEM private key."
        ) from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("JWT_PRIVATE_KEY must be an RSA private key.")
    if key.key_size < 2048:
        raise ValueError("JWT_PRIVATE_KEY must be at least 2048 bits.")
    return normalized
```

- [ ] **Step 6: Rodar os testes e verificar sucesso**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_startup_config.py -q
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add linx_core/services/identity_api/pyproject.toml \
  linx_core/services/identity_api/poetry.lock \
  linx_core/services/identity_api/src/identity_api/config.py \
  linx_core/services/identity_api/tests/conftest.py \
  linx_core/services/identity_api/tests/test_startup_config.py
git commit -m "feat(identity_api): valida JWT_PRIVATE_KEY no startup (#74)"
```

---

### Task 2: Primitivas de senha e JWT

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/security.py`
- Create: `linx_core/services/identity_api/tests/test_security.py`

**Interfaces:**
- Consumes: `IdentitySettings.jwt_private_key` da Task 1.
- Produces:
  - `verify_password(password: str, password_hash: str) -> bool`
  - `create_access_token(user: User) -> str`
  - `create_refresh_token(user: User) -> str`
  - `DUMMY_PASSWORD_HASH: str`
  - `JWT_ALGORITHM = "RS256"`, `ACCESS_TOKEN_TYPE = "access"`, `REFRESH_TOKEN_TYPE = "refresh"`, `ACCESS_TOKEN_TTL = timedelta(minutes=15)`, `REFRESH_TOKEN_TTL = timedelta(days=7)`

- [ ] **Step 1: Escrever testes unitários que falham**

Criar `tests/test_security.py` com:

```python
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives import serialization
from linx_shared.models.user import User

from identity_api.config import settings
from identity_api.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    verify_password,
)

def _public_key() -> str:
    key = serialization.load_pem_private_key(
        settings.jwt_private_key.encode(), password=None
    )
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()

def _claims(token: str) -> dict:
    return jwt.decode(token, _public_key(), algorithms=["RS256"])

def _user(is_admin: bool = False) -> User:
    return User(
        id=uuid4(),
        email="user@example.com",
        password_hash="unused",
        is_admin=is_admin,
    )

def test_verify_password_accepts_matching_hash():
    hashed = hash_password("secret12345")
    assert verify_password("secret12345", hashed) is True

def test_verify_password_rejects_wrong_password():
    hashed = hash_password("secret12345")
    assert verify_password("wrong", hashed) is False

def test_verify_password_rejects_malformed_hash():
    assert verify_password("secret12345", "not-a-hash") is False

def test_access_token_has_expected_claims_and_ttl():
    user = _user(is_admin=True)
    claims = _claims(create_access_token(user))
    assert claims["sub"] == str(user.id)
    assert claims["email"] == "user@example.com"
    assert claims["is_admin"] is True
    assert claims["type"] == "access"
    assert claims["exp"] - claims["iat"] == 900
    assert "jti" not in claims
    assert "permissions" not in claims

def test_refresh_token_has_jti_and_ttl():
    user = _user()
    claims = _claims(create_refresh_token(user))
    assert claims["sub"] == str(user.id)
    assert claims["type"] == "refresh"
    assert claims["exp"] - claims["iat"] == 604800
    assert UUID(claims["jti"]).version == 4

def test_refresh_jti_is_unique_per_issue():
    user = _user()
    first = _claims(create_refresh_token(user))["jti"]
    second = _claims(create_refresh_token(user))["jti"]
    assert first != second

def test_tokens_use_rs256():
    token = create_access_token(_user())
    assert jwt.get_unverified_header(token)["alg"] == "RS256"
```

- [ ] **Step 2: Rodar os testes e verificar falha**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_security.py -q
```

Expected: FAIL porque `verify_password`, `create_access_token` e `create_refresh_token` ainda não existem.

- [ ] **Step 3: Implementar em `security.py`**

Adicionar imports:

```python
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from argon2.exceptions import (
    Argon2Error,
    InvalidHashError,
    UnsupportedParametersError,
)
from linx_shared.models.user import User

from identity_api.config import settings as identity_settings
```

Adicionar constantes:

```python
JWT_ALGORITHM = "RS256"
ACCESS_TOKEN_TYPE = "access"
REFRESH_TOKEN_TYPE = "refresh"
ACCESS_TOKEN_TTL = timedelta(minutes=15)
REFRESH_TOKEN_TTL = timedelta(days=7)
DUMMY_PASSWORD_HASH = password_hasher.hash(secrets.token_urlsafe(32))
```

Adicionar funções:

```python
def verify_password(password: str, password_hash: str) -> bool:
    try:
        return password_hasher.verify(password_hash, password)
    except (Argon2Error, InvalidHashError, UnsupportedParametersError):
        return False


def _encode_token(claims: dict, ttl: timedelta) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    return jwt.encode(
        {**claims, "iat": now, "exp": now + int(ttl.total_seconds())},
        identity_settings.jwt_private_key,
        algorithm=JWT_ALGORITHM,
    )


def create_access_token(user: User) -> str:
    return _encode_token(
        {
            "sub": str(user.id),
            "email": user.email,
            "is_admin": user.is_admin,
            "type": ACCESS_TOKEN_TYPE,
        },
        ACCESS_TOKEN_TTL,
    )


def create_refresh_token(user: User) -> str:
    return _encode_token(
        {
            "sub": str(user.id),
            "type": REFRESH_TOKEN_TYPE,
            "jti": str(uuid4()),
        },
        REFRESH_TOKEN_TTL,
    )
```

Importar `timedelta` junto de `datetime`/`timezone`.

- [ ] **Step 4: Rodar os testes e verificar sucesso**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_security.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/identity_api/src/identity_api/security.py \
  linx_core/services/identity_api/tests/test_security.py
git commit -m "feat(identity_api): emite JWT RS256 e verifica argon2 (#74)"
```

---

### Task 3: Endpoint JSON `/api/v1/auth/login`

**Files:**
- Create: `linx_core/services/identity_api/src/identity_api/routes/auth.py`
- Modify: `linx_core/services/identity_api/src/identity_api/main.py`
- Create: `linx_core/services/identity_api/tests/test_auth.py`

**Interfaces:**
- Consumes: `verify_password`, `create_access_token`, `create_refresh_token`, `DUMMY_PASSWORD_HASH`, `ACCESS_TOKEN_TTL`, `REFRESH_TOKEN_TTL` da Task 2.
- Produces:
  - `POST /api/v1/auth/login` público, JSON `LoginRequest`.
  - `TokenResponse(access_token: str, token_type: str = "bearer", expires_in: int)`.
  - `_authenticate(email: str, password: str, db: Session) -> User`.
  - `_issue_session(user: User, response: Response) -> TokenResponse`.
  - `auth_router` incluído em `main.py` sem `X-Service-Token`.

- [ ] **Step 1: Escrever testes de integração que falham**

Criar `tests/test_auth.py` com fixture de banco igual à de `test_user.py`, os
imports:

```python
from fastapi.testclient import TestClient

from identity_api.main import app
from tests.auth import AUTH

client = TestClient(app)
```

E os helpers:

```python
LOGIN_URL = "/api/v1/auth/login"
TOKEN_URL = "/api/v1/auth/token"
INVALID = {"detail": "Invalid email or password"}

def _create_user(
    email: str = "user@example.com",
    password: str = "secret12345",
    active: bool = True,
) -> dict:
    response = client.post(
        "/api/v1/user",
        json={"email": email, "password": password},
        headers=AUTH,
    )
    assert response.status_code == 201
    if not active:
        user_id = response.json()["id"]
        response = client.patch(
            f"/api/v1/user/{user_id}",
            json={"is_active": False},
            headers=AUTH,
        )
        assert response.status_code == 200
    return response.json()
```

Testes:

```python
def test_login_json_returns_access_and_sets_refresh_cookie():
    user = _create_user()
    response = client.post(LOGIN_URL, json={"email": user["email"], "password": "secret12345"})
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert "refresh_token" not in body

    access = _claims(body["access_token"])
    assert access["sub"] == user["id"]
    assert access["email"] == "user@example.com"
    assert access["is_admin"] is False
    assert access["type"] == "access"
    assert access["exp"] - access["iat"] == 900

    refresh = _claims(response.cookies["refresh_token"])
    assert refresh["sub"] == user["id"]
    assert refresh["type"] == "refresh"
    assert refresh["exp"] - refresh["iat"] == 604800
    assert UUID(refresh["jti"]).version == 4

    set_cookie = response.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
    assert "path=/api/v1/auth" in set_cookie
    assert "max-age=604800" in set_cookie
    assert "secure" not in set_cookie


def test_login_json_does_not_require_service_token():
    _create_user()
    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 200


def test_login_json_wrong_password_returns_401_without_cookie():
    _create_user()
    response = client.post(LOGIN_URL, json={"email": "user@example.com", "password": "wrong"})
    assert response.status_code == 401
    assert response.json() == INVALID
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers


def test_login_json_unknown_email_returns_401():
    response = client.post(LOGIN_URL, json={"email": "nobody@example.com", "password": "secret12345"})
    assert response.status_code == 401
    assert response.json() == INVALID


def test_login_json_inactive_user_returns_401():
    _create_user(active=False)
    response = client.post(LOGIN_URL, json={"email": "user@example.com", "password": "secret12345"})
    assert response.status_code == 401
    assert response.json() == INVALID


def test_login_json_is_case_insensitive():
    _create_user(email="user@example.com")
    response = client.post(LOGIN_URL, json={"email": "  USER@EXAMPLE.COM ", "password": "secret12345"})
    assert response.status_code == 200


def test_login_json_strips_whitespace_from_email():
    _create_user(email="user@example.com", password="secret12345")
    response = client.post(
        LOGIN_URL,
        json={"email": " user@example.com ", "password": "secret12345"},
    )
    assert response.status_code == 200


def test_login_json_preserves_password_whitespace():
    _create_user(email="spaces@example.com", password=" secret12345 ")
    response = client.post(
        LOGIN_URL,
        json={"email": "spaces@example.com", "password": " secret12345 "},
    )
    assert response.status_code == 200

    response = client.post(
        LOGIN_URL,
        json={"email": "spaces@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401


def test_login_json_rejects_invalid_payload():
    response = client.post(LOGIN_URL, json={"email": "not-an-email", "password": ""})
    assert response.status_code == 422


def test_login_json_rejects_malformed_json():
    response = client.post(
        LOGIN_URL,
        content='{"email":',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422


def test_login_json_rejects_password_over_128_chars():
    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "x" * 129},
    )
    assert response.status_code == 422


def test_refresh_cookie_is_secure_in_production(monkeypatch):
    from identity_api.config import settings as identity_settings
    monkeypatch.setattr(identity_settings, "environment", "production")
    _create_user()
    response = client.post(LOGIN_URL, json={"email": "user@example.com", "password": "secret12345"})
    assert "secure" in response.headers["set-cookie"].lower()


def test_refresh_jti_is_unique_across_logins():
    _create_user()
    first = client.post(LOGIN_URL, json={"email": "user@example.com", "password": "secret12345"})
    second = client.post(LOGIN_URL, json={"email": "user@example.com", "password": "secret12345"})
    assert _claims(first.cookies["refresh_token"])["jti"] != _claims(second.cookies["refresh_token"])["jti"]
```

Adicionar `_claims` igual ao `test_security.py`.

- [ ] **Step 2: Rodar os testes e verificar falha**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_auth.py -q
```

Expected: FAIL com `404` nas rotas de auth.

- [ ] **Step 3: Criar `routes/auth.py` com o endpoint JSON**

Implementar em `identity_api/routes/auth.py` com os imports:

```python
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from linx_shared.db.base import get_db
from linx_shared.models.user import User
from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from identity_api.config import settings as identity_settings
from identity_api.security import (
    ACCESS_TOKEN_TTL,
    DUMMY_PASSWORD_HASH,
    REFRESH_TOKEN_TTL,
    create_access_token,
    create_refresh_token,
    verify_password,
)

logger = logging.getLogger(__name__)
```

E o router:

```python
router = APIRouter(prefix="/api/v1/auth", tags=["Auth"])

REFRESH_COOKIE_NAME = "refresh_token"
REFRESH_COOKIE_PATH = "/api/v1/auth"
INVALID_CREDENTIALS = "Invalid email or password"
AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}

class LoginRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    email: EmailStr
    # Senha é significativa: não herda o strip do model_config.
    password: Annotated[
        str, StringConstraints(strip_whitespace=False)
    ] = Field(min_length=1, max_length=128)

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
```

`_authenticate`:

```python
def _authenticate(email: str, password: str, db: Session) -> User:
    normalized = email.strip().lower()
    user = db.scalar(
        select(User).where(func.lower(User.email) == normalized)
    )
    candidate = password if len(password) <= 128 else ""
    valid = verify_password(
        candidate,
        user.password_hash if user else DUMMY_PASSWORD_HASH,
    )
    if user is None or not valid or not user.is_active:
        logger.info("auth.login_failed")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_CREDENTIALS,
            headers=AUTH_HEADERS,
        )
    return user
```

`_issue_session`:

```python
def _issue_session(user: User, response: Response) -> TokenResponse:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=create_refresh_token(user),
        max_age=int(REFRESH_TOKEN_TTL.total_seconds()),
        httponly=True,
        secure=identity_settings.environment.strip().lower() == "production",
        samesite="lax",
        path=REFRESH_COOKIE_PATH,
    )
    logger.info("auth.login_succeeded user_id=%s", user.id)
    return TokenResponse(
        access_token=create_access_token(user),
        token_type="bearer",
        expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
    )
```

Handler:

```python
@router.post(
    "/login",
    response_model=TokenResponse,
    responses={401: {"description": "Invalid credentials"}},
)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> TokenResponse:
    user = _authenticate(payload.email, payload.password, db)
    return _issue_session(user, response)
```

- [ ] **Step 4: Incluir o router público em `main.py`**

Adicionar:

```python
from identity_api.routes.auth import router as auth_router
```

E incluir **sem** `dependencies=auth`:

```python
application.include_router(auth_router)
```

Manter os demais `include_router(..., dependencies=auth)`.

- [ ] **Step 5: Rodar os testes e verificar sucesso**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_auth.py tests/test_auth_all_routers.py -q
```

Expected: PASS. Rotas de auth sem `X-Service-Token`; demais routers continuam `401` sem token.

- [ ] **Step 6: Commit**

```bash
git add linx_core/services/identity_api/src/identity_api/routes/auth.py \
  linx_core/services/identity_api/src/identity_api/main.py \
  linx_core/services/identity_api/tests/test_auth.py
git commit -m "feat(identity_api): adiciona POST /auth/login JSON (#74)"
```

---

### Task 4: Endpoint form `/api/v1/auth/token`

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/routes/auth.py`
- Modify: `linx_core/services/identity_api/tests/test_auth.py`

**Interfaces:**
- Consumes: `_authenticate` e `_issue_session` da Task 3.
- Produces: `POST /api/v1/auth/token` com `OAuth2PasswordRequestForm` (`username` = e-mail), mesmo contrato de sucesso do `/login`. Campos ausentes/vazios: `422`; credenciais inválidas/oversized: `401`.

- [ ] **Step 1: Escrever testes que falham**

Adicionar em `tests/test_auth.py`:

```python
def test_token_form_returns_same_contract():
    _create_user()
    response = client.post(
        TOKEN_URL,
        data={"username": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 200
    assert response.json()["token_type"] == "bearer"
    assert response.json()["expires_in"] == 900
    assert "refresh_token" not in response.json()
    assert "refresh_token" in response.cookies
    assert (
        jwt.get_unverified_header(response.json()["access_token"])["alg"]
        == "RS256"
    )
    assert (
        jwt.get_unverified_header(response.cookies["refresh_token"])["alg"]
        == "RS256"
    )


def test_token_form_wrong_password_returns_401():
    _create_user()
    response = client.post(
        TOKEN_URL,
        data={"username": "user@example.com", "password": "wrong"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers


def test_token_form_unknown_email_returns_401():
    response = client.post(
        TOKEN_URL,
        data={"username": "nobody@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_token_form_inactive_user_returns_401():
    _create_user(active=False)
    response = client.post(
        TOKEN_URL,
        data={"username": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_token_form_preserves_password_whitespace():
    _create_user(email="spaces@example.com", password=" secret12345 ")
    response = client.post(
        TOKEN_URL,
        data={"username": "spaces@example.com", "password": " secret12345 "},
    )
    assert response.status_code == 200

    response = client.post(
        TOKEN_URL,
        data={"username": "spaces@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401


def test_token_form_empty_password_returns_422():
    response = client.post(
        TOKEN_URL,
        data={"username": "user@example.com", "password": ""},
    )
    assert response.status_code == 422


def test_token_form_password_over_128_returns_401():
    _create_user()
    response = client.post(
        TOKEN_URL,
        data={"username": "user@example.com", "password": "x" * 129},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_token_form_missing_fields_returns_422():
    response = client.post(TOKEN_URL, data={})
    assert response.status_code == 422


def test_token_form_malformed_email_returns_401():
    response = client.post(
        TOKEN_URL,
        data={"username": "not-an-email", "password": "secret12345"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_token_form_is_case_insensitive():
    _create_user()
    response = client.post(
        TOKEN_URL,
        data={"username": "  USER@EXAMPLE.COM ", "password": "secret12345"},
    )
    assert response.status_code == 200
```

- [ ] **Step 2: Rodar os testes e verificar falha**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_auth.py -q
```

Expected: FAIL com `404` em `/api/v1/auth/token`.

- [ ] **Step 3: Implementar a rota form**

Adicionar `OAuth2PasswordRequestForm` aos imports de `fastapi.security` e o handler:

```python
@router.post(
    "/token",
    response_model=TokenResponse,
    responses={401: {"description": "Invalid credentials"}},
)
def token(
    response: Response,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
) -> TokenResponse:
    user = _authenticate(form.username, form.password, db)
    return _issue_session(user, response)
```

`response` não tem default e vem antes dos parâmetros com `Depends()` para
respeitar a ordem de argumentos do Python.

- [ ] **Step 4: Rodar os testes e verificar sucesso**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_auth.py tests/test_auth_all_routers.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/identity_api/src/identity_api/routes/auth.py \
  linx_core/services/identity_api/tests/test_auth.py
git commit -m "feat(identity_api): adiciona POST /auth/token OAuth2 form (#74)"
```

---

### Task 5: OpenAPI, envs de deploy e documentação

**Files:**
- Modify: `docs/openapi-stub.json` (regenerado)
- Modify: `linx_core/services/identity_api/tests/test_openapi.py`
- Create: `linx_core/identity_api.env.example`
- Modify: `linx_core/.env.example`
- Modify: `linx_core/docker-compose.yml`
- Create: `infra/kubernetes/linx-jwt-secret.example.env`
- Modify: `infra/kubernetes/linx-secrets.example.env`
- Modify: `infra/kubernetes/base/identity-api.yaml`
- Modify: `.gitignore`
- Modify: `infra/kubernetes/README.md`
- Modify: `linx_core/README.md`
- Modify: `docs/linx_core/README.md`
- Modify: `docs/comunicacao_entre_servicos.md`
- Modify: `middleware/services/client_agent/README.md`

**Interfaces:**
- Consumes: rotas e schemas das Tasks 3 e 4.
- Produces: contrato OpenAPI atualizado, `JWT_PRIVATE_KEY` documentado/passado no Compose e no Secret do Kubernetes.

- [ ] **Step 1: Escrever o teste de OpenAPI que falha**

Adicionar em `tests/test_openapi.py`:

```python
def test_openapi_exposes_auth_routes():
    paths = _openapi()["paths"]
    login = paths["/api/v1/auth/login"]["post"]
    token = paths["/api/v1/auth/token"]["post"]

    assert "application/json" in login["requestBody"]["content"]
    assert "application/x-www-form-urlencoded" in token["requestBody"]["content"]
    for operation in (login, token):
        assert "X-Service-Token" not in {
            parameter["name"] for parameter in operation.get("parameters", [])
        }
```

- [ ] **Step 2: Rodar o teste e verificar falha**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_openapi.py::test_openapi_exposes_auth_routes -q
```

Expected: FAIL enquanto `docs/openapi-stub.json` não for regenerado; o teste de igualdade também falha.

- [ ] **Step 3: Regenerar `docs/openapi-stub.json`**

Run (gera uma chave efêmera só para montar o schema):

```bash
cd linx_core/services/identity_api
DATABASE_URL=postgresql+psycopg://docs:docs@localhost:5432/docs \
RABBITMQ_ADMIN_PASSWORD=docs-admin-pass \
RABBITMQ_TENANT_SECRET=docs-tenant-secret \
JWT_PRIVATE_KEY="$(.venv/bin/python - <<'PY'
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
print(
    key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode().replace("\n", "\\n")
)
PY
)" .venv/bin/python - <<'PY'
import json
from pathlib import Path

from identity_api.main import app

path = Path("../../../docs/openapi-stub.json")
path.write_text(json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n")
PY
```

Expected: arquivo atualizado com `/api/v1/auth/login`, `/api/v1/auth/token`, `LoginRequest` e `TokenResponse`.

- [ ] **Step 4: Rodar os testes de OpenAPI**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_openapi.py -q
```

Expected: PASS, incluindo `test_openapi_stub_file_matches_live_spec`.

- [ ] **Step 5: Documentar e passar a chave no deploy**

Criar `linx_core/identity_api.env.example` com a chave e instruções. Em
`linx_core/.env.example`, **não** adicionar a chave; só apontar para
`identity_api.env.example`.

Em `linx_core/docker-compose.yml`, no serviço `identity_api`, trocar
`env_file: .env` por:

```yaml
    env_file:
      - .env
      - identity_api.env
```

Remover qualquer `JWT_PRIVATE_KEY=${...}` do bloco `environment` do Compose.
Adicionar `linx_core/identity_api.env` ao `.gitignore`.

Criar `infra/kubernetes/linx-jwt-secret.example.env`; **não** adicionar a chave
ao `linx-secrets.example.env`. Em `infra/kubernetes/base/identity-api.yaml`,
adicionar ao `envFrom` **do container principal**:

```yaml
            - secretRef:
                name: linx-jwt-secret
```

Os initContainers `wait-for-db`/`migrate` não devem receber esse Secret.
Adicionar `infra/kubernetes/linx-jwt-secret.env` ao `.gitignore`.

Atualizar `infra/kubernetes/README.md`:

- criar o `linx-jwt-secret` separado do `linx-secrets`;
- documentar que só o container principal do `identity-api` referencia o
  segredo;
- documentar geração/conversão para uma linha e extração da pública:

```bash
openssl pkey -in jwt_private.pem -pubout -out jwt_public.pem
```

- avisar que o `identity_api` não sobe sem a chave, que o par deve ser o mesmo
  de `JWT_PUBLIC_KEY` no `client_agent` e que um par novo exige rollout
  coordenado dos dois serviços.

Atualizar `linx_core/README.md` (e o symlink `docs/linx_core/README.md`):

- incluir `cp identity_api.env.example identity_api.env` no setup;
- adicionar linha na tabela de variáveis: chave privada RSA PEM >= 2048 bits, obrigatória, usada para assinar access/refresh JWT, em env/Secret dedicado;
- mencionar que o `client_agent` precisa da chave pública correspondente;
- documentar geração por ambiente e cutover coordenado; tokens antigos deixam
  de valer quando a chave pública do agente muda.

Atualizar `docs/comunicacao_entre_servicos.md`: adicionar linha de
`JWT_PRIVATE_KEY` na tabela de variáveis, dono `identity_api`, em
`identity_api.env`/`linx-jwt-secret`.

Atualizar `middleware/services/client_agent/README.md`: deixar explícito que
`JWT_PUBLIC_KEY` deve ser a chave pública correspondente ao `JWT_PRIVATE_KEY`
do `identity_api`, gerada por ambiente, e que a troca do par exige rollout
coordenado dos dois serviços.

- [ ] **Step 6: Rodar lint, mypy e suíte completa**

Run:

```bash
cd linx_core
poetry -C services/identity_api run black --check src tests
poetry -C services/identity_api run isort --check-only src tests
poetry -C services/identity_api run flake8 src tests
poetry -C services/identity_api run mypy src tests
```

Expected: todos PASS.

Com um Postgres de teste:

```bash
docker run --rm -d --name linx-74-pg \
  -e POSTGRES_USER=linx -e POSTGRES_PASSWORD=ci-db-pass \
  -e POSTGRES_DB=linx -p 55432:5432 postgres:15-alpine
export DATABASE_URL=postgresql+psycopg://linx:ci-db-pass@localhost:55432/linx
poetry -C services/identity_api run alembic -c ../../alembic.ini upgrade head
poetry -C services/identity_api run pytest --cov=src --cov-report=term-missing
docker stop linx-74-pg
```

Expected: todos os testes do `identity_api` passando, cobertura compatível com o CI (`>=70%`).

- [ ] **Step 7: Verificação manual do fluxo**

Com o `identity_api` rodando e `JWT_PRIVATE_KEY` configurada no ambiente:

```bash
# criar usuário (rota protegida por X-Service-Token)
curl -i -X POST http://localhost:8000/api/v1/user \
  -H "X-Service-Token: $SERVICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"email":"login74@example.com","password":"secret12345"}'

# login JSON
curl -i -c /tmp/linx74.cookies -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"login74@example.com","password":"secret12345"}'

# login form
curl -i -X POST http://localhost:8000/api/v1/auth/token \
  -d 'username=login74@example.com&password=secret12345'
```

Expected: `200` nos dois logins, `Set-Cookie` com `HttpOnly`/`SameSite=Lax`/`Path=/api/v1/auth`, access token decodificável com `exp-iat=900` e refresh com `exp-iat=604800`.

- [ ] **Step 8: Commit**

```bash
git add docs/openapi-stub.json \
  linx_core/services/identity_api/tests/test_openapi.py \
  linx_core/identity_api.env.example \
  linx_core/.env.example \
  linx_core/docker-compose.yml \
  infra/kubernetes/linx-jwt-secret.example.env \
  infra/kubernetes/linx-secrets.example.env \
  infra/kubernetes/base/identity-api.yaml \
  .gitignore \
  infra/kubernetes/README.md \
  linx_core/README.md \
  docs/linx_core/README.md \
  docs/comunicacao_entre_servicos.md \
  middleware/services/client_agent/README.md
git commit -m "docs(identity_api): documenta JWT_PRIVATE_KEY e OpenAPI do login (#74)"
```

---

### Task 6: Registrar spec e plano da issue

**Files:**
- Create: `docs/superpowers/specs/2026-11-29-issue-74-oauth2-password-flow-design.md`
- Create: `docs/superpowers/plans/2026-11-29-issue-74-oauth2-password-flow.md`

**Interfaces:**
- Consumes: decisões aprovadas na Fase 2.
- Produces: documentação versionada da issue #74.

- [ ] **Step 1: Adicionar apenas os dois documentos desta issue**

```bash
git add docs/superpowers/specs/2026-11-29-issue-74-oauth2-password-flow-design.md \
  docs/superpowers/plans/2026-11-29-issue-74-oauth2-password-flow.md
```

- [ ] **Step 2: Commit**

```bash
git commit -m "docs(identity_api): registra spec e plano do login OAuth2 (#74)"
```

---

## Verificação final da branch

- [ ] `git status --short` sem arquivos alheios stageados.
- [ ] `git diff origin/develop --stat` contém apenas arquivos desta issue.
- [ ] Os 5 docs pendentes de outras issues continuam untracked e fora dos commits.
- [ ] `poetry -C linx_core/services/identity_api run pytest` completo passa.
- [ ] Lint/mypy passam.
- [ ] `docs/openapi-stub.json` igual a `app.openapi()`.
- [ ] PR descreve: contrato JSON/form, RS256, cookie, fail-fast, riscos de rollout, que JWT ainda não autoriza as rotas REST, que a UI fica sem `permissions` até o RBAC (#77) e que o `client_agent` ainda não rejeita `type=refresh`.

## Follow-ups (fora do escopo desta issue)

- Abrir issue para o `client_agent` rejeitar `type != "access"` (#83 follow-up).
- Fechar/reclassificar #75 como superseded pelo argon2id existente, com aval
  humano.
- Rate limiting de `/auth/login` e `/auth/token` continua em #79.
