# Design — #76: `POST /api/v1/auth/refresh`

**Data:** 2026-12-01
**Issue:** #76 — `feat(backend): POST /auth/refresh`
**Serviço:** `linx_core/services/identity_api`

## Intent e por quê

Renovar o access token JWT sem exigir senha novamente, validando o refresh
token RS256 emitido pelo login (#74) e mantendo o mesmo contrato de resposta.
O endpoint mantém a sessão viva enquanto o refresh token de 7 dias for válido.

## Goals

- `POST /api/v1/auth/refresh` público, lendo o cookie `refresh_token`.
- Validar assinatura RS256, `exp`, `type == "refresh"` e `sub`.
- Buscar o usuário atual pelo `sub` e exigir `is_active`.
- Emitir novo access token RS256 com TTL de 15 minutos.
- Devolver o mesmo contrato do login, sem refresh token no corpo.
- `401` uniforme para qualquer falha, sem vazar estado do usuário.

## Non-goals

- Rotação/revogação de refresh token por `jti` (follow-up).
- Nova setting `JWT_PUBLIC_KEY`; a pública é derivada da privada.
- Alterações no frontend, `client_agent`, RBAC ou rate limiting.
- Alteração de schema, migration ou tabela.
- Alteração do contrato de `/login` e `/token`.

## Constraints

- Python `>=3.12,<4.0`; CI em Python 3.12.
- FastAPI `0.141.x`; PyJWT (`pyjwt[crypto]`); **não** usar `python-jose`.
- Prefixo canônico do serviço: `/api/v1`.
- Linha máxima de 79 caracteres; black, isort, flake8 e mypy.
- Cobertura mínima de 70% no `identity_api`.

## Contrato de API

### `POST /api/v1/auth/refresh`

Público (não exige `X-Service-Token` nem `Authorization`).

Request:

```http
POST /api/v1/auth/refresh HTTP/1.1
Cookie: refresh_token=<jwt>
X-Requested-With: XMLHttpRequest
```

Sem body. O header `X-Requested-With: XMLHttpRequest` é obrigatório desde o
hardening do cookie (#297): formulários HTML cross-site não conseguem definir
headers customizados, então a ausência/diferença retorna `403`.

Response `200`:

```http
Content-Type: application/json
Cache-Control: no-store
Pragma: no-cache
```

```json
{
  "access_token": "<jwt>",
  "token_type": "bearer",
  "expires_in": 900
}
```

O refresh token **não** aparece no corpo e **não** há `Set-Cookie`: não há
rotação nesta issue.

Erros:

| Status | Condição |
| --- | --- |
| `401` | cookie ausente, JWT malformado, assinatura inválida, expirado, `alg` diferente de RS256, claims obrigatórias ausentes, `type != "refresh"`, `sub` inválido, usuário inexistente ou inativo |
| `403` | header `X-Requested-With: XMLHttpRequest` ausente ou com valor diferente |

Corpo do `403`:

```json
{"detail": "Missing or invalid anti-CSRF header"}
```

Corpo do `401`:

```json
{"detail": "Invalid refresh token"}
```

Headers do `401`:

```http
WWW-Authenticate: Bearer
```

Sem `Set-Cookie` de limpeza. O cliente trata o `401` redirecionando para o
login, que sobrescreve o cookie no próximo sucesso.

O FastAPI pode declarar `422` no OpenAPI por causa do parâmetro de cookie
opcional. Na prática nenhum valor dispara `422` (`str | None`); não faz parte
dos critérios de aceite.

## Validação do token

1. Ler o cookie `refresh_token`; ausente → `401`.
2. `jwt.decode` com `algorithms=["RS256"]` e
   `options={"require": ["exp", "sub", "type"]}`.
3. Exigir `type == "refresh"`.
4. Exigir `sub` string e converter para `UUID`.
5. Buscar `User` por PK; exigir existência e `is_active`.
6. Emitir access token com os dados atuais do usuário.

Qualquer falha vira `ValueError` interno e a rota traduz para o `401`
uniforme. Nenhum motivo específico vai para a resposta.

## Chave pública

Sem nova setting. A chave pública é derivada da `JWT_PRIVATE_KEY` e memoizada
com `functools.lru_cache(maxsize=1)`, evitando recomputar o objeto
criptográfico a cada request. O par de chaves é sempre coerente.

## Componentes e interfaces

### `identity_api/security.py`

- `_jwt_public_key() -> str` com `@lru_cache(maxsize=1)`.
- `decode_refresh_token(token: str) -> UUID`, levantando `ValueError` para
  token inválido, expirado, tipo errado, claims ausentes ou `sub` inválido.

### `identity_api/routes/auth.py`

- `INVALID_REFRESH_TOKEN = "Invalid refresh token"`.
- `_refresh_unauthorized() -> NoReturn`.
- `_token_response(user, response) -> TokenResponse`, extraído de
  `_issue_session`, aplicando `Cache-Control`/`Pragma`.
- `_issue_session` mantém o comportamento atual de login (refresh + cookie).
- `POST /refresh` com `Cookie()` opcional e `Depends(get_db)`.

### Testes

- `tests/test_security.py`: decode válido, access token, expirado, sem `exp`,
  outra chave, HS256, `sub` não-UUID e cache da pública.
- `tests/test_auth.py`: contrato de sucesso, cookie ausente, token inválido,
  access token como refresh, expirado, usuário desconhecido, `sub` malformado,
  usuário inativo, estado atual do usuário e ausência de `X-Service-Token`.
- `tests/test_openapi.py`: rota, parâmetro de cookie, `401` e ausência de
  `X-Service-Token`.

### `docs/openapi-stub.json`

Regenerado a partir de `app.openapi()`.

## Persistência

Nenhuma alteração de schema, migration ou tabela. A tabela `user` já contém
`email`, `password_hash`, `is_admin`, `is_active`.

## Observabilidade

- Sucesso: `auth.refresh_succeeded user_id=<uuid>`.
- Falha: `auth.refresh_failed`.
- Nunca logar token, cookie, assinatura ou e-mail.

## Segurança e riscos

1. **Sem rotação:** token roubado continua válido por até 7 dias. Rotação e
   revogação por `jti` ficam para follow-up, conforme a issue.
2. **CSRF:** mitigado por `SameSite=Strict` em produção (`Lax` fora) e
   `Path=/api/v1/auth`, complementados pelo header obrigatório
   `X-Requested-With: XMLHttpRequest` (#297). Não há token CSRF stateful.
   O frontend é servido pelo proxy same-origin do Vite/nginx, então o
   `Strict` não bloqueia o fluxo legítimo: o `POST /auth/refresh` parte da
   mesma origem da página.
3. **Cache da chave:** assume chave imutável durante o processo; troca exige
   restart, comportamento já existente do startup fail-fast.
4. **Enumeração de usuários:** o `401` é idêntico para todas as falhas.
5. **`lru_cache`:** a chave derivada é pública e não sensível; a privada
   continua apenas na config do serviço.

## Critérios de aceite

- [ ] Refresh válido retorna novo access RS256 com `expires_in=900`.
- [ ] `exp` do access emitido é `iat+900`.
- [ ] Refresh expirado, inválido, adulterado, `type != "refresh"`, `sub`
      inválido, usuário inexistente ou inativo retorna `401` uniforme.
- [ ] `401` inclui `WWW-Authenticate: Bearer` e não inclui `Set-Cookie`.
- [ ] Ausência/valor incorreto de `X-Requested-With` retorna `403` uniforme
      (`Missing or invalid anti-CSRF header`).
- [ ] Resposta de sucesso não contém `refresh_token` no corpo e não envia
      `Set-Cookie`.
- [ ] Endpoint usa PyJWT; nenhuma dependência nova.
- [ ] Chave pública derivada é memoizada.
- [ ] `docs/openapi-stub.json` regenerado e teste de contrato passando.
- [ ] Black, isort, flake8, mypy e pytest (cobertura ≥70%) passando.
