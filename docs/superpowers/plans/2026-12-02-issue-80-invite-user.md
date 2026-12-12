# Invite User Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implementar `POST /api/v1/tenant/{tenant_id}/invite` no `identity_api`, gerando token de convite com TTL de 48h no Redis e retornando `invite_token`.

**Architecture:** Um novo router admin-only reutiliza `get_tenant_or_404` e grava um JSON `{tenant_id, email, role}` em `invite:{token}` no Redis (DB 1, separado do rate limit). O client Redis é construído sob demanda no primeiro `get_redis` (com timeouts) e apenas fechado no shutdown do lifespan. Testes usam `fakeredis`; nenhum teste toca Redis real.

**Tech Stack:** Python 3.12, FastAPI 0.141, SQLAlchemy 2, redis-py 5.x, fakeredis 2.x, pytest 9.

**Spec:** `docs/superpowers/specs/2026-12-02-issue-80-invite-user-design.md`

**Base branch:** `feat/79-rate-limiting` (`b3dcd69`, PR #332). A branch é empilhada porque o Redis interno e o `redis` já vêm da #79. Após o merge da #79, retargetar a PR para `develop`.

**Branch:** `feat/80-invite-user`.

## Global Constraints

- Endpoint: `POST /api/v1/tenant/{tenant_id}/invite`, status `201`.
- Request: `{email, role}` com `role` em `admin|member`; email normalizado para lowercase/strip.
- Response: `{"invite_token": "..."}`; `invite_link` é responsabilidade do frontend.
- Token: `secrets.token_urlsafe(32)`; chave Redis `invite:{token}`.
- Valor Redis: JSON com exatamente `tenant_id`, `email`, `role`.
- TTL: `timedelta(hours=48)` (172800 segundos).
- Autorização: admin global via `require_admin` ou `X-Service-Token` interno.
- Tenant inexistente: `404 Tenant not found!`; payload inválido: `422`.
- Redis indisponível: `503 Invite service unavailable`, sem token na resposta/log.
- `REDIS_URL` é separado de `RATE_LIMIT_STORAGE_URI`; usa DB 1.
- `fakeredis` é dependência de desenvolvimento/teste; produção usa Redis real.
- Nenhum token/segredo em log ou Git.
- Commits em português, Conventional Commits, com `(#80)`; `git add` explícito.
- Sem merge automático; PR base `feat/79-rate-limiting` até a #79 mergear.

## Review Focus

- **TTL real de 48h:** o token deve expirar; um valor sem `EX` ou TTL errado não atende. Teste `ttl` cobre.
- **Redis indisponível:** não pode retornar 500 nem incluir token parcial; deve ser 503. Teste com client que lança `RedisError`.
- **Admin-only:** JWT de membro deve 403; service token interno deve 201. Testes cobrem ambos.
- **Tenant inexistente:** 404 antes de gravar no Redis; token não deve ser criado. Teste cobre.
- **OpenAPI:** `docs/openapi-stub.json` precisa ser idêntico a `app.openapi()`; teste de contrato cobre.
- **Stack dependency:** a branch não pode ser mergeada em `develop` antes da #79; a PR deve apontar para `feat/79-rate-limiting`.

---

### Task 1: Configuração `REDIS_URL` e dependência de teste

**Files:**
- Modify: `linx_core/services/identity_api/pyproject.toml`
- Modify: `linx_core/services/identity_api/poetry.lock`
- Modify: `linx_core/services/identity_api/src/identity_api/config.py`
- Test: `linx_core/services/identity_api/tests/test_startup_config.py`

**Interfaces:**
- Consumes: `IdentitySettings` e `_valid_env` existentes.
- Produces: `settings.redis_url` (string, default `redis://localhost:6379/1`, aceita `redis://`/`rediss://`, `repr=False`); `fakeredis` instalado no grupo dev.

- [ ] **Step 1: Adicionar `fakeredis` ao grupo dev**

Run:

```bash
cd linx_core/services/identity_api
poetry add --group dev "fakeredis>=2.30,<3.0"
poetry lock
```

Expected: `pyproject.toml` inclui `fakeredis` em `[dependency-groups].dev`; lock atualizado sem erro.

- [ ] **Step 2: Escrever os testes que falham**

Adicionar em `tests/test_startup_config.py`:

```python
def test_startup_accepts_redis_url(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/1")

    settings = IdentitySettings(_env_file=None)

    assert settings.redis_url == "redis://localhost:6379/1"


def test_startup_trims_redis_url(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("REDIS_URL", "  redis://redis:6379/1  ")

    settings = IdentitySettings(_env_file=None)

    assert settings.redis_url == "redis://redis:6379/1"


def test_startup_rejects_invalid_redis_url(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv("REDIS_URL", "http://redis:6379/1")

    with pytest.raises(ValidationError, match="REDIS_URL"):
        IdentitySettings(_env_file=None)


def test_startup_does_not_repr_redis_url_credentials(monkeypatch):
    _valid_env(monkeypatch)
    monkeypatch.setenv(
        "REDIS_URL", "redis://user:secret@redis:6379/1"
    )

    settings = IdentitySettings(_env_file=None)

    assert "secret" not in repr(settings)
```

- [ ] **Step 3: Rodar os testes para confirmar a falha**

Run:

```bash
poetry run pytest -q tests/test_startup_config.py -k redis_url
```

Expected: FAIL; `IdentitySettings` ainda não tem `redis_url`.

- [ ] **Step 4: Implementar o campo e o validador**

Em `config.py`, adicionar o campo perto dos campos de Redis/rate limit:

```python
    redis_url: str = Field(
        default="redis://localhost:6379/1", repr=False
    )
```

Adicionar o validador:

```python
    @field_validator("redis_url")
    @classmethod
    def _validate_redis_url(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned.startswith(("redis://", "rediss://")):
            raise ValueError(
                "REDIS_URL must start with redis:// or rediss://."
            )
        return cleaned
```

- [ ] **Step 5: Rodar os testes para confirmar o verde**

Run:

```bash
poetry run pytest -q tests/test_startup_config.py -k redis_url
```

Expected: PASS (4 testes).

- [ ] **Step 6: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-80-invite-user
git add linx_core/services/identity_api/pyproject.toml \
  linx_core/services/identity_api/poetry.lock \
  linx_core/services/identity_api/src/identity_api/config.py \
  linx_core/services/identity_api/tests/test_startup_config.py
git commit -m "feat(backend): configura Redis para convites (#80)"
```

---

### Task 2: Schemas de convite e client Redis

**Files:**
- Modify: `linx_core/shared/src/linx_shared/schemas/user.py`
- Create: `linx_core/services/identity_api/src/identity_api/redis_client.py`
- Modify: `linx_core/services/identity_api/src/identity_api/main.py`

**Interfaces:**
- Consumes: `settings.redis_url` da Task 1.
- Produces: `InviteCreate`, `InviteResponse` em `linx_shared.schemas.user`;
  `get_redis()`/`close_redis()` em `identity_api.redis_client`; `close_redis`
  chamado no lifespan.

- [ ] **Step 1: Adicionar os schemas compartilhados**

Em `linx_core/shared/src/linx_shared/schemas/user.py`, adicionar:

```python
class InviteCreate(BaseModel):
    email: EmailStr
    role: Literal["admin", "member"]

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class InviteResponse(BaseModel):
    invite_token: str
```

- [ ] **Step 2: Criar o client Redis**

Criar `identity_api/redis_client.py`:

```python
from functools import lru_cache

from redis import Redis

from identity_api.config import settings

REDIS_SOCKET_TIMEOUT_SECONDS = 1.0


@lru_cache
def _build_redis() -> Redis:
    return Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
        socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
    )


