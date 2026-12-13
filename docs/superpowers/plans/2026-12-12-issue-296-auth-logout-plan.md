# Logout com revogação server-side + sync entre abas (#296) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fazer o logout invalidar o refresh token no servidor (denylist `jti` no Redis) e sincronizar a saída entre abas via `BroadcastChannel`.

**Architecture:** `identity_api` grava `refresh:revoked:{jti}` no logout (best-effort) e rejeita esse `jti` no `/auth/refresh`. No frontend, um módulo `authChannel.ts` encapsula o `BroadcastChannel`; `AuthContext` transmite no logout e limpa o estado local ao receber o evento.

**Tech Stack:** Python 3.12 / FastAPI / PyJWT / Redis (`fakeredis` nos testes); React 19 + TS, Axios, Vitest + Testing Library (jsdom), oxlint.

**Spec:** `docs/superpowers/specs/2026-12-12-296-auth-logout-design.md`

## Global Constraints

- Prefixo `/api/v1`; linha máx. 79; black/isort/flake8/mypy; cobertura ≥70% no `identity_api`.
- Cookie `refresh_token`: `HttpOnly`, `Path=/api/v1/auth`; logout apaga exatamente esse cookie.
- Redis via `get_redis` (DB 1), timeout 1s; testes usam `fakeredis`, nunca Redis real.
- Access token somente em memória; nunca `localStorage`/`sessionStorage`.
- Logout do frontend é best-effort e continua limpando o estado local mesmo se o backend falhar.
- Comandos: backend `cd linx_core/services/identity_api && poetry run pytest -q` (etc.); frontend `cd client/frontend && npm run test`, `npm run lint`, `npx tsc -b`.

> **Decisões pendentes que afetam tarefas:** este plano assume as recomendações da spec (Q1=A1 denylist Redis; Q2=BroadcastChannel; Q3=204 idempotente + sempre broadcast; Q4=CSRF no logout **sim**; Q5=Redis read fail-open). Se o humano decidir Q4=**não**, pule as Tasks 3 e 5. Se Q5=**fail-closed**, a Task 2 muda o `except RedisError` do refresh para `503`.

## Review Focus

- Logout sem cookie ou com cookie inválido/expirado: `204`, sem gravar denylist, sem quebrar.
- Refresh de token revogado com Redis indisponível: fail-open (permite + loga), nunca 500.
- Refresh token sem `jti` (ou `jti` vazio): rejeitado no `decode_refresh_token` (401), não quebra.
- Aba que recebe o evento `logout` não deve re-POST `/auth/logout` nem re-broadcast (loop).
- Browser sem `BroadcastChannel`: degrada para no-op sem lançar erro.

---

### Task 1: `decode_refresh_token` devolve `(sub, jti)`

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/security.py:287-311`
- Test: `linx_core/services/identity_api/tests/test_security.py`

**Interfaces:**
- Consumes: `create_refresh_token(user) -> str` (já emite `jti`).
- Produces: `decode_refresh_token(token: str) -> tuple[UUID, str]` — `(subject_uuid, jti)`. Levanta `ValueError` para token inválido/expirado/tipo errado/`sub` inválido/`jti` ausente ou vazio.

- [ ] **Step 1: Escrever testes que falham**

Em `test_security.py`, ajustar o caso que hoje faz `== user.id` e adicionar dois casos:

```python
def test_decode_refresh_token_returns_subject_and_jti():
    user = _user()
    subject, jti = decode_refresh_token(create_refresh_token(user))
    assert subject == user.id
    assert UUID(jti).version == 4

def test_decode_refresh_token_rejects_token_without_jti():
    token = _encode_refresh_without_jti()  # helper local: claims sem "jti"
    with pytest.raises(ValueError):
        decode_refresh_token(token)
```

(O helper `_encode_refresh_without_jti` assina com `settings.jwt_private_key`,
`RS256`, `type=refresh`, `iss`/`aud` válidos, mas omite `jti`.)

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd linx_core/services/identity_api && poetry run pytest tests/test_security.py -q`
Expected: falha — `decode_refresh_token` ainda retorna `UUID` e não exige `jti`.

- [ ] **Step 3: Implementar em `security.py`**

Em `decode_refresh_token`, após o `jwt.decode` e a checagem de `type`, validar
`jti` (`isinstance(claims.get("jti"), str)` e não vazio) e devolver
`(UUID(subject), jti)`. Manter a validação existente (alg/iss/aud/type/sub).

- [ ] **Step 4: Rodar e ver passar**

