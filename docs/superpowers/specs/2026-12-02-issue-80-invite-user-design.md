# Issue #80 — Convite de usuário para tenant

## Intenção

Fechar o fluxo de onboarding de membros (UC02) no backend: um admin gera um
token de convite para um e-mail e papel em um tenant. O token fica no Redis
por 48h e contém `tenant_id`, `email` e `role`.

## Objetivos

- `POST /api/v1/tenant/{tenant_id}/invite` retorna `201` com `invite_token`.
- Token gerado com `secrets.token_urlsafe(32)`.
- Chave `invite:{token}` no Redis, valor JSON
  `{"tenant_id": "...", "email": "...", "role": "admin|member"}`.
- TTL de 48h (`172800` segundos).
- Tenant inexistente retorna `404`; payload inválido retorna `422`.
- Endpoint admin-only: admin global por JWT ou `X-Service-Token` interno.
- Redis indisponível retorna `503`, sem vazar token.
- Contrato no `openapi-stub.json` regenerado.

## Não-objetivos

- Fluxo de aceite do convite, criação de `TenantUser`, login do convidado.
- Envio de e-mail do convite.
- RBAC por tenant (`TenantUser.is_admin`); a autorização desta issue usa o
  admin global existente via `require_admin`.
- Hash do token no Redis (a issue especifica `invite:{token}`).
- Revogação/listagem de convites.
- Alterar o rate limiting ou a borda TLS.

## Restrições