def get_redis() -> Redis:
    return _build_redis()


def close_redis() -> None:
    if _build_redis.cache_info().currsize:
        _build_redis().close()
        _build_redis.cache_clear()
```

- [ ] **Step 3: Fechar o Redis no lifespan**

Em `main.py`, importar `close_redis`:

```python
from identity_api.redis_client import close_redis
```

No `lifespan`, após `close_chirpstack_client()`:

```python
    close_redis()
```

- [ ] **Step 4: Verificar import e tipos**

Run:

```bash
cd linx_core/services/identity_api
poetry run python -c "from identity_api.redis_client import get_redis, close_redis; from linx_shared.schemas.user import InviteCreate, InviteResponse; print('ok')"
```

Expected: `ok`, sem ImportError.

- [ ] **Step 5: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-80-invite-user
git add linx_core/shared/src/linx_shared/schemas/user.py \
  linx_core/services/identity_api/src/identity_api/redis_client.py \
  linx_core/services/identity_api/src/identity_api/main.py
git commit -m "feat(backend): adiciona schemas e client Redis de convites (#80)"
```

---

### Task 3: Endpoint de convite, testes e OpenAPI

**Files:**
- Create: `linx_core/services/identity_api/src/identity_api/routes/invite.py`
- Modify: `linx_core/services/identity_api/src/identity_api/main.py`
- Create: `linx_core/services/identity_api/tests/test_invite.py`
- Modify: `linx_core/services/identity_api/tests/test_openapi.py`
- Modify: `docs/openapi-stub.json`