Run: `cd linx_core/services/identity_api && poetry run pytest tests/test_security.py -q`
Expected: PASS (os demais casos de rejeição continuam passando: a assinatura só
mudou o retorno de sucesso).

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/identity_api/src/identity_api/security.py linx_core/services/identity_api/tests/test_security.py
git commit -m "feat(identity): decode_refresh_token devolve sub e jti (#296)"
```

---

### Task 2: Revogação no logout e checagem no refresh

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/routes/auth.py`
- Test: `linx_core/services/identity_api/tests/test_auth.py`

**Interfaces:**
- Consumes: `decode_refresh_token(token) -> tuple[UUID, str]` (Task 1); `get_redis` de `identity_api.redis_client`; `REFRESH_TOKEN_TTL` de `identity_api.security`.
- Produces: constante `REFRESH_REVOKED_KEY_PREFIX = "refresh:revoked"` (chave `f"{prefix}:{jti}"`, valor `"1"`, TTL `int(REFRESH_TOKEN_TTL.total_seconds())`).
- `logout` passa a ter assinatura `logout(response: Response, refresh_token: Annotated[str | None, Cookie()] = None, redis: Redis = Depends(get_redis)) -> None`.

- [ ] **Step 1: Adicionar fixture `fake_redis` e testes que falham**

Em `test_auth.py`, adicionar fixture local (espelha `tests/test_invite.py`):

```python
@pytest.fixture
def fake_redis() -> Generator[fakeredis.FakeRedis, None, None]:
    fake = fakeredis.FakeRedis(decode_responses=True)
    def override() -> fakeredis.FakeRedis:
        return fake
    app.dependency_overrides[get_redis] = override
    yield fake
    app.dependency_overrides.pop(get_redis, None)
```

Casos novos (usando os helpers existentes `_login`, `_claims`, `_post_refresh`,
`_assert_refresh_unauthorized` e `client.cookies.set`):

```python
def test_logout_revokes_refresh_token(fake_redis):
    _create_user()
    refresh_token, _ = _login()
    jti = _claims(refresh_token)["jti"]

    response = client.post(LOGOUT_URL)

    assert response.status_code == 204
    assert fake_redis.get(f"refresh:revoked:{jti}") == "1"
    assert "refresh_token" not in client.cookies

def test_refresh_rejects_revoked_token(fake_redis):
    _create_user()
    refresh_token, _ = _login()
    client.post(LOGOUT_URL)
    client.cookies.set("refresh_token", refresh_token)

    _assert_refresh_unauthorized(_post_refresh(refresh_token))

def test_refresh_accepts_non_revoked_token(fake_redis):
    _create_user()
    refresh_token, _ = _login()

    assert _post_refresh(refresh_token).status_code == 200

def test_logout_without_cookie_is_idempotent(fake_redis):
    client.cookies.clear()

    response = client.post(LOGOUT_URL)

    assert response.status_code == 204
    assert fake_redis.keys("refresh:revoked:*") == []

def test_logout_with_invalid_cookie_still_clears(fake_redis):
    client.cookies.set("refresh_token", "not-a-jwt")

    response = client.post(LOGOUT_URL)

    assert response.status_code == 204
    assert "refresh_token" not in client.cookies
    assert fake_redis.keys("refresh:revoked:*") == []
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd linx_core/services/identity_api && poetry run pytest tests/test_auth.py -q`
Expected: falha — `logout` não grava denylist e `refresh` aceita token revogado.

- [ ] **Step 3: Implementar em `auth.py`**

Imports: `from redis import Redis`, `from redis.exceptions import RedisError`,
`from identity_api.redis_client import get_redis`. Constante
`REFRESH_REVOKED_KEY_PREFIX`.

`logout`: se `refresh_token` presente, tentar `decode_refresh_token`; em sucesso,
`redis.setex(f"{prefix}:{jti}", int(REFRESH_TOKEN_TTL.total_seconds()), "1")` dentro
de `try/except (ValueError, RedisError)` que loga e segue. Sempre
`response.delete_cookie(...)` e `204`.

`refresh`: após `user_id, jti = decode_refresh_token(refresh_token)`, checar a
denylist. Política Q5 (fail-open): `try: revoked = redis.exists(key)` / `except
RedisError: log + revoked = False`. Se `revoked`, `_refresh_unauthorized()`
(log `auth.refresh_revoked`).

- [ ] **Step 4: Rodar e ver passar**

