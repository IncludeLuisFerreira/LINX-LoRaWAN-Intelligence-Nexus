# Follow-ups de JWT e rehash da issue #325 — Plano de Implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Adicionar `iss`/`aud` aos JWTs e validação estrita no `identity_api` e `telemetry_consumer`, além de rehash de senha no login.

**Architecture:** O `identity_api` passa a emitir três audiências fixas (access, refresh, ticket WS) e a exigir `exp`/`sub`/`type`/`iss`/`aud` na validação. O `telemetry_consumer` valida a audiência do ticket WS. O `_authenticate` do `identity_api` rehasha senhas com parâmetros argon2id antigos. `client_agent`/`agent_bridge` ficam intocados por estarem depreciados.

**Tech Stack:** Python 3.12, FastAPI 0.141.x, PyJWT 2.10.x, argon2-cffi 25.1.x, pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-issue-325-auth-followups-design.md`

## Global Constraints

- Emissor fixo: `linx-identity-api`.
- Audiências fixas: access `linx-platform`, refresh `linx-identity-api`, ticket WS `linx-telemetry`.
- Claims obrigatórias: `exp`, `sub`, `type`, `iss`, `aud`; ticket WS também `app_id`.
- Não alterar `middleware/services/client_agent` nem `linx_core/services/agent_bridge`.
- Não alterar TTLs, fluxo de refresh ou formato do cookie.
- Commits em português, Conventional Commits, com `(#325)`.
- `git add` explícito por arquivo; nunca `git add .`.
- Se o `.venv` do serviço não existir no worktree, rodar `poetry install` dentro do serviço antes dos testes.

## Review Focus

- Access token assinado sem `exp`: deve retornar `401`, não autenticar (Task 1).
- Refresh token com `aud` de access: deve retornar `401` (Task 1).
- Ticket WS com assinatura válida mas `aud` errada/ausente: deve fechar com `4401` (Task 3).
- Login com hash argon2id de parâmetros antigos: deve autenticar e regravar o hash (Task 2).
- Cookie de refresh emitido antes do deploy (sem `iss`/`aud`): deve retornar `401` e exigir novo login (Task 1).

---

### Task 0: Registrar desenho e plano

**Files:**
- Create: `docs/superpowers/specs/2026-12-04-issue-325-auth-followups-design.md`
- Create: `docs/superpowers/plans/2026-12-04-issue-325-auth-followups.md`

**Interfaces:**
- Consumes: nada.
- Produces: documentação aprovada da issue.

- [ ] **Step 1: Conferir os arquivos e commitar**

Run:

```bash
git status --short
git diff --check
git add docs/superpowers/specs/2026-12-04-issue-325-auth-followups-design.md \
  docs/superpowers/plans/2026-12-04-issue-325-auth-followups.md
git commit -m "docs(superpowers): registra desenho e plano da #325 (#325)"
```

Expected: commit criado apenas com os dois arquivos de documentação.

---

### Task 1: Emitir e validar `iss`/`aud` no `identity_api`

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/security.py:81-156,219-231`
- Test: `linx_core/services/identity_api/tests/test_security.py`
- Test: `linx_core/services/identity_api/tests/test_control_plane_auth.py`
- Test: `linx_core/services/identity_api/tests/test_auth.py`

**Interfaces:**
- Consumes: `User`, `PasswordHasher`, `jwt.encode/decode`, settings existentes.
- Produces:
  - `JWT_ISSUER = "linx-identity-api"`
  - `ACCESS_TOKEN_AUDIENCE = "linx-platform"`
  - `REFRESH_TOKEN_AUDIENCE = "linx-identity-api"`
  - `WS_TICKET_AUDIENCE = "linx-telemetry"`
  - `decode_access_token(token: str) -> dict[str, Any]` passa a exigir `exp`/`sub`/`type`/`iss`/`aud`.
  - `decode_refresh_token(token: str) -> UUID` passa a exigir `iss`/`aud` de refresh.

- [ ] **Step 1: Atualizar helpers e escrever testes falhando em `test_security.py`**

Adicionar aos imports de `identity_api.security`:

```python
ACCESS_TOKEN_AUDIENCE,
JWT_ISSUER,
REFRESH_TOKEN_AUDIENCE,
WS_TICKET_AUDIENCE,
create_ws_ticket,
```

Alterar `_encode_refresh` para aceitar emissor/audiência e incluí-los por padrão:

```python
def _encode_refresh(
    subject: str,
    *,
    token_type: str = "refresh",
    expires_in: int = 604800,
    include_exp: bool = True,
    issuer: str | None = JWT_ISSUER,
    audience: str | None = REFRESH_TOKEN_AUDIENCE,
) -> str:
    now = _now()
    claims: dict = {
        "sub": subject,
        "type": token_type,
        "jti": str(uuid4()),
        "iat": now,
    }
    if issuer is not None:
        claims["iss"] = issuer
    if audience is not None:
        claims["aud"] = audience
    if include_exp:
        claims["exp"] = now + expires_in
    return jwt.encode(claims, settings.jwt_private_key, algorithm="RS256")
```

Adicionar os testes:

```python
def test_access_token_claims_include_issuer_and_audience():
    claims = _claims(create_access_token(_user()))
    assert claims["iss"] == JWT_ISSUER
    assert claims["aud"] == ACCESS_TOKEN_AUDIENCE


def test_refresh_token_claims_include_issuer_and_audience():
    claims = _claims(create_refresh_token(_user()))
    assert claims["iss"] == JWT_ISSUER
    assert claims["aud"] == REFRESH_TOKEN_AUDIENCE


def test_ws_ticket_claims_include_issuer_and_audience():
    claims = _claims(create_ws_ticket(_user(), "app-1"))
    assert claims["iss"] == JWT_ISSUER
    assert claims["aud"] == WS_TICKET_AUDIENCE


@pytest.mark.parametrize(
    "issuer,audience",
    [
        (None, REFRESH_TOKEN_AUDIENCE),
        ("other-issuer", REFRESH_TOKEN_AUDIENCE),
        (JWT_ISSUER, ACCESS_TOKEN_AUDIENCE),
        (JWT_ISSUER, None),
    ],
    ids=["missing-iss", "wrong-iss", "access-audience", "missing-aud"],
)
def test_decode_refresh_token_rejects_invalid_issuer_or_audience(
    issuer, audience
):
    token = _encode_refresh(
        str(uuid4()), issuer=issuer, audience=audience
    )
    with pytest.raises(ValueError):
        decode_refresh_token(token)
```

- [ ] **Step 2: Atualizar helper e escrever testes falhando em `test_control_plane_auth.py`**

Adicionar aos imports de `identity_api.security`:

```python
ACCESS_TOKEN_AUDIENCE,
JWT_ISSUER,
REFRESH_TOKEN_AUDIENCE,
WS_TICKET_AUDIENCE,
```

Substituir `_access_token` por uma versão com claims válidas por padrão:

```python
def _access_token(
    claims: dict | None = None, *, omit: tuple[str, ...] = ()
) -> str:
    payload = {
        "sub": str(uuid4()),
        "type": "access",
        "iss": JWT_ISSUER,
        "aud": ACCESS_TOKEN_AUDIENCE,
        "exp": int(time.time()) + 60,
        **(claims or {}),
    }
    for name in omit:
        payload.pop(name, None)
    return jwt.encode(
        payload,
        identity_settings.jwt_private_key,
        algorithm="RS256",
    )
```

Adicionar os testes:

```python
@pytest.mark.parametrize(
    "claims,omit",
    [
        ({"type": "access"}, ("exp",)),
        ({"type": "access"}, ("iss",)),
        ({"type": "access"}, ("aud",)),
        ({"type": "access", "iss": "other-issuer"}, ()),
        ({"type": "access", "aud": REFRESH_TOKEN_AUDIENCE}, ()),
    ],
    ids=[
        "missing-exp",
        "missing-iss",
        "missing-aud",
        "wrong-iss",
        "wrong-aud",
    ],
)
def test_access_token_requires_valid_issuer_audience_and_exp(
    claims, omit
):
    user = _create_user(email=f"claims-{uuid4()}@example.com")
    token = _access_token({"sub": user["id"], **claims}, omit=omit)

    response = client.get(TENANT_URL, headers=_auth_header(token))

    assert response.status_code == 401
```

No teste `test_ws_ticket_is_scoped_to_user_and_app`, adicionar:

```python
    assert claims["iss"] == JWT_ISSUER
    assert claims["aud"] == WS_TICKET_AUDIENCE
```

- [ ] **Step 3: Atualizar helper e testes de refresh em `test_auth.py`**

Adicionar aos imports de `identity_api.security`:

```python
ACCESS_TOKEN_AUDIENCE,
JWT_ISSUER,
REFRESH_TOKEN_AUDIENCE,
```

Alterar `_encode_refresh` para incluir `iss`/`aud` por padrão:

```python
def _encode_refresh(
    subject: str,
    *,
    expires_in: int = 604800,
    token_type: str = "refresh",
    issuer: str | None = JWT_ISSUER,
    audience: str | None = REFRESH_TOKEN_AUDIENCE,
) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    claims: dict = {
        "sub": subject,
        "type": token_type,
        "jti": str(uuid4()),
        "iat": now,
        "exp": now + expires_in,
    }
    if issuer is not None:
        claims["iss"] = issuer
    if audience is not None:
        claims["aud"] = audience
    return jwt.encode(claims, settings.jwt_private_key, algorithm="RS256")
```

Adicionar asserções em `test_login_json_returns_access_and_sets_refresh_cookie`:

```python
    assert access["iss"] == JWT_ISSUER
    assert access["aud"] == ACCESS_TOKEN_AUDIENCE
    assert refresh["iss"] == JWT_ISSUER
    assert refresh["aud"] == REFRESH_TOKEN_AUDIENCE
```

Adicionar o teste:

```python
@pytest.mark.parametrize(
    "issuer,audience",
    [
        (None, REFRESH_TOKEN_AUDIENCE),
        ("other-issuer", REFRESH_TOKEN_AUDIENCE),
        (JWT_ISSUER, ACCESS_TOKEN_AUDIENCE),
        (JWT_ISSUER, None),
    ],
    ids=["missing-iss", "wrong-iss", "access-audience", "missing-aud"],
)
def test_refresh_with_invalid_issuer_or_audience_returns_401(
    issuer, audience
):
    user = _create_user()
    token = _encode_refresh(
        user["id"], issuer=issuer, audience=audience
    )

    _assert_refresh_unauthorized(_post_refresh(token))
```

- [ ] **Step 4: Rodar os testes para confirmar que falham**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_security.py tests/test_control_plane_auth.py tests/test_auth.py -q
```

Expected: FAIL nos novos testes (claims `iss`/`aud` ausentes ou tokens inválidos aceitos).

- [ ] **Step 5: Implementar constantes, emissão e validação em `security.py`**

Adicionar após `REFRESH_TOKEN_TTL`:

```python
JWT_ISSUER = "linx-identity-api"
ACCESS_TOKEN_AUDIENCE = "linx-platform"
REFRESH_TOKEN_AUDIENCE = "linx-identity-api"
WS_TICKET_AUDIENCE = "linx-telemetry"
REQUIRED_TOKEN_CLAIMS = ["exp", "sub", "type", "iss", "aud"]
```

Alterar `_encode_token` e as três funções de criação:

```python
def _encode_token(claims: dict, ttl: timedelta, audience: str) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    return jwt.encode(
        {
            **claims,
            "iss": JWT_ISSUER,
            "aud": audience,
            "iat": now,
            "exp": now + int(ttl.total_seconds()),
        },
        identity_settings.jwt_private_key,
        algorithm=JWT_ALGORITHM,
    )
```

- `create_access_token`: passar `ACCESS_TOKEN_AUDIENCE`.
- `create_refresh_token`: passar `REFRESH_TOKEN_AUDIENCE`.
- `create_ws_ticket`: passar `WS_TICKET_AUDIENCE`.

Alterar `decode_refresh_token`:

```python
        claims = jwt.decode(
            token,
            JWT_PUBLIC_KEY,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=REFRESH_TOKEN_AUDIENCE,
            options={"require": REQUIRED_TOKEN_CLAIMS},
        )
```

Alterar `decode_access_token`:

```python
        claims = jwt.decode(
            token,
            JWT_PUBLIC_KEY,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=ACCESS_TOKEN_AUDIENCE,
            options={"require": REQUIRED_TOKEN_CLAIMS},
        )
```

- [ ] **Step 6: Rodar a suíte do `identity_api`**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest -q
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add linx_core/services/identity_api/src/identity_api/security.py \
  linx_core/services/identity_api/tests/test_security.py \
  linx_core/services/identity_api/tests/test_control_plane_auth.py \
  linx_core/services/identity_api/tests/test_auth.py
git commit -m "fix(identity_api): valida iss/aud e claims nos JWTs (#325)"
```

---

### Task 2: Rehash de senha no login

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/security.py:73-78`
- Modify: `linx_core/services/identity_api/src/identity_api/routes/auth.py:11-37,91-118`
- Test: `linx_core/services/identity_api/tests/test_auth.py`

**Interfaces:**
- Consumes: `password_hasher`, `hash_password`, `User`, `Session`.
- Produces: `password_needs_rehash(password_hash: str) -> bool`.

- [ ] **Step 1: Escrever testes falhando em `test_auth.py`**

Adicionar imports:

```python
from argon2 import PasswordHasher
from sqlalchemy import text

from identity_api.security import verify_password
```

Adicionar helpers e testes:

```python
WEAK_HASHER = PasswordHasher(
    time_cost=1, memory_cost=8, parallelism=1
)


def _set_password_hash(connection, user_id, password_hash: str) -> None:
    connection.execute(
        text(
            'UPDATE "user" SET password_hash = :hash WHERE id = :id'
        ),
        {"hash": password_hash, "id": user_id},
    )


def _get_password_hash(connection, user_id) -> str:
    return connection.execute(
        text('SELECT password_hash FROM "user" WHERE id = :id'),
        {"id": user_id},
    ).scalar_one()


def test_login_rehashes_outdated_password_hash(db_connection):
    user = _create_user()
    weak_hash = WEAK_HASHER.hash("secret12345")
    _set_password_hash(db_connection, UUID(user["id"]), weak_hash)

    response = client.post(
        LOGIN_URL,
        json={"email": user["email"], "password": "secret12345"},
    )

    assert response.status_code == 200
    stored = _get_password_hash(db_connection, UUID(user["id"]))
    assert stored != weak_hash
    assert stored.startswith("$argon2id$")
    assert verify_password("secret12345", stored)


def test_token_form_rehashes_outdated_password_hash(db_connection):
    user = _create_user()
    weak_hash = WEAK_HASHER.hash("secret12345")
    _set_password_hash(db_connection, UUID(user["id"]), weak_hash)

    response = client.post(
        TOKEN_URL,
        data={"username": user["email"], "password": "secret12345"},
    )

    assert response.status_code == 200
    assert _get_password_hash(db_connection, UUID(user["id"])) != weak_hash


def test_login_does_not_rehash_current_password_hash(db_connection):
    user = _create_user()
    before = _get_password_hash(db_connection, UUID(user["id"]))

    response = client.post(
        LOGIN_URL,
        json={"email": user["email"], "password": "secret12345"},
    )

    assert response.status_code == 200
    assert _get_password_hash(db_connection, UUID(user["id"])) == before
```

- [ ] **Step 2: Rodar os testes para confirmar que falham**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_auth.py -q -k rehash
```

Expected: FAIL nos dois primeiros testes; o hash fraco permanece.

- [ ] **Step 3: Implementar `password_needs_rehash` e o rehash**

Em `security.py`, após `verify_password`:

```python
def password_needs_rehash(password_hash: str) -> bool:
    """True quando o hash usa parâmetros diferentes do hasher atual."""
    return password_hasher.check_needs_rehash(password_hash)
```

Em `routes/auth.py`, importar `hash_password` e `password_needs_rehash` e,
após o bloco que rejeita usuário/senha inválidos em `_authenticate`:

```python
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(candidate)
        db.commit()
        logger.info("auth.password_rehashed user_id=%s", user.id)
```

- [ ] **Step 4: Rodar os testes de rehash e a suíte do `identity_api`**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest tests/test_auth.py -q -k rehash
poetry run pytest -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/identity_api/src/identity_api/security.py \
  linx_core/services/identity_api/src/identity_api/routes/auth.py \
  linx_core/services/identity_api/tests/test_auth.py
git commit -m "fix(identity_api): rehash de senha no login (#325)"
```

---

### Task 3: Validar `iss`/`aud`/`exp`/`app_id` no ticket WS

**Files:**
- Modify: `client/services/telemetry_consumer/src/telemetry_consumer/routers/telemetry.py:25-70`
- Test: `client/services/telemetry_consumer/tests/jwt_helpers.py`
- Test: `client/services/telemetry_consumer/tests/test_routers.py`

**Interfaces:**
- Consumes: PyJWT, `settings.jwt_public_key`.
- Produces: `_ws_ticket_matches` rejeita ticket sem `iss`/`aud`/`exp`/`app_id` ou com audiência errada.

- [ ] **Step 1: Atualizar o helper de ticket e escrever testes falhando**

Em `tests/jwt_helpers.py`, adicionar constantes e parâmetros:

```python
JWT_ISSUER = "linx-identity-api"
WS_TICKET_AUDIENCE = "linx-telemetry"
```

Alterar `make_ws_ticket`:

```python
def make_ws_ticket(
    app_id: str = "app-abc123",
    *,
    sub: str = "user-1",
    token_type: str = "ws",
    ttl_seconds: int = 60,
    issuer: str | None = JWT_ISSUER,
    audience: str | None = WS_TICKET_AUDIENCE,
    include_exp: bool = True,
    include_app_id: bool = True,
) -> str:
    now = int(time.time())
    claims: dict = {
        "sub": sub,
        "type": token_type,
        "iat": now,
    }
    if issuer is not None:
        claims["iss"] = issuer
    if audience is not None:
        claims["aud"] = audience
    if include_exp:
        claims["exp"] = now + ttl_seconds
    if include_app_id:
        claims["app_id"] = app_id
    return jwt.encode(
        claims,
        PRIVATE_KEY_PEM,
        algorithm="RS256",
    )
```

Em `tests/test_routers.py`, adicionar o teste parametrizado:

```python
@pytest.mark.parametrize(
    "kwargs",
    [
        {"include_exp": False},
        {"issuer": None},
        {"issuer": "other-issuer"},
        {"audience": None},
        {"audience": "linx-platform"},
        {"include_app_id": False},
    ],
    ids=[
        "missing-exp",
        "missing-iss",
        "wrong-iss",
        "missing-aud",
        "wrong-aud",
        "missing-app-id",
    ],
)
async def test_ws_live_rejects_invalid_ticket_claims_with_4401(
    live_server, kwargs
):
    app, base_url, register_calls, broadcast_calls = live_server
    ticket = make_ws_ticket("app-abc123", **kwargs)

    await _expect_close(
        _ws_url(base_url, "app-abc123", ticket),
        4401,
        send="should-not-be-broadcast",
    )
    assert register_calls == []
    assert broadcast_calls == []
    assert app.state.broadcaster.count == 0
```

- [ ] **Step 2: Rodar o teste para confirmar que falha**

Run:

```bash
cd client/services/telemetry_consumer
poetry run pytest tests/test_routers.py -q -k invalid_ticket_claims
```

Expected: FAIL nos casos sem `iss`/`aud`/`exp`/`app_id`; ticket inválido é aceito.

- [ ] **Step 3: Implementar a validação em `routers/telemetry.py`**

Adicionar constantes após `WS_TICKET_TYPE`:

```python
JWT_ALGORITHM = "RS256"
JWT_ISSUER = "linx-identity-api"
WS_TICKET_AUDIENCE = "linx-telemetry"
WS_TICKET_REQUIRED_CLAIMS = [
    "exp",
    "sub",
    "type",
    "iss",
    "aud",
    "app_id",
]
```

Alterar o `jwt.decode` de `_ws_ticket_matches`:

```python
        claims = jwt.decode(
            ticket,
            public_key,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=WS_TICKET_AUDIENCE,
            options={"require": WS_TICKET_REQUIRED_CLAIMS},
        )
```

Manter as validações explícitas de `type`, `app_id` e `sub` que já existem.

- [ ] **Step 4: Rodar a suíte do `telemetry_consumer`**

Run:

```bash
cd client/services/telemetry_consumer
poetry run pytest -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/services/telemetry_consumer/src/telemetry_consumer/routers/telemetry.py \
  client/services/telemetry_consumer/tests/jwt_helpers.py \
  client/services/telemetry_consumer/tests/test_routers.py
git commit -m "fix(telemetry): valida iss/aud e claims do ticket WS (#325)"
```

---

### Task 4: Integração, documentação e validação final

**Files:**
- Modify: `tests/integration/telemetry/conftest.py:565-578`
- Modify: `docs/comunicacao_entre_servicos.md:462-469`
- Test: validação final das duas suítes.

**Interfaces:**
- Consumes: constantes de `iss`/`aud` definidas nas Tasks 1 e 3.
- Produces: ticket WS de integração compatível com o `telemetry_consumer`.

- [ ] **Step 1: Atualizar o ticket WS da integração**

Em `tests/integration/telemetry/conftest.py`, alterar `_ws_ticket`:

```python
def _ws_ticket(app_id: str, ttl_seconds: int = 60) -> str:
    """Assina ticket efêmero `type=ws` para o WebSocket de telemetria."""
    now = int(time.time())
    return jwt.encode(
        {
            "sub": "integration-user",
            "type": "ws",
            "app_id": app_id,
            "iss": "linx-identity-api",
            "aud": "linx-telemetry",
            "iat": now,
            "exp": now + ttl_seconds,
        },
        PRIVATE_KEY_PEM,
        algorithm="RS256",
    )
```

- [ ] **Step 2: Documentar o contrato de claims**

Em `docs/comunicacao_entre_servicos.md`, após o parágrafo que descreve a
autenticação dupla (imediatamente antes de "O `id` e o `app_id` são `UUID`
v4..."), adicionar:

```markdown
Os JWTs emitidos pelo `identity_api` carregam `iss=linx-identity-api` e uma
audiência por tipo: access `aud=linx-platform`, refresh
`aud=linx-identity-api` e ticket WS `aud=linx-telemetry`. O `identity_api` e o
`telemetry_consumer` exigem `exp`, `sub`, `type`, `iss` e `aud` (e `app_id` no
ticket) na validação; tokens antigos sem essas claims são rejeitados e exigem
novo login. O `client_agent`, depreciado junto com o `agent_bridge`, não valida
as novas claims e não faz parte deste endurecimento.
```

- [ ] **Step 3: Rodar validação completa do `identity_api`**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest -q
poetry run black --check --diff .
poetry run isort --check --diff .
poetry run flake8 src/ tests/
poetry run mypy src/ tests/
```

Expected: todos PASS/limpos.

- [ ] **Step 4: Rodar validação completa do `telemetry_consumer`**

Run:

```bash
cd client/services/telemetry_consumer
poetry run pytest -q
poetry run black --check --diff .
poetry run isort --check --diff .
poetry run flake8 src/ tests/
poetry run mypy src/ tests/
```

Expected: todos PASS/limpos.

- [ ] **Step 5: Verificar o diff e commitar**

Run:

```bash
git diff --stat
git diff --check
git add tests/integration/telemetry/conftest.py \
  docs/comunicacao_entre_servicos.md
git commit -m "docs(security): documenta iss/aud dos JWTs (#325)"
```

- [ ] **Step 6: Atualizar a issue e abrir PR**

- Comentar na issue #325 com o resumo, resultados reais das suítes e
  pendências.
- Criar PR de `fix/325-auth-followups` para `develop`, referenciando `#325`.
- Não fazer merge automático; aguardar review.