**Interfaces:**
- Consumes: `InviteCreate`/`InviteResponse` (Task 2), `get_redis` (Task 2),
  `get_tenant_or_404` existente e `require_admin`/`admin` existentes.
- Produces: rota `POST /api/v1/tenant/{tenant_id}/invite`; 201 com
  `invite_token`; 404/401/403/422/503; contrato OpenAPI atualizado.

- [ ] **Step 1: Escrever os testes que falham**

Criar `tests/test_invite.py`:

```python
import json
from collections.abc import Generator
from uuid import uuid4

import fakeredis
import pytest
from fastapi.testclient import TestClient
from linx_shared.models.tenant import Tenant
from linx_shared.models.user import User
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from identity_api.main import app
from identity_api.redis_client import get_redis
from identity_api.security import create_access_token, hash_password
from tests.auth import AUTH

client = TestClient(app, headers=AUTH)
anonymous_client = TestClient(app)


@pytest.fixture
def fake_redis() -> Generator[fakeredis.FakeRedis, None, None]:
    fake = fakeredis.FakeRedis(decode_responses=True)

    def override() -> fakeredis.FakeRedis:
        return fake

    app.dependency_overrides[get_redis] = override
    yield fake
    app.dependency_overrides.pop(get_redis, None)
    fake.flushall()


def _create_tenant(db_session: Session) -> Tenant:
    tenant = Tenant(name="Tenant Convite", description="")
    db_session.add(tenant)
    db_session.commit()
    db_session.refresh(tenant)
    return tenant


def _create_user(
    db_session: Session, email: str, *, is_admin: bool = False
) -> User:
    user = User(
        email=email,
        password_hash=hash_password("secret12345"),
        is_admin=is_admin,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def test_invite_persists_token_with_48h_ttl(
    db_session: Session, fake_redis: fakeredis.FakeRedis, caplog
) -> None:
    tenant = _create_tenant(db_session)

    response = client.post(
        f"/api/v1/tenant/{tenant.id}/invite",
        json={"email": "New@Example.com", "role": "member"},
    )

    assert response.status_code == 201
    token = response.json()["invite_token"]
    assert token
    key = f"invite:{token}"
    stored = json.loads(fake_redis.get(key))
    assert stored == {
        "tenant_id": str(tenant.id),
        "email": "new@example.com",
        "role": "member",
    }
    assert 172700 <= fake_redis.ttl(key) <= 172800
    assert token not in caplog.text


def test_invite_returns_404_for_unknown_tenant(fake_redis) -> None:
    response = client.post(
        f"/api/v1/tenant/{uuid4()}/invite",
        json={"email": "user@example.com", "role": "member"},
    )

    assert response.status_code == 404
    assert fake_redis.keys("invite:*") == []


def test_invite_rejects_invalid_payload(
    db_session: Session, fake_redis
) -> None:
    tenant = _create_tenant(db_session)
    response = client.post(
        f"/api/v1/tenant/{tenant.id}/invite",
        json={"email": "not-an-email", "role": "owner"},
    )

    assert response.status_code == 422


def test_invite_requires_authentication(fake_redis) -> None:
    response = anonymous_client.post(
        f"/api/v1/tenant/{uuid4()}/invite",
        json={"email": "user@example.com", "role": "member"},
    )

    assert response.status_code == 401


def test_invite_rejects_non_admin_jwt(
    db_session: Session, fake_redis
) -> None:
    member = _create_user(db_session, "member@example.com")
    token = create_access_token(member)

    response = client.post(
        f"/api/v1/tenant/{uuid4()}/invite",
        json={"email": "user@example.com", "role": "member"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403


def test_invite_accepts_admin_jwt(
    db_session: Session, fake_redis
) -> None:
    admin = _create_user(db_session, "admin@example.com", is_admin=True)
    tenant = _create_tenant(db_session)
    token = create_access_token(admin)

    response = client.post(
        f"/api/v1/tenant/{tenant.id}/invite",
        json={"email": "user@example.com", "role": "member"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201


def test_invite_returns_503_when_redis_is_down(
    db_session: Session,
) -> None:
    class BrokenRedis:
        def setex(self, *args, **kwargs):
            raise RedisError("redis down")

    app.dependency_overrides[get_redis] = lambda: BrokenRedis()
    try:
        tenant = _create_tenant(db_session)
        response = client.post(
            f"/api/v1/tenant/{tenant.id}/invite",
            json={"email": "user@example.com", "role": "member"},
        )
    finally:
        app.dependency_overrides.pop(get_redis, None)

    assert response.status_code == 503
    assert response.json() == {"detail": "Invite service unavailable"}
```