Run: `cd linx_core/services/identity_api && poetry run pytest tests/test_auth.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/identity_api/src/identity_api/routes/auth.py linx_core/services/identity_api/tests/test_auth.py
git commit -m "feat(identity): revoga refresh token no logout e rejeita no refresh (#296)"
```

---

### Task 3: Header anti-CSRF no logout (Q4 = sim)

> Se o humano responder Q4 = **não**, pule esta Task e a Task 5.

**Files:**
- Modify: `linx_core/services/identity_api/src/identity_api/routes/auth.py`
- Test: `linx_core/services/identity_api/tests/test_auth.py`
- Modify: `linx_core/docs/openapi-stub.json` (regenerado) e `tests/test_openapi.py`

**Interfaces:**
- `logout` ganha `x_requested_with: Annotated[str | None, Header(alias=CSRF_HEADER, include_in_schema=False)] = None` e chama `_require_csrf_header(x_requested_with)` no início.

- [ ] **Step 1: Escrever testes que falham**

```python
def test_logout_without_csrf_header_returns_403():
    response = client.post(LOGOUT_URL)
    assert response.status_code == 403
    assert response.json() == {"detail": "Missing or invalid anti-CSRF header"}

def test_logout_with_csrf_header_returns_204():
    _create_user()
    _login()
    response = client.post(LOGOUT_URL, headers=CSRF_HEADERS)
    assert response.status_code == 204
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd linx_core/services/identity_api && poetry run pytest tests/test_auth.py -q`
Expected: falha — logout ainda retorna `204` sem header.

- [ ] **Step 3: Implementar em `auth.py`**

Adicionar `openapi_extra={"parameters": [CSRF_OPENAPI_PARAMETER]}` ao decorator
`/logout`, o parâmetro `x_requested_with` e a chamada `_require_csrf_header`.
Atualizar o comentário da docstring.

- [ ] **Step 4: Regenerar o stub e rodar**

Run: `cd linx_core/services/identity_api && poetry run pytest tests/test_openapi.py -q` (falha de stub), regenerar `docs/openapi-stub.json` a partir de `app.openapi()` e re-rodar.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/identity_api/src/identity_api/routes/auth.py linx_core/services/identity_api/tests/test_auth.py linx_core/docs/openapi-stub.json linx_core/services/identity_api/tests/test_openapi.py
git commit -m "feat(identity): exige header anti-CSRF no logout (#296)"
```

---

### Task 4: Sincronização entre abas via `BroadcastChannel`

**Files:**
- Create: `client/frontend/src/services/authChannel.ts`
- Modify: `client/frontend/src/contexts/AuthContext.tsx`
- Test: `client/frontend/src/contexts/AuthContext.test.tsx`
- Test: `client/frontend/src/services/authChannel.test.ts` (novo)

**Interfaces:**
- Produces: `subscribeAuthChannel(onLogout: () => void): () => void` (cleanup fecha o canal); `broadcastLogout(): void`. Ambas no-op seguro quando `typeof BroadcastChannel === "undefined"`.

- [ ] **Step 1: Escrever testes que falham**

Em `authChannel.test.ts` (jsdom), stubar `BroadcastChannel`:

```ts
class FakeBroadcastChannel {
  static instances: FakeBroadcastChannel[] = [];
  onmessage: ((ev: MessageEvent) => void) | null = null;
  name: string;
  constructor(name: string) {
    this.name = name;
    FakeBroadcastChannel.instances.push(this);
  }
  postMessage(data: unknown) {
    for (const inst of FakeBroadcastChannel.instances) {
      if (inst !== this && inst.name === this.name) {
        inst.onmessage?.({ data } as MessageEvent);
      }
    }
  }
  close() {}
}
```

Casos:
- `broadcastLogout` posta `{ type: 'logout' }` para as outras instâncias do
  canal `linx-auth`.
- `subscribeAuthChannel` chama `onLogout` ao receber `{ type: 'logout' }` e
  ignora mensagens de outro `type`; cleanup fecha o canal.
- Sem `BroadcastChannel` (apagar via `vi.stubGlobal` para `undefined`), as
  funções não lançam.

Em `AuthContext.test.tsx`, mockar `../services/authChannel` (`vi.mock`) com
`subscribeAuthChannel: vi.fn()` que captura o callback, e `broadcastLogout: vi.fn()`.
Casos:
- `logout` chama `broadcastLogout` (após limpar estado local).
- Receber o evento (invocar o callback capturado) limpa `accessToken` e
  `isAuthenticated` e navega para `/login`, **sem** chamar `authService.logout`.

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd client/frontend && npx vitest run src/services/authChannel.test.ts src/contexts/AuthContext.test.tsx`
Expected: falha — módulo inexistente / sem broadcast/subscribe.

