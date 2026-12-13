# Design — #296: Logout com revogação server-side do refresh token + sync entre abas

**Data:** 2026-12-12
**Issue:** #296 — `feat(auth): logout com revogação server-side do cookie httpOnly + sync entre abas (#256)`
**Serviços:** `linx_core/services/identity_api` (backend) e `client/frontend` (React/TS)
**Spec relacionada:** `docs/superpowers/specs/2026-12-01-issue-76-auth-refresh-design.md` (refresh), `docs/superpowers/specs/2026-12-11-issue-297-refresh-cookie-hardening-design.md` (cookie/CSRF)

## Intenção e por quê

O logout precisa, além de apagar o estado em memória e o cookie httpOnly de
refresh, **invalidar o refresh token no servidor** e **sincronizar o logout
entre abas**. Hoje, quando o logout apaga apenas o cookie, um refresh token
roubado/vazado (ou capturado antes da limpeza) continua aceito por até 7 dias
em `POST /auth/refresh`. E, sem sync, uma segunda aba mantém o access token em
memória por até 15 minutos após o logout na primeira aba.

## Estado atual (reconhecimento do código)

O issue #296 foi redigido quando `logout()` só limpava memória. Desde então,
o código evoluiu e **parte das lacunas já foi fechada** pelos merges de
#295/#297/#298:

- **Backend `POST /api/v1/auth/logout` já existe** (`routes/auth.py:296-306`):
  retorna `204` e apaga o cookie `refresh_token` (`Path=/api/v1/auth`). **Não
  há revogação server-side**: o refresh token continua válido.
- **Frontend já chama o endpoint** com `withCredentials` (a instância axios em
  `services/api.ts:223` define `withCredentials: true` globalmente) **antes de
  limpar o estado local** (`AuthContext.logout()` limpa memória, invalida
  refresh em voo e então dispara `logoutRequest()` best-effort com timeout 5s).