- [ ] **Step 2: Rodar os testes para confirmar a falha**

Run:

```bash
cd linx_core/services/identity_api
poetry run pytest -q tests/test_invite.py
```

Expected: FAIL/ERROR; a rota ainda não existe.

- [ ] **Step 3: Implementar o router**

Criar `src/identity_api/routes/invite.py`:

```python
import json
import logging
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.models.tenant import Tenant
from linx_shared.schemas.user import InviteCreate, InviteResponse
from redis import Redis
from redis.exceptions import RedisError

from identity_api.redis_client import get_redis
from identity_api.routes.tenant import get_tenant_or_404

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/tenant", tags=["Invites"])

INVITE_TOKEN_TTL = timedelta(hours=48)
INVITE_TOKEN_TTL_SECONDS = int(INVITE_TOKEN_TTL.total_seconds())


@router.post(
    "/{tenant_id}/invite",
    status_code=status.HTTP_201_CREATED,
    response_model=InviteResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "Missing credentials"},
        status.HTTP_403_FORBIDDEN: {"description": "Admin required"},
        status.HTTP_404_NOT_FOUND: {"description": "Tenant not found"},
        status.HTTP_422_UNPROCESSABLE_ENTITY: {"description": "Invalid data"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Invite service unavailable"
        },
    },
)
def invite_user(
    payload: InviteCreate,
    tenant: Tenant = Depends(get_tenant_or_404),
    redis: Redis = Depends(get_redis),
) -> InviteResponse:
    token = secrets.token_urlsafe(32)
    stored = json.dumps(
        {
            "tenant_id": str(tenant.id),
            "email": payload.email,
            "role": payload.role,
        }
    )
    try:
        redis.setex(
            f"invite:{token}",
            INVITE_TOKEN_TTL_SECONDS,
            stored,
        )
    except RedisError as exc:
        logger.warning(
            "invite.redis_unavailable tenant_id=%s", tenant.id
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Invite service unavailable",
        ) from exc

    logger.info(
        "invite.created tenant_id=%s role=%s", tenant.id, payload.role
    )
    return InviteResponse(invite_token=token)
```

- [ ] **Step 4: Incluir o router na aplicação**

Em `main.py`, importar:

```python
from identity_api.routes.invite import router as invite_router
```

Incluir junto de `user_router` (admin-only):

```python
    application.include_router(invite_router, dependencies=admin)
```

- [ ] **Step 5: Rodar os testes do convite**

