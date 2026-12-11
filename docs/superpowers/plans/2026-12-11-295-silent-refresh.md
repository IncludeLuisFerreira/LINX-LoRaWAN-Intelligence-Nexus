# Silent Refresh + Fila Single-Flight (#295) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restaurar sessão no reload via `POST /auth/refresh` e renovar token uma única vez para N `401` concorrentes.

**Architecture:** `services/api.ts` centraliza a Promise de refresh (single-flight), o matching exato de rotas públicas e a deduplicação de logout. `AuthContext` consome o refresh na montagem e expõe `isInitializing`; `AuthGuard` mostra loading até a tentativa terminar.

**Tech Stack:** React 19, TypeScript, Axios, Vitest + Testing Library (jsdom), oxlint.

**Spec:** `docs/superpowers/specs/2026-12-11-295-silent-refresh-design.md`

## Global Constraints

- Access token somente em memória; nunca `localStorage`/`sessionStorage`.
- `POST /auth/refresh` sempre com `withCredentials: true`.
- N `401` simultâneos = exatamente 1 refresh.
- Rotas públicas comparadas por `pathname` exato, sem substring.
- Sem mudanças no backend (`identity_api/routes/auth.py` já existe).
- Comandos em `client/frontend`: `npm run test`, `npm run lint`, `npx tsc -b`.

## Review Focus

- BaseURL absoluto (`https://api.../api/v1`): pathname ainda casa `/auth/login`.
- Query string e trailing slash não podem quebrar o match exato.
- `/users/auth/login-history` não pode ser tratado como rota pública.
- Refresh 401 sem token em memória não pode re-disparar logout/navegação.
- Retry que recebe 401 de novo encerra a sessão sem loop infinito.

---

### Task 1: Single-flight e matching de rotas em `api.ts`

**Files:**
- Modify: `client/frontend/src/services/api.ts:1-129`
- Test: `client/frontend/src/services/api.test.ts`

**Interfaces:**
- Produces: `PUBLIC_AUTH_PATHS: ReadonlySet<string>`;
  `isPublicAuthPath(url: string | undefined): boolean`;
  `refreshAccessToken(): Promise<string>` (single-flight, atualiza token em memória).
- Config interna: `_retry?: boolean` em `InternalAxiosRequestConfig`.

- [ ] **Step 1: Escrever testes que falham**

Em `api.test.ts`, adicionar `describe('isPublicAuthPath')` e
`describe('api 401 refresh')`. Salvar/restaurar `api.defaults.adapter` em
`beforeEach`/`afterEach`; usar `setAccessToken`/`clearAccessToken` e
`setUnauthorizedHandler`. Casos:

```ts
expect(isPublicAuthPath('/auth/login')).toBe(true);
expect(isPublicAuthPath('/auth/refresh?x=1')).toBe(true);
expect(isPublicAuthPath('/api/v1/auth/cognito/exchange')).toBe(true);
expect(isPublicAuthPath('/auth/login/')).toBe(true);
expect(isPublicAuthPath('/users/auth/login-history')).toBe(false);
expect(isPublicAuthPath('/tenants?next=/auth/login')).toBe(false);
```

