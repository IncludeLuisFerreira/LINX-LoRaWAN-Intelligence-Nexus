# #76 — `POST /api/v1/auth/refresh` Implementation Plan

> **For agentic workers:** executar as tarefas em ordem. Cada tarefa tem ciclo
> de teste próprio.
> **Regra do usuário:** nenhum `git commit`/`push`/`merge` até autorização
> explícita. Este plano não contém passos de commit.

**Goal:** validar o cookie `refresh_token` e emitir um novo access token RS256
de 15 minutos.

**Architecture:** helper de decode em `security.py` com chave pública derivada
e cacheada; rota pública em `routes/auth.py` reutilizando um helper de resposta
extraído do login; sem rotação de cookie.

**Tech Stack:** Python 3.12, FastAPI 0.141, PyJWT 2.10+, cryptography,
SQLAlchemy, pytest.

**Spec:** `docs/superpowers/specs/2026-12-01-issue-76-auth-refresh-design.md`

## Global Constraints

- Sem `python-jose`; usar `pyjwt[crypto]`.
- RS256 apenas; `algorithms=["RS256"]`.
- Access TTL: 900 s. Refresh TTL: 604800 s (já existente).
- Prefixo `/api/v1`.
- Cookie: `refresh_token`, `HttpOnly`, `Path=/api/v1/auth`, `SameSite=Lax`.
- `401` uniforme: `{"detail": "Invalid refresh token"}` +
  `WWW-Authenticate: Bearer`.
- Sem `Set-Cookie` no sucesso e no `401`.
- Sem migration, sem env nova, sem `JWT_PUBLIC_KEY`.
- Linha máxima 79; black/isort/flake8/mypy.
- Cobertura mínima 70%.
- Postgres de teste em porta alternativa `55432`, sem tocar em `sga_*`.

## Review Focus

1. Cookie ausente → `401` JSON, nunca `422`/`500`.
2. Access token usado como refresh → `401`, nunca aceito.
3. Token expirado/adulterado/HS256 → `401`, nunca `500`.
4. `sub` inválido, usuário inexistente ou inativo → `401` uniforme, sem vazar
   estado.
5. Sucesso → sem rotação de cookie, sem refresh no corpo, com `no-store`.

## Preconditions — Worktree e ambiente

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx
git fetch origin
git worktree add ../Linx-76-auth-refresh -b feat/76-auth-refresh origin/develop
cd ../Linx-76-auth-refresh
git merge-base --is-ancestor origin/develop HEAD && echo "base OK"
cd linx_core/services/identity_api && poetry install
```

Postgres descartável:

```bash
ss -ltn | grep ':55432' || true
docker run -d --rm --name linx-76-postgres \
  -e POSTGRES_USER=linx \
  -e POSTGRES_PASSWORD=ci-db-pass \
  -e POSTGRES_DB=linx \
  -p 55432:5432 postgres:15-alpine
until docker exec linx-76-postgres pg_isready -U linx -d linx; do sleep 1; done

export DATABASE_URL='postgresql+psycopg://linx:ci-db-pass@localhost:55432/linx'
export RABBITMQ_AMQP_URL='amqp://linx:ci-db-pass@localhost:5672/'
export RABBITMQ_ADMIN_PASSWORD='ci-rabbit-admin-pass'
export RABBITMQ_TENANT_SECRET='ci-rabbit-tenant-secret'
export JWT_PRIVATE_KEY="$(openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 2>/dev/null)"

cd linx_core/services/identity_api
poetry run alembic -c ../../alembic.ini upgrade head
```

## Task 1: Decode do refresh em `security.py`

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/security.py`
- Test: `linx_core/services/identity_api/tests/test_security.py`

**Interfaces:**
- Consumes: `identity_settings.jwt_private_key`, `JWT_ALGORITHM`,
  `REFRESH_TOKEN_TYPE`
- Produces: `_jwt_public_key() -> str` (cacheada),
  `decode_refresh_token(token: str) -> UUID` (levanta `ValueError`)

