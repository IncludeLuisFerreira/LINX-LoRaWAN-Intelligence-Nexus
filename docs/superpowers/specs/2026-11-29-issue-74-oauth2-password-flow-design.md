# Design — #74: OAuth2 password flow (`POST /auth/login` JWT)

**Data:** 2026-11-29
**Issue:** #74 — `feat(backend): OAuth2 password flow (POST /auth/login JWT)`
**Serviço:** `linx_core/services/identity_api`

## Intent e por quê

O SaaS precisa de um ponto de entrada de autenticação de usuário. O login
valida e-mail/senha contra a tabela `user`, emite um access token JWT de curta
duração e um refresh token de longa duração em cookie `httpOnly`. O access
token é consumido pela UI e pelo `client_agent` (que já valida RS256 via
`JWT_PUBLIC_KEY`, issue #83).

A issue original citava `saas_backend/` e `passlib`/bcrypt. O repositório atual
usa `linx_core/services/identity_api` e argon2id; este design segue o estado
real do código, não o texto legado da issue.

## Goals

- `POST /api/v1/auth/login` com JSON `{ "email", "password" }` para o frontend.
- `POST /api/v1/auth/token` com `OAuth2PasswordRequestForm` para clientes
  OAuth2/Swagger.
- Access token RS256 com TTL de 15 minutos.
- Refresh token RS256 com TTL de 7 dias, apenas em cookie `httpOnly`.
- `401` genérico para credenciais inválidas, e-mail inexistente ou usuário
  inativo.
- Chave privada JWT obrigatória e validada no startup (fail-fast).
- OpenAPI do backend regenerado e coberto por teste.

## Non-goals

- bcrypt / issue #75: o hash existente é argon2id e permanece; #75 fica
  superseded.
- `POST /api/v1/auth/refresh` (#76), revogação/rotação de refresh token.
- RBAC, tabelas de permissões e middleware `require_permission` (#77).
- Rate limiting no login (#79).
- Convite de usuário (#80).
- Alterações no frontend; o contrato JSON já é o consumido por `#69`.
- Validação de JWT do usuário nos endpoints REST do `identity_api`. Hoje esses
  endpoints são protegidos apenas por `X-Service-Token`; mudar isso é escopo de
  outra issue.
- Alterar o `client_agent` para rejeitar `type=refresh`; fica como follow-up
  recomendado do #83.

## Constraints

- Python `>=3.12,<4.0`; CI em Python 3.12.
- FastAPI `0.141.x`.
- `PyJWT` (`pyjwt[crypto]`) com `cryptography` para RS256. **Não usar
  `python-jose`.**
- `python-multipart` é necessário para `OAuth2PasswordRequestForm`.
- Hash de senha: argon2id via `argon2.PasswordHasher`, já usado em
  `identity_api/security.py`.
- Prefixo canônico do serviço: `/api/v1`.
- Nenhuma migration de banco.

## Abordagens consideradas

1. **Endpoints separados (escolhida).** `/login` JSON e `/token` form,
   compartilhando o mesmo serviço interno de autenticação/emissão. Contrato
   limpo no OpenAPI, sem parsing manual de `Content-Type`, e atende tanto o
   frontend quanto o fluxo OAuth2.
2. **Endpoint único com parsing manual de JSON/form.** Atende os dois clientes
   em uma rota, mas polui o contrato e adiciona branching de mídia.
3. **HS256 com segredo compartilhado.** Mais simples, mas incompatível com a
   validação RS256 já implementada no `client_agent` (#83) e com separação de
   chaves. Descartada.

## Contrato de API

### `POST /api/v1/auth/login`

Público (não exige `X-Service-Token`).

Request:

```http
POST /api/v1/auth/login HTTP/1.1
Content-Type: application/json

{"email": "user@example.com", "password": "secret12345"}
```

`LoginRequest` usa `ConfigDict(str_strip_whitespace=True)` para o `email`.
A senha usa `StringConstraints(strip_whitespace=False)`: espaços nas pontas
da senha são significativos e preservados em `/login` e `/token`.

Response `200`:

```http
Content-Type: application/json
Set-Cookie: refresh_token=<jwt>; HttpOnly; Max-Age=604800; Path=/api/v1/auth; SameSite=lax
```

```json
{
  "access_token": "<jwt>",
  "token_type": "bearer",
  "expires_in": 900
}
```

O refresh token **não** aparece no corpo JSON.

Erros:

| Status | Condição |
| --- | --- |
| `401` | e-mail inexistente, senha incorreta ou usuário inativo |
| `422` | JSON inválido, e-mail malformado, senha vazia ou >128 caracteres |

O `401` inclui `WWW-Authenticate: Bearer` e detalhe genérico
`"Invalid email or password"`.

### `POST /api/v1/auth/token`

Público. Mesmo contrato de sucesso do `/login`, mas recebe
`application/x-www-form-urlencoded` com `username` (interpretado como e-mail) e
`password` via `OAuth2PasswordRequestForm`.

```bash
curl -i -X POST http://localhost:8000/api/v1/auth/token \
  -d 'username=user@example.com&password=secret12345'
```

Em erro, a semântica é deliberadamente diferente do `/login`:

| Status | Condição |
| --- | --- |
| `422` | campo obrigatório ausente **ou vazio** no form (`username`/`password`) |
| `401` | e-mail malformado/inexistente, senha >128 chars, senha incorreta ou usuário inativo |

O FastAPI/Starlette trata um campo de form vazio como ausente; por isso senha
vazia retorna `422`, não `401`. O `401` usa o mesmo detalhe genérico e
`WWW-Authenticate: Bearer`.

## JWT

Algoritmo: **RS256**. Chave privada em `JWT_PRIVATE_KEY` (PEM RSA, mínimo 2048
bits). A chave pública correspondente é configurada no `client_agent` via
`JWT_PUBLIC_KEY`; o par precisa ser o mesmo.

### Claims do access token

| Claim | Tipo | Conteúdo |
| --- | --- | --- |
| `sub` | string | UUID do usuário |
| `email` | string | e-mail normalizado |
| `is_admin` | boolean | `user.is_admin` |
| `type` | string | `"access"` |
| `iat` | int | emissão em Unix UTC |
| `exp` | int | `iat + 900` |

Sem `permissions` por enquanto (#77 não implementado).

### Claims do refresh token

| Claim | Tipo | Conteúdo |
| --- | --- | --- |
| `sub` | string | UUID do usuário |
| `type` | string | `"refresh"` |
| `jti` | string | UUID v4 único por emissão |
| `iat` | int | emissão em Unix UTC |
| `exp` | int | `iat + 604800` |

O `jti` prepara revogação/rotação futura (#76).

## Proveniência e distribuição da chave

Não existe par de chaves JWT versionado nem configurado no repositório hoje:
`client_agent/.env.example` tem `JWT_PUBLIC_KEY` vazio e o `identity_api` não
tem chave privada. Este issue estabelece o primeiro par.

- Gerar **um par por ambiente** (dev/staging/prod); nunca reutilizar a chave de
  dev em produção.
- A chave privada fica apenas no `identity_api` (`JWT_PRIVATE_KEY`).
- A chave pública correspondente fica no `client_agent` (`JWT_PUBLIC_KEY`).
- Se já existir um par configurado fora do repositório, o operador deve
  reutilizá-lo ou fazer um cutover coordenado; gerar um par novo sem atualizar
  o agente invalida todos os tokens.

Comandos:

```bash
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 \
  -out jwt_private.pem
openssl pkey -in jwt_private.pem -pubout -out jwt_public.pem
```

Para variáveis de ambiente em uma linha, converter `\n` do mesmo modo do
`JWT_PRIVATE_KEY`.

Ordem de rollout: subir o `identity_api` com a chave privada e o `client_agent`
com a pública correspondente na mesma janela. Tokens emitidos com a chave
antiga deixam de ser aceitos pelo agente novo; usuários precisam logar de novo.

## Cookie de refresh

| Atributo | Valor |
| --- | --- |
| nome | `refresh_token` |
| `HttpOnly` | sempre |
| `Secure` | apenas quando `ENVIRONMENT=production` |
| `SameSite` | `Lax` |
| `Path` | `/api/v1/auth` |
| `Max-Age` | `604800` |

O cookie fica restrito às rotas de auth; o frontend não consegue lê-lo.

## Autenticação e segurança

- E-mail normalizado com `strip().lower()` e buscado com
  `func.lower(User.email) == email`.
- `verify_password` usa argon2id; hash inválido/corrompido retorna `False`.
- Quando o e-mail não existe, a senha é verificada contra um hash dummy para
  reduzir diferença de timing entre usuário existente e inexistente.
- Usuário inativo é tratado como credencial inválida (`401`), sem revelar o
  estado da conta.
- Logs registram apenas `auth.login_succeeded user_id=...` ou
  `auth.login_failed`; nunca senha, hash ou e-mail.
- O access token não é validado pelo `identity_api` nesta issue. O
  `client_agent` valida RS256/exp com a chave pública.

## Configuração

Novo campo em `IdentitySettings`:

```python
jwt_private_key: str = ""
```

Validação no startup:

- normaliza `\n` literais (PEM em uma linha) para quebras reais;
- rejeita vazio/placeholder conhecido via `require_secret`;
- exige PEM de chave privada RSA;
- exige `key_size >= 2048`.

Falha de validação impede o serviço de subir.

Geração local:

```bash
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 \
  -out jwt_private.pem
```

Para `.env`/Secret em uma linha:

```bash
python -c 'from pathlib import Path; print(Path("jwt_private.pem").read_text().replace("\n", "\\n"))'
```

## Componentes e interfaces

### `identity_api/config.py`

- `IdentitySettings.jwt_private_key: str`
- validador `_validate_jwt_private_key(value: str) -> str`

### `identity_api/security.py`

- `verify_password(password: str, password_hash: str) -> bool`
- `create_access_token(user: User) -> str`
- `create_refresh_token(user: User) -> str`
- `DUMMY_PASSWORD_HASH: str`
- constantes `JWT_ALGORITHM`, `ACCESS_TOKEN_TYPE`, `REFRESH_TOKEN_TYPE`,
  `ACCESS_TOKEN_TTL`, `REFRESH_TOKEN_TTL`

### `identity_api/routes/auth.py` (novo)

- `LoginRequest` (`email: EmailStr`, `password: str`) com
  `model_config = ConfigDict(str_strip_whitespace=True)` para o e-mail e
  `StringConstraints(strip_whitespace=False)` na senha
- `TokenResponse` (`access_token`, `token_type`, `expires_in`)
- `router` com prefixo `/api/v1/auth`
- `POST /login` (JSON)
- `POST /token` (form)
- helpers privados `_authenticate` e `_issue_session`

### `identity_api/main.py`

- inclui o `auth_router` **sem** `Depends(verify_service_token)`.
- demais routers permanecem protegidos por `X-Service-Token`.

## Persistência

Nenhuma alteração de schema, migration ou tabela. A tabela `user` já contém
`email`, `password_hash`, `is_admin`, `is_active`.

## Observabilidade

Logs estruturados simples, sem PII:

- sucesso: `auth.login_succeeded user_id=<uuid>`
- falha: `auth.login_failed`

Métricas de login/rate limit ficam para #79.

## Deploy e operação

- `linx_core/identity_api.env.example`: novo env file exclusivo do
  `identity_api` com `JWT_PRIVATE_KEY`.
- `linx_core/.env.example`: **não** contém a chave; apenas aponta para o env
  file dedicado.
- `linx_core/docker-compose.yml`: `identity_api` usa `.env` +
  `identity_api.env`; os demais serviços continuam só com `.env`.
- `infra/kubernetes/linx-jwt-secret.example.env`: novo Secret dedicado.
- `infra/kubernetes/linx-secrets.example.env`: **não** contém a chave.
- `infra/kubernetes/base/identity-api.yaml`: referencia `linx-jwt-secret`
  apenas no container principal; initContainers não recebem a chave.
- `infra/kubernetes/README.md`: criar os dois Secrets e documentar o escopo.
- `linx_core/README.md`: tabela de variáveis e passo de setup local.
- `docs/linx_core/README.md`: symlink para o README acima.
- O Secret `linx-jwt-secret` precisa ser recriado antes do rollout; o
  `identity_api` não sobe sem a chave.
- A chave privada nunca deve ser commitada; apenas placeholders nos exemplos.
- A chave privada não pode ir para o `.env`/`linx-secrets` compartilhado, que
  é injetado em Postgres, RabbitMQ, workers e `docker_provisioner`.
- O par de chaves deve ser compartilhado com o `client_agent`
  (`JWT_PUBLIC_KEY`).

## Critérios de aceite

- [ ] `POST /api/v1/auth/login` (JSON) retorna `access_token` com `exp` de
      15 min e define `refresh_token` `httpOnly` com `exp` de 7 dias.
- [ ] `POST /api/v1/auth/token` (form) retorna o mesmo contrato.
- [ ] Senha incorreta, e-mail inexistente e usuário inativo retornam `401`
      genérico, sem cookie.
- [ ] O corpo JSON não contém `refresh_token`.
- [ ] Access token tem `type=access`, `sub`, `email`, `is_admin`, sem
      `permissions`.
- [ ] Refresh token tem `type=refresh`, `sub` e `jti` UUID v4.
- [ ] Tokens são RS256 e validáveis pela chave pública correspondente.
- [ ] `JWT_PRIVATE_KEY` ausente/inválida impede o startup.
- [ ] Rotas de auth são públicas; demais routers continuam exigindo
      `X-Service-Token`.
- [ ] `docs/openapi-stub.json` regenerado e teste de contrato passando.
- [ ] Testes, black, isort, flake8 e mypy do `identity_api` passando.

## Riscos e pontos de atenção

1. **Rollout com fail-fast.** O `identity_api` não sobe sem a chave. O Secret
   do Kubernetes/Compose precisa ser atualizado antes.
2. **Par de chaves divergente.** Se `JWT_PRIVATE_KEY` e `JWT_PUBLIC_KEY` não
   forem do mesmo par, o `client_agent` rejeita os tokens com `401`.
3. **Hashes legados.** Usuários gravados por outro sistema com bcrypt não
   autenticam no fluxo argon2. O CRUD atual só grava argon2; se houver dados
   legados, será necessário reset/migração fora desta issue.
4. **JWT não protege a API REST.** O `identity_api` continua confiando no
   `X-Service-Token` injetado pelo nginx. Autenticação/autorização de usuário
   nos endpoints REST depende de issue futura.
5. **UI sem permissões.** Como o token não terá claim `permissions`, os gates
   `<Can>` do frontend (ex.: tela de gestão de usuários) não renderizam até o
   RBAC real (#77) definir as permissões.
6. **`type` não é checado pelo client agent.** O `client_agent` (#83) valida
   assinatura/exp, mas não rejeita `type=refresh`. Um refresh token roubado
   poderia ser aceito em `/api/v1/agent/me` até um follow-up do #83 validar o
   claim `type`. Não expandir o escopo da #74 para alterar o agente.
7. **Whitespace em senha.** O `model_config` remove espaços do e-mail, mas a
   senha usa `StringConstraints(strip_whitespace=False)`; senhas com espaço
   inicial/final continuam válidas e consistentes em `/login` e `/token`.