```ts
it('renova uma única vez e reenvia as N requisições concorrentes', async () => {
  // adapter: '/auth/refresh' -> 200 { access_token: 'fresh' }; demais -> 401
  // sem 'Bearer fresh', 200 { ok: true } com ele. refreshCalls deve ser 1.
  // Promise.all de 5 GETs: todos resolvem { ok: true }; getAccessToken() === 'fresh'.
});

it('refresh 401 dispara logout uma vez e rejeita a fila', async () => {
  // setAccessToken('expired'); adapter: refresh e recursos sempre 401.
  // Promise.allSettled de 5 GETs: todas rejeitadas; refresh=1;
  // unauthorizedHandler chamado 1 vez; getAccessToken() null.
});

it('não tenta refresh sem token em memória nem Promise em andamento', async () => {
  // clearAccessToken(); adapter 401; espera rejeição sem chamada a /auth/refresh.
});
```

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd client/frontend && npx vitest run src/services/api.test.ts`

- [ ] **Step 3: Implementar em `api.ts`**

Adicionar `PUBLIC_AUTH_PATHS` e helpers puros `normalizePathname` e
`requestPathname` (strip de query/hash, combinação compatível com
`axios.combineURLs` usando `api.defaults.baseURL`, strip do prefixo base,
suporte a URL absoluta e path já prefixado). Exportar `isPublicAuthPath`.

Adicionar `refreshPromise` e `refreshAccessToken()`:
`api.post('/auth/refresh', undefined, { withCredentials: true })`, no `.then`
fazer `setAccessToken(data.access_token)` e retornar o token, no `.finally`
zerar `refreshPromise`. Nenhuma persistência em storage.

Adicionar `handleSessionExpired()`: early return quando `accessToken` já é
`null`; senão `clearAccessToken()`, chamar `unauthorizedHandler` ou fallback
`window.location.href = '/login'` quando pathname ≠ `/login`.

No interceptor de resposta 401, antes do retry de 5xx:
rota pública → `/auth/refresh` chama `handleSessionExpired()`, outras apenas
rejeitam; sem token e sem `refreshPromise` → rejeita; `_retry` já true →
`handleSessionExpired()` e rejeita; senão marca `_retry`, aguarda
`refreshAccessToken()`, define `config.headers.Authorization = 'Bearer <token>'`
e `api.request(config)`; erro do refresh rejeita a requisição original.

- [ ] **Step 4: Rodar e ver passar**

Run: `cd client/frontend && npx vitest run src/services/api.test.ts`

- [ ] **Step 5: Commit**

```bash
git add client/frontend/src/services/api.ts client/frontend/src/services/api.test.ts
git commit -m "feat(frontend): single-flight de refresh e rotas públicas exatas (#295)"
```

### Task 2: Refresh na inicialização e loading no `AuthGuard`

**Files:**
- Modify: `client/frontend/src/contexts/AuthContext.tsx:19-96`
- Modify: `client/frontend/src/components/AuthGuard.tsx:14-28`
- Test: `client/frontend/src/contexts/AuthContext.test.tsx`
- Test: `client/frontend/src/components/AuthGuard.test.tsx`

**Interfaces:**
- Consumes: `refreshAccessToken(): Promise<string>` de `services/api`.
- Produces: `isInitializing: boolean` em `AuthContextValue`.

- [ ] **Step 1: Escrever testes que falham**

`AuthContext.test.tsx`: mock parcial de `../services/api` preservando o módulo
real (`importOriginal`) e substituindo só `refreshAccessToken` (hoisted `vi.fn`).
Casos:
- refresh resolve token válido → `isInitializing` true durante, false depois;
  `accessToken`/`isAuthenticated`/`userId`/`email` preenchidos; chamado 1 vez.
- refresh rejeita → `isInitializing` false; token/identidade nulos.
- StrictMode: provider montado em `<StrictMode>` chama `refreshAccessToken`
  (a Promise compartilhada garante 1 POST; coberto no Task 1).

`AuthGuard.test.tsx`: mock de `useAuth` ganha `isInitializing` (default false).
Novo caso: `isInitializing: true`, token nulo → renderiza `role="status"`,
não mostra login nem conteúdo protegido, `logout` não é chamado.

- [ ] **Step 2: Rodar e ver falhar**

Run: `cd client/frontend && npx vitest run src/contexts/AuthContext.test.tsx src/components/AuthGuard.test.tsx`

- [ ] **Step 3: Implementar**

`AuthContext.tsx`: adicionar `isInitializing` à interface/contexto, estado
inicial `true`, effect de montagem com flag `cancelled` chamando
`refreshAccessToken().then(setToken).catch(noop).finally(setIsInitializing(false))`;
cleanup marca `cancelled`. Manter effect do `unauthorizedHandler` antes do
refresh. Atualizar comentário obsoleto sobre reload.

`AuthGuard.tsx`: consumir `isInitializing`; quando true retornar
`<div className="flex h-screen items-center justify-center"><Spinner size="lg" /></div>`
antes do cálculo de redirect.

- [ ] **Step 4: Rodar e ver passar**

Run: `cd client/frontend && npx vitest run src/contexts/AuthContext.test.tsx src/components/AuthGuard.test.tsx`

- [ ] **Step 5: Commit**

```bash
git add client/frontend/src/contexts/AuthContext.tsx client/frontend/src/contexts/AuthContext.test.tsx client/frontend/src/components/AuthGuard.tsx client/frontend/src/components/AuthGuard.test.tsx
git commit -m "feat(frontend): restaura sessão no reload sem flicker de login (#295)"
```

### Task 3: Validação final

- [ ] **Step 1: Rodar suíte completa**

Run: `cd client/frontend && npm run test`

- [ ] **Step 2: Typecheck e lint**

Run: `cd client/frontend && npx tsc -b && npm run lint`

- [ ] **Step 3: Verificar ausência de storage**

Run: `cd client/frontend && grep -rn "localStorage\|sessionStorage" src/contexts src/services/api.ts src/services/auth.ts`

Esperado: nenhuma ocorrência de token persistido.