- [ ] **Step 1: Escrever os testes que falham**

Adicionar em `tests/test_security.py`:

```python
def test_decode_refresh_token_returns_subject_uuid():
    user = _user()
    assert decode_refresh_token(create_refresh_token(user)) == user.id


def test_decode_refresh_token_rejects_access_token():
    with pytest.raises(ValueError):
        decode_refresh_token(create_access_token(_user()))


def test_decode_refresh_token_rejects_expired_token():
    with pytest.raises(ValueError):
        decode_refresh_token(expired_token)


def test_decode_refresh_token_rejects_token_without_exp():
    with pytest.raises(ValueError):
        decode_refresh_token(token_without_exp)


def test_decode_refresh_token_rejects_token_signed_with_other_key():
    with pytest.raises(ValueError):
        decode_refresh_token(other_key_token)


def test_decode_refresh_token_rejects_hs256_token():
    with pytest.raises(ValueError):
        decode_refresh_token(hs256_token)


def test_decode_refresh_token_rejects_non_uuid_subject():
    with pytest.raises(ValueError):
        decode_refresh_token(token_with_bad_subject)


def test_jwt_public_key_is_cached():
    from identity_api import security

    security._jwt_public_key.cache_clear()
    assert security._jwt_public_key() is security._jwt_public_key()
```

- [ ] **Step 2: Rodar e confirmar falha**

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_security.py -v
```

Esperado: `ImportError`/`AttributeError` para `decode_refresh_token`.

- [ ] **Step 3: Implementar em `security.py`**

```python
@lru_cache(maxsize=1)
def _jwt_public_key() -> str:
    """Deriva e memoiza a chave pública correspondente à privada."""
    private_key = serialization.load_pem_private_key(
        identity_settings.jwt_private_key.encode("utf-8"),
        password=None,
    )
    return (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )


def decode_refresh_token(token: str) -> UUID:
    """Valida um refresh token RS256 e devolve o UUID do sujeito."""
    try:
        claims = jwt.decode(
            token,
            _jwt_public_key(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["exp", "sub", "type"]},
        )
    except jwt.InvalidTokenError as exc:
        raise ValueError("invalid refresh token") from exc

    if claims.get("type") != REFRESH_TOKEN_TYPE:
        raise ValueError("invalid refresh token")

    subject = claims.get("sub")
    if not isinstance(subject, str):
        raise ValueError("invalid refresh token")

    try:
        return UUID(subject)
    except ValueError as exc:
        raise ValueError("invalid refresh token") from exc
```

- [ ] **Step 4: Rodar e confirmar sucesso**

```bash
poetry run pytest tests/test_security.py -v
```

- [ ] **Step 5: Lint do módulo**

```bash
poetry run black --check src tests
poetry run isort --check-only src tests
poetry run flake8 src tests
poetry run mypy src tests
```

## Task 2: Rota `POST /api/v1/auth/refresh`

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/routes/auth.py`
- Test: `linx_core/services/identity_api/tests/test_auth.py`

**Interfaces:**
- Consumes: `decode_refresh_token`, `create_access_token`,
  `ACCESS_TOKEN_TTL`, `TokenResponse`
- Produces: `INVALID_REFRESH_TOKEN`, `_refresh_unauthorized() -> NoReturn`,
  `_token_response(user, response) -> TokenResponse`, rota `refresh`

- [ ] **Step 1: Escrever os testes de integração**

Adicionar em `tests/test_auth.py` os casos listados na spec:

1. `test_refresh_returns_new_access_token`
2. `test_refresh_without_cookie_returns_401`
3. `test_refresh_with_invalid_token_returns_401`
4. `test_refresh_with_access_token_returns_401`
5. `test_refresh_with_expired_token_returns_401`
6. `test_refresh_with_unknown_user_returns_401`
7. `test_refresh_with_malformed_subject_returns_401`
8. `test_refresh_inactive_user_returns_401`
9. `test_refresh_uses_current_user_state`
10. `test_refresh_does_not_require_service_token`