Run:

```bash
poetry run pytest -q tests/test_invite.py
```

Expected: PASS (7 testes).

- [ ] **Step 6: Atualizar o OpenAPI e o teste de contrato**

Adicionar em `tests/test_openapi.py`:

```python
def test_openapi_exposes_invite_endpoint():
    paths = _openapi()["paths"]

    post = paths["/api/v1/tenant/{tenant_id}/invite"]["post"]
    assert post["responses"]["201"]
    schema = _openapi()["components"]["schemas"]["InviteResponse"]
    assert "invite_token" in schema["properties"]
```

Regenerar o stub:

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

Expected: PASS, incluindo `test_openapi_stub_file_matches_live_spec`.

- [ ] **Step 7: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-80-invite-user
git add linx_core/services/identity_api/src/identity_api/routes/invite.py \
  linx_core/services/identity_api/src/identity_api/main.py \
  linx_core/services/identity_api/tests/test_invite.py \
  linx_core/services/identity_api/tests/test_openapi.py \
  docs/openapi-stub.json
git commit -m "feat(backend): gera convite de usuário com TTL no Redis (#80)"
```

---

### Task 4: `REDIS_URL` no Compose, K8s e `.env.example`

**Files:**
- Modify: `linx_core/docker-compose.yml`
- Modify: `linx_core/.env.example`
- Modify: `infra/kubernetes/base/linx-config.yaml`

**Interfaces:**
- Consumes: `REDIS_URL` da Task 1.
- Produces: Compose/K8s apontando para o Redis da #79 no DB 1.

- [ ] **Step 1: Adicionar no Compose**

No `identity_api.environment`, junto de `RATE_LIMIT_STORAGE_URI`:

```yaml
      - REDIS_URL=redis://redis:6379/1
```

Não alterar o serviço `redis` (já criado pela #79).

- [ ] **Step 2: Adicionar no `.env.example`**

No bloco de Redis/rate limiting, adicionar:

```dotenv
# Redis de convites (#80), DB 1 separado do rate limit (DB 0).
REDIS_URL=redis://localhost:6379/1
```

- [ ] **Step 3: Adicionar no ConfigMap do K8s**

Em `infra/kubernetes/base/linx-config.yaml`, junto das variáveis de rate limit:

```yaml
  REDIS_URL: "redis://redis.linx.svc.cluster.local:6379/1"
```

- [ ] **Step 4: Validar**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-80-invite-user
POSTGRES_PASSWORD=x CHIRPSTACK_API_TOKEN=x SERVICE_TOKEN=x \
  PROVISIONER_SERVICE_TOKEN=x APP_SERVICE_TOKEN_PEPPER=x DOCKER_GID=990 \
  RABBITMQ_ADMIN_PASSWORD=x \
  docker compose -f linx_core/docker-compose.yml config -q
kubectl kustomize infra/kubernetes/base >/dev/null
```

Expected: ambos exit 0. Se o Compose exigir `.env`, crie temporariamente a
partir do `.env.example` e remova depois.

- [ ] **Step 5: Commit**

```bash
git add linx_core/docker-compose.yml linx_core/.env.example \
  infra/kubernetes/base/linx-config.yaml
git commit -m "feat(devops): configura Redis de convites (#80)"
```

---

### Task 5: Documentação

**Files:**
- Modify: `linx_core/README.md`
- Modify: `infra/kubernetes/README.md`

**Interfaces:**
- Consumes: comportamento das Tasks 1–4.
- Produces: runbook do endpoint e da variável `REDIS_URL`.

- [ ] **Step 1: Documentar no README do linx_core**

Na tabela de rotas do `identity_api`, adicionar:

```markdown
| `POST` | `/api/v1/tenant/{tenant_id}/invite` | Gera convite admin-only (TTL 48h no Redis). |
```

Adicionar após a seção de rate limiting:

```markdown
### Convites de usuário (#80)

`POST /api/v1/tenant/{tenant_id}/invite` exige admin global (JWT) ou
`X-Service-Token`. Gera `invite:{token}` no Redis (`REDIS_URL`, DB 1) com
`{tenant_id, email, role}` e TTL de 48h. A resposta é `{"invite_token": "..."}`;
o frontend monta o link de convite.
```