- [ ] **Step 3: Implementar**

`authChannel.ts`: constante `AUTH_CHANNEL_NAME = "linx-auth"`, tipo
`AuthChannelMessage = { type: "logout" }`. `subscribeAuthChannel` cria o canal,
filtra `message.type === "logout"`, retorna cleanup com `channel.close()`.
`broadcastLogout` faz `new BroadcastChannel(AUTH_CHANNEL_NAME).postMessage({type:"logout"})`
e `.close()`, tudo em try/catch com feature-detect.

`AuthContext.tsx`: importar as duas funções; em `logout()`, após
`clearLoginRedirect()`, chamar `broadcastLogout()`. Adicionar `useEffect` que
assina `subscribeAuthChannel` e, no callback, executa apenas a limpeza local
(`clearAccessToken()`, `invalidateRefresh()`, `clearLoginRedirect()`,
`navigate('/login', { replace: true })`) — **sem** `logout()` e **sem**
`broadcastLogout()`.

- [ ] **Step 4: Rodar e ver passar**

Run: `cd client/frontend && npx vitest run src/services/authChannel.test.ts src/contexts/AuthContext.test.tsx`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/frontend/src/services/authChannel.ts client/frontend/src/services/authChannel.test.ts client/frontend/src/contexts/AuthContext.tsx client/frontend/src/contexts/AuthContext.test.tsx
git commit -m "feat(frontend): sincroniza logout entre abas via BroadcastChannel (#296)"
```

---

### Task 5: Header anti-CSRF no logout (frontend + MSW) — Q4 = sim

> Se Q4 = **não**, pule esta Task.

**Files:**
- Modify: `client/frontend/src/services/auth.ts`
- Modify: `client/frontend/src/mocks/handlers.ts`
- Test: `client/frontend/src/services/auth.test.ts`
- Test: `client/frontend/src/mocks/handlers.test.ts`

**Interfaces:**
- `logout()` em `auth.ts` passa a chamar `api.post('/auth/logout', undefined, { timeout: LOGOUT_TIMEOUT_MS, headers: { 'X-Requested-With': 'XMLHttpRequest' } })`.

- [ ] **Step 1: Escrever testes que falham**

`auth.test.ts`: assert que `logout()` chama `post('/auth/logout', undefined,
{ timeout: 5000, headers: { 'X-Requested-With': 'XMLHttpRequest' } })`.
`handlers.test.ts`: `POST /api/v1/auth/logout` sem `X-Requested-With` → `403`;
com o header → `204` e `Set-Cookie` de limpeza.

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd client/frontend && npx vitest run src/services/auth.test.ts src/mocks/handlers.test.ts`
Expected: falha.

- [ ] **Step 3: Implementar**

`auth.ts`: adicionar o header. `handlers.ts`: no handler de logout, checar
`request.headers.get('X-Requested-With') !== 'XMLHttpRequest'` → `403` (espelha
o refresh); senão manter `204` + `Set-Cookie` atual.

- [ ] **Step 4: Rodar e ver passar**

Run: `cd client/frontend && npx vitest run src/services/auth.test.ts src/mocks/handlers.test.ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/frontend/src/services/auth.ts client/frontend/src/services/auth.test.ts client/frontend/src/mocks/handlers.ts client/frontend/src/mocks/handlers.test.ts
git commit -m "feat(frontend): envia header anti-CSRF no logout (#296)"
```

---

### Task 6: Validação final

- [ ] **Step 1: Suíte backend completa**

Run: `cd linx_core/services/identity_api && poetry run pytest -q`
Expected: PASS, cobertura ≥70%.

- [ ] **Step 2: Lint/typecheck backend**

Run: `cd linx_core/services/identity_api && poetry run black --check --diff . && poetry run isort --check --diff . && poetry run flake8 src/ tests/ && poetry run mypy src/ tests/`

- [ ] **Step 3: Suíte frontend completa**

Run: `cd client/frontend && npm run test`

- [ ] **Step 4: Typecheck e lint frontend**

Run: `cd client/frontend && npx tsc -b && npm run lint`

- [ ] **Step 5: Verificar ausência de token persistido**

Run: `cd client/frontend && grep -rn "localStorage\|sessionStorage" src/services/authChannel.ts src/contexts/AuthContext.tsx`
Expected: nenhuma ocorrência.