- [ ] **Step 2: Rodar e confirmar falha**

```bash
poetry run pytest tests/test_auth.py -v
```

- [ ] **Step 3: Implementar em `routes/auth.py`**

```python
INVALID_REFRESH_TOKEN = "Invalid refresh token"


def _refresh_unauthorized() -> NoReturn:
    logger.info("auth.refresh_failed")
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=INVALID_REFRESH_TOKEN,
        headers=AUTH_HEADERS,
    )


def _token_response(user: User, response: Response) -> TokenResponse:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return TokenResponse(
        access_token=create_access_token(user),
        token_type="bearer",
        expires_in=int(ACCESS_TOKEN_TTL.total_seconds()),
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    responses={401: {"description": "Invalid refresh token"}},
)
def refresh(
    response: Response,
    refresh_token: Annotated[str | None, Cookie()] = None,
    db: Session = Depends(get_db),
) -> TokenResponse:
    if not refresh_token:
        _refresh_unauthorized()

    try:
        user_id = decode_refresh_token(refresh_token)
    except ValueError:
        _refresh_unauthorized()

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        _refresh_unauthorized()

    token_response = _token_response(user, response)
    logger.info("auth.refresh_succeeded user_id=%s", user.id)
    return token_response
```

Não chamar `create_refresh_token` nem `set_cookie` na rota de refresh.

- [ ] **Step 4: Rodar e confirmar sucesso**

```bash
poetry run pytest tests/test_auth.py tests/test_security.py -v
```

- [ ] **Step 5: Lint**

```bash
poetry run black --check src tests
poetry run isort --check-only src tests
poetry run flake8 src tests
poetry run mypy src tests
```

## Task 3: OpenAPI e stub

**Files:**
- Modify: `linx_core/services/identity_api/tests/test_openapi.py`
- Modify: `docs/openapi-stub.json`

- [ ] **Step 1: Escrever o teste**

```python
def test_openapi_exposes_refresh_route():
    paths = _openapi()["paths"]
    refresh = paths["/api/v1/auth/refresh"]["post"]

    parameters = {
        parameter["name"]: parameter
        for parameter in refresh.get("parameters", [])
    }
    assert parameters["refresh_token"]["in"] == "cookie"
    assert "X-Service-Token" not in parameters
    assert "401" in refresh["responses"]
    assert refresh["responses"]["200"]["content"]["application/json"]
```

- [ ] **Step 2: Rodar e confirmar falha**

```bash
poetry run pytest tests/test_openapi.py -v
```

- [ ] **Step 3: Regenerar `docs/openapi-stub.json`**

```bash
poetry run python - <<'PY'
import json
from pathlib import Path

from identity_api.main import app

path = Path("../../../docs/openapi-stub.json")
path.write_text(json.dumps(app.openapi(), indent=2) + "\n")
PY
```

- [ ] **Step 4: Rodar e confirmar sucesso**

```bash
poetry run pytest tests/test_openapi.py -v
```

## Task 4: Validação completa

- [ ] **Step 1: Suíte completa com cobertura**

```bash
poetry run pytest --cov=src --cov-report=term-missing --cov-fail-under=70
```

- [ ] **Step 2: Lint e type-check completos**

```bash
poetry run black --check src tests
poetry run isort --check-only src tests
poetry run flake8 src tests
poetry run mypy src tests
```

- [ ] **Step 3: Revisar diff e estado**

```bash
git status --short
git diff --stat
git diff -- linx_core/services/identity_api docs/openapi-stub.json docs/superpowers
```

- [ ] **Step 4: Derrubar o Postgres descartável**

```bash
docker stop linx-76-postgres
```

- [ ] **Step 5: Apresentar resultado e pedir autorização de commit**

Informar arquivos alterados, comandos/resultados reais, cobertura e
pendências. Não executar `git add`/`commit` antes da autorização.