- [ ] **Step 2: Documentar no README do Kubernetes**

Na seção de Redis/rate limiting, adicionar:

```markdown
- `REDIS_URL` aponta para o Redis interno no DB 1 e é usado pelos convites
  (`invite:{token}`, TTL 48h).
- A imagem do `identity-api` precisa ser rebuildada após mudanças de código
  antes do rollout.
```

- [ ] **Step 3: Verificar**

```bash
grep -n "tenant/{tenant_id}/invite\|Convites de usuário" linx_core/README.md
grep -n "REDIS_URL" infra/kubernetes/README.md
```

- [ ] **Step 4: Commit**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-80-invite-user
git add linx_core/README.md infra/kubernetes/README.md
git commit -m "docs(backend): documenta convites de usuário (#80)"
```

---

### Task 6: Validação final

**Files:** nenhum (verificação).

- [ ] **Step 1: Suite e linters**

```bash
cd linx_core/services/identity_api
DATABASE_URL='postgresql+psycopg://linx:ci-db-pass@localhost:5432/linx' \
  poetry run pytest -q
poetry run black --check src tests
poetry run isort --check-only src tests
poetry run flake8 src tests
poetry run mypy src tests
```

Expected: todos exit 0.

- [ ] **Step 2: Compose, K8s e segredos**

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx-80-invite-user
docker compose -f linx_core/docker-compose.yml config -q
kubectl kustomize infra/kubernetes/base >/dev/null
git grep -nE 'BEGIN (RSA )?PRIVATE KEY' -- ':!docs/**' || true
git status --short
```

Expected: configs válidos, nenhuma chave, worktree limpo.

- [ ] **Step 3: Smoke manual com Redis/fakeredis**

Com a API no ar e `REDIS_URL` acessível:

```bash
TENANT_ID=<uuid>
TOKEN=$(curl -s -X POST "http://localhost:8000/api/v1/tenant/$TENANT_ID/invite" \
  -H "Authorization: Bearer <admin_jwt>" \
  -H "Content-Type: application/json" \
  -d '{"email":"novo@example.com","role":"member"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["invite_token"])')
# Em Compose:
docker compose -f linx_core/docker-compose.yml exec redis \
  redis-cli TTL "invite:$TOKEN"   # ~172800
```

Expected: TTL positivo próximo de 172800.

- [ ] **Step 4: Preparar PR (somente com autorização)**

```bash
git push -u origin feat/80-invite-user
gh pr create --base feat/79-rate-limiting \
  --head feat/80-invite-user \
  --title "feat(backend): convite de usuário com TTL no Redis (#80)" \
  --body "Closes #80. Stacked on #332; retarget para develop após o merge da #79."
```

Expected: PR criada contra `feat/79-rate-limiting`; sem merge automático.

---

## Self-Review

**1. Cobertura da spec:**
- Endpoint/201 → Task 3.
- Request/schema/role → Tasks 2–3.
- Token/Redis/TTL 48h → Task 3.
- 404/401/403/422/503 → Task 3.
- `REDIS_URL` Compose/K8s/.env → Task 4.
- OpenAPI stub → Task 3.
- Docs → Task 5.
- Validação → Task 6.

**2. Placeholders:** nenhum `TBD`; nomes de campos, path, TTL e status definidos.

**3. Consistência:**
- `InviteCreate`/`InviteResponse` usados iguais em schema, router e OpenAPI.
- `invite:{token}` e `REDIS_URL` iguais em código, Compose, K8s e docs.
- `get_tenant_or_404` reutilizado de `routes/tenant.py`.
- `admin` dependencies reutilizadas de `main.py`.

**4. Review Focus coberto:** TTL (Task 3), 503 (Task 3), admin-only (Task 3),
404 sem Redis (Task 3), OpenAPI (Task 3), stack dependency (header/PR).

**5. Proporção:** o plano fixa contratos, valores e testes; não transcreve
o corpo de helpers já existentes.