- Branch empilhada em `feat/79-rate-limiting` (PR #332), que fornece o Redis
  interno; após o merge da #79, a branch será retargetada para `develop`.
- `fastapi 0.141.x`, `redis 5.x`, Python 3.12.
- `fakeredis` apenas em dependências de desenvolvimento/teste.
- Redis interno no Compose/K8s, sem senha/persistência (herdado da #79).
- Nenhum token/segredo em log ou no Git.
- Contrato do frontend (`client/frontend/openapi-stub.yaml`): request
  `{email, role}`; response 201 `{invite_token, invite_link?}`. O backend
  devolve `invite_token`; `invite_link` é montado pelo frontend.

## Abordagens consideradas

1. **Endpoint no `identity_api` + Redis + schema compartilhado (escolhida).**
   Segue o contrato já usado pelo frontend e reutiliza o Redis do stack.
2. Endpoint no `tenant_app`: rejeitada — o convite é do plano de controle e
   precisa de admin/JWT do `identity_api`.
3. Token JWT assinado em vez de Redis: rejeitada — a issue exige TTL no Redis
   e o token não precisa ser verificável sem estado.

## Desenho

### Contrato HTTP

```http
POST /api/v1/tenant/{tenant_id}/invite
Authorization: Bearer <access JWT>   # ou X-Service-Token interno
Content-Type: application/json

{"email": "novo@example.com", "role": "member"}
```

Resposta `201`:

```json
{"invite_token": "..."}
```

Erros:

- `404 Tenant not found!` para tenant inexistente.
- `422` para UUID inválido, e-mail inválido ou role fora de `admin|member`.
- `401` sem credencial; `403` para JWT de usuário não-admin.
- `503 Invite service unavailable` se o Redis falhar.
- `429` pode vir do rate limiting global (herdado da #79).

### Schema

Em `linx_shared/schemas/user.py`:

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

O `openapi-stub.yaml` do frontend já define `InviteRequest`/`InviteResponse`;
o backend segue os mesmos nomes de campos.

### Rota

Novo módulo `identity_api/routes/invite.py`:

- `APIRouter(prefix="/api/v1/tenant", tags=["Invites"])`.
- `POST /{tenant_id}/invite`, `status_code=201`,
  `response_model=InviteResponse`.
- `tenant: Tenant = Depends(get_tenant_or_404)` valida existência/UUID.
- `payload: InviteCreate` valida email/role.
- `redis: Redis = Depends(get_redis)`.
- `INVITE_TOKEN_TTL = timedelta(hours=48)`.
- `token = secrets.token_urlsafe(32)`.
- `payload_json = json.dumps({"tenant_id": str(tenant.id), "email": payload.email, "role": payload.role})`.
- `redis.setex(f"invite:{token}", int(INVITE_TOKEN_TTL.total_seconds()), payload_json)`.
- `RedisError` → log `invite.redis_unavailable tenant_id=...` e `HTTPException(503, "Invite service unavailable")`.
- Log de sucesso apenas com `tenant_id` e `role`; nunca email/token.

O router é incluído em `main.py` com as dependências `admin` já usadas por
`/api/v1/user`:

```python
application.include_router(invite_router, dependencies=admin)
```

O `get_tenant_or_404` existente em `routes/tenant.py` é reutilizado para não
duplicar a busca/404.

### Redis

`identity_api/redis_client.py`:

```python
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

- O client é construído sob demanda no primeiro `get_redis`; o lifespan de
  `main.py` apenas chama `close_redis()` no shutdown.
- `REDIS_URL` é uma configuração própria, separada de
  `RATE_LIMIT_STORAGE_URI`; usa o DB 1 (`.../1`) para não colidir com os
  contadores de rate limit no DB 0.
- Default local: `redis://localhost:6379/1`; Compose/K8s sobrescrevem.
- Validação de startup aceita apenas `redis://`/`rediss://`; `repr=False`.
- Testes injetam `fakeredis.FakeRedis(decode_responses=True)` via override de
  `get_redis`; nenhum teste conecta no Redis real.

### Deploy

- `linx_core/docker-compose.yml`: adicionar
  `REDIS_URL=redis://redis:6379/1` ao `identity_api`.
- `infra/kubernetes/base/linx-config.yaml`:
  `REDIS_URL: "redis://redis.linx.svc.cluster.local:6379/1"`.
- `linx_core/.env.example`: documentar `REDIS_URL` local.
- O Redis já é provisionado pela #79 (Compose/K8s), sem mudança de serviço.

### OpenAPI e frontend

- Regenerar `docs/openapi-stub.json` com `app.openapi()`; o teste
  `test_openapi_stub_file_matches_live_spec` exige igualdade.
- Adicionar um teste em `test_openapi.py` para o path/método/201.
- `client/frontend/openapi-stub.yaml` já contém o contrato; não alterar o
  frontend nesta issue.

## Critérios de aceite

- [ ] `POST /api/v1/tenant/{tenant_id}/invite` retorna 201 e `invite_token`.
- [ ] Redis recebe `invite:{token}` com JSON contendo tenant_id, email e role.
- [ ] `TTL invite:{token}` retorna aproximadamente `172800` segundos.
- [ ] Tenant inexistente → 404; payload inválido → 422.
- [ ] Sem credencial → 401; JWT não-admin → 403; admin/service token → 201.
- [ ] Redis indisponível → 503, sem token na resposta/log.
- [ ] `docs/openapi-stub.json` idêntico a `app.openapi()`.
- [ ] Testes e linters do identity_api passam.

## Testes e verificação

```bash
cd linx_core/services/identity_api
poetry run pytest -q
poetry run black --check src tests
poetry run isort --check-only src tests
poetry run flake8 src tests
poetry run mypy src tests

cd ../..
POSTGRES_PASSWORD=x CHIRPSTACK_API_TOKEN=x SERVICE_TOKEN=x \
  PROVISIONER_SERVICE_TOKEN=x APP_SERVICE_TOKEN_PEPPER=x DOCKER_GID=990 \
  RABBITMQ_ADMIN_PASSWORD=x \
  docker compose -f linx_core/docker-compose.yml config -q
kubectl kustomize infra/kubernetes/base >/dev/null
```

Verificação manual com Redis real/Compose:

```bash
# criar tenant e obter um admin JWT, então:
curl -s -X POST "http://localhost:8000/api/v1/tenant/<tenant_id>/invite" \
  -H "Authorization: Bearer <admin_jwt>" \
  -H "Content-Type: application/json" \
  -d '{"email":"novo@example.com","role":"member"}'
docker compose -f linx_core/docker-compose.yml exec redis \
  redis-cli TTL "invite:<token>"   # ~172800
```

## Riscos e mitigação

- **Redis fora do ar:** 503 explícito; não cria convite parcial.
- **Token em log:** logs só com tenant_id/role; nunca token/email.
- **Admin global x admin de tenant:** documentado como limitação; o RBAC por
  tenant fica para uma issue futura.
- **Stack dependency:** a branch #80 depende da #79; retarget após o merge.
- **Token como bearer:** quem tiver o token pode aceitar o convite; TTL curto
  e Redis interno mitigam. Não versionar/logar o token.

## Rollout

1. Aplicar o merge da #79 (Redis) e retargetar a #80 para `develop`.
2. Configurar `REDIS_URL` no Compose/K8s.
3. Subir o `identity_api` e validar criação/TLL do convite.
4. Monitorar erros `invite.redis_unavailable`.

## Fora de escopo

- Aceite do convite, criação de usuário `TenantUser`, e-mail, revogação,
  listagem, RBAC por tenant e rate limiting específico de convites.