- **Silent refresh (#295) já mergeado** (`0a40614`): no reload, o cookie
  httpOnly restaura a sessão. É exatamente o vetor que o issue teme: sem
  revogação, um refresh token ainda-válido re-autenticaria.
- **Refresh token é JWT RS256 stateless** (`security.py:174-183`) com claim
  `jti` (UUID v4) e TTL de 7 dias; **sem rotação e sem denylist**. O cookie é
  `HttpOnly`, `Secure` conforme `cookie_secure`, `SameSite=Strict|Lax`,
  `Path=/api/v1/auth` (#297). `POST /auth/refresh` exige o header
  `X-Requested-With: XMLHttpRequest` (#297).
- **Redis já é dependência** do `identity_api` (`redis>=5.0`, `get_redis`,
  `redis_url` no DB 1) e é usado em rate limiting, convites (#80) e no
  single-use do cognito exchange (`cognito_auth.py:548`). Há `fakeredis` nos
  testes.
- **`POST /auth/logout` hoje NÃO exige o header anti-CSRF** (diferente de
  `/refresh` e `/token`).

Portanto o trabalho restante desta issue é:

1. **Revogação server-side** do refresh token (denylist por `jti` no Redis),
   consultada em `/auth/refresh` e alimentada em `/auth/logout`.
2. **Sync entre abas** via `BroadcastChannel` (recomendado) ou evento `storage`.
3. **Testes** de revogação e de sincronização.

## Goals

- `POST /auth/logout` invalida o refresh token (denylist `jti`) e limpa o
  cookie httpOnly; mantém `204` idempotente.
- `POST /auth/refresh` rejeita (`401`) refresh token cujo `jti` esteja
  revogado.
- Logout em uma aba desloga as demais abas da mesma origem.
- Testes backend (revogação) e frontend (sincronização) novos.

## Non-goals

- Rotação de refresh token a cada refresh (fora do escopo; ver #76).
- Revogação "revoga-todos-os-dispositivos" por usuário (a denylist é por `jti`
  da sessão corrente).
- Alterar contrato de `/login`, `/token` ou a emissão do access token.
- Persistir access token em `localStorage`/`sessionStorage` (proibido pelo
  projeto).

## Anti-goals

- Regressão do logout best-effort: o frontend deve continuar limpando o estado
  local mesmo se o backend estiver indisponível.
- Novo mecanismo de armazenamento stateful no frontend para o token.
- Bloquear o fluxo de login subsequente (o logout continua serializado via
  `pendingLogoutRef`).

## Constraints

- Python `>=3.12,<4.0`; FastAPI `0.141.x`; PyJWT (não `python-jose`).
- Prefixo canônico `/api/v1`; linha máx. 79; black/isort/flake8/mypy;
  cobertura ≥70% no `identity_api`.
- Frontend React 19 + TS; vitest + Testing Library (jsdom); oxlint;
  `npx tsc -b`.
- Access token somente em memória (fonte única `services/api.ts`).
- Cookie `refresh_token`: `HttpOnly`; `Path=/api/v1/auth`; `Secure`/`SameSite`
  conforme #297 — o logout deve apagar exatamente este cookie.
- Redis de aplicação via `get_redis` (DB 1), timeout curto (1s), `fakeredis`
  nos testes; nunca tocar Redis real na suíte.

## Abordagens

### A. Mecanismo de revogação server-side

**A1 — Denylist de `jti` no Redis (recomendado).**
`logout` decodifica o cookie, grava `refresh:revoked:{jti}` com TTL = 7 dias
(`REFRESH_TOKEN_TTL`); `refresh` checa a chave antes de emitir o token.
- Prós: reusa Redis já presente e o padrão single-use do cognito exchange; não
  exige migration nem muda a emissão do token; revogação imediata e
  compartilhada entre réplicas.
- Contras: depende do Redis (falha precisa de política open/closed); a
  denylist cresce linearmente com logins (limitada pelo TTL de 7 dias).

**A2 — Token versionado por usuário.** Coluna `token_version` em `user`,
embutida no refresh token; logout incrementa a versão.
- Prós: revogação em lote por usuário; sem estado extra no Redis.
- Contras: exige migration + reemissão do refresh token com a versão; invalida
  todas as sessões do usuário (não por sessão); mais invasivo.

**A3 — Denylist em memória do processo.** `set()` de `jti` no processo.
- Contras: não compartilhada entre réplicas (inaceitável em produção); some em
  restart. Rejeitada.

**Recomendação: A1** — menor mudança, reusa infra existente, granularidade por
sessão (alinhada ao issue).

### B. Sincronização entre abas

**B1 — `BroadcastChannel` (recomendado).** Canal nomeado `linx-auth`; a aba que
faz logout faz `postMessage({type:"logout"})`; as demais escutam e limpam o
estado local.
- Prós: mensagem explícita e tipada; sem efeito colateral de persistência (o
  projeto evita `localStorage` para auth por causa de XSS); mesma origem; não
  dispara na própria aba (que já se deslogou).
- Contras: suporte recente (Safari 15.4+, Chrome 54+, Firefox 38+, Edge 79+);
  feature-detect necessário para browsers antigos (graceful no-op).

**B2 — Evento `storage`.** Escrever uma flag em `localStorage`; as demais abas
recebem o evento `storage`.
- Prós: suporte histórico mais amplo.
- Contras: **não dispara na MESMA aba**; exige gravar em `localStorage`
  (persistência + superfície XSS que o projeto evita deliberadamente) e limpar
  a flag depois; semântica indireta (precisa de chave/valor convencionados).

**Recomendação: B1** — mais limpo, coerente com a decisão de "token só em
memória" e cobre o requisito real (deslogar as **outras** abas).

## Contrato de API

### `POST /api/v1/auth/logout` (alterado)

Público (não exige `Authorization`). Requer o header anti-CSRF (ver
Decisões pendentes Q4).

Request:

```http
POST /api/v1/auth/logout HTTP/1.1
Cookie: refresh_token=<jwt>
X-Requested-With: XMLHttpRequest
```

Comportamento:

1. (Se Q4=sim) `_require_csrf_header(x_requested_with)` → `403` caso ausente.
2. Se `refresh_token` presente e decodificável: extrair `jti` e gravar
   `refresh:revoked:{jti}` com TTL = `REFRESH_TOKEN_TTL`. Erro de Redis é
   registrado e **não** falha o logout (best-effort; a limpeza do cookie é o
   controle primário).
3. Apagar o cookie `refresh_token` (`Path=/api/v1/auth`) — idêntico ao atual.
4. `204 No Content` sempre (idempotente, mesmo sem cookie ou com cookie
   inválido/expirado).

### `POST /api/v1/auth/refresh` (alterado)

Mesmo contrato atual, com um passo a mais após a validação do JWT:

- Após `decode_refresh_token` devolver `(sub, jti)`, verificar
  `refresh:revoked:{jti}`. Se presente → `401` (`Invalid refresh token`).
- Política de falha do Redis na leitura: ver Decisões pendentes Q5.

## Componentes e interfaces

### `identity_api/security.py`

- `decode_refresh_token(token: str) -> tuple[UUID, str]`: passa a devolver
  `(subject_uuid, jti)`. A validação existente (`alg=RS256`, `iss`, `aud`,
  `type=="refresh"`, `sub` UUID) é mantida; adiciona a exigência de `jti`
  string não vazia. (`create_refresh_token` já emite `jti`.)

### `identity_api/routes/auth.py`

- Constante `REFRESH_REVOKED_KEY_PREFIX = "refresh:revoked"`.
- `logout(response, x_requested_with, refresh_token: Cookie(), redis: Depends(get_redis))`:
  escreve a denylist (best-effort) e apaga o cookie.
- `refresh(...)`: checa a denylist entre o `decode_refresh_token` e a emissão.

### `client/frontend/src/services/authChannel.ts` (novo)

- `const AUTH_CHANNEL = "linx-auth"` e `type AuthChannelMessage = { type: "logout" }`.
- `subscribeAuthChannel(onLogout: () => void): () => void` — cria o canal
  (feature-detect `BroadcastChannel`), registra listener de `message` filtrado
  por `type === "logout"`, retorna cleanup que fecha o canal.
- `broadcastLogout(): void` — `postMessage({ type: "logout" })`, try/catch,
  no-op quando `BroadcastChannel` indisponível.

### `client/frontend/src/contexts/AuthContext.tsx`

- Em `logout()`: após limpar o estado local, chamar `broadcastLogout()`.
- Novo `useEffect` que assina `subscribeAuthChannel` e, ao receber `logout`,
  limpa o estado local (`clearAccessToken` + `invalidateRefresh` +
  `clearLoginRedirect`) e navega para `/login` — **sem** re-POST de logout e
  **sem** re-broadcast (evita loop).

## Observabilidade

- Backend: `auth.logout_revoked jti=<uuid>` (sucesso da revogação) e
  `auth.logout_revocation_failed` (Redis indisponível); `auth.refresh_revoked`
  (refresh rejeitado por denylist). Nunca logar token, cookie ou e-mail.

## Segurança e riscos

1. **Revogação é defesa-em-profundidade.** O controle primário continua sendo
   a remoção do cookie httpOnly. A denylist protege contra replay de token
   vazado entre o vazamento e a expiração.
2. **Logout CSRF.** Sem o header anti-CSRF, um `img`/form cross-site poderia
   forçar logout (incômodo, não vazamento). Ver Q4.
3. **Disponibilidade do Redis.** Falha na leitura da denylist pode derrubar o
   refresh (se fail-closed) ou permitir token revogado (se fail-open). Ver Q5.
4. **`jti` ausente.** Tokens emitidos antes desta mudança têm `jti` (já
   existia), mas o decode passa a exigir `jti`; tokens sem `jti` são rejeitados
   (comportamento mais estrito, aceitável).
5. **Browser antigo sem `BroadcastChannel`.** A sync vira no-op; o logout
   continua correto na aba atual. Aceitável.

## Critérios de aceite

- [ ] `POST /auth/logout` grava a denylist do `jti` e limpa o cookie (`204`).
- [ ] `POST /auth/refresh` com token revogado retorna `401`.
- [ ] `POST /auth/refresh` com token não revogado continua retornando `200`.
- [ ] Logout sem cookie / com cookie inválido continua `204` (idempotente).
- [ ] Logout em uma aba limpa o estado de auth nas demais abas.
- [ ] Testes backend cobrem revogação; testes frontend cobrem a sincronização.
- [ ] `pytest` (≥70%), black/isort/flake8/mypy e `npm run test`/`lint`/`tsc -b`.

## Decisões confirmadas pelo humano

1. **Q1 — Mecanismo de revogação:** A1 — denylist de `jti` no Redis (`refresh:revoked:{jti}`).
2. **Q2 — Sincronização:** BroadcastChannel (com feature-detect + no-op para browsers antigos).
3. **Q3 — Logout com refresh expirado/ausente:** sempre `204` idempotente + sempre broadcast.
4. **Q4 — Anti-CSRF no logout:** exigir `X-Requested-With: XMLHttpRequest` (paridade com `/refresh`/`/token`).
5. **Q5 — Falha do Redis na leitura da denylist:** fail-open (permite + loga).
