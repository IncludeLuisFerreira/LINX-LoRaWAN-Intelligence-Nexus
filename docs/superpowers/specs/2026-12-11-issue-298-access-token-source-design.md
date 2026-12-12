# Issue #298 — Fonte única de verdade do access token

## Intenção

Eliminar o estado duplicado do `access_token` (módulo `services/api.ts` vs.
`useState` no `AuthContext`) que permitia drift em respostas 401 quando o
`unauthorizedHandler` era `null` (janela antes do `useEffect` ou provider
desmontado): o interceptor zerava o módulo, mas o estado React continuava
autenticado.

## Decisão

- `client/frontend/src/services/api.ts` é a dona única do token em memória.
- `setAccessToken` e `clearAccessToken` são as únicas mutações **públicas** e
  notificam os assinantes. A mutação do refresh é feita por
  `applyRefreshedToken`, interno ao fluxo de renovação (descrito abaixo).
- `setAccessToken` incrementa a geração da sessão, invalida qualquer refresh em
  voo e zera o cooldown anti-storm (`refreshCooldownUntil`).
- `clearAccessToken` tem corpo próprio (não delega para
  `setAccessToken(null)`): incrementa a geração, invalida o refresh em voo e
  notifica os assinantes, mas **não** zera `refreshCooldownUntil`. Um logout ou
  expiração não deve reabrir a janela de storm de refresh contra um backend
  degradado.
- `applyRefreshedToken` é interno ao refresh: aplica o token renovado da mesma
  sessão sem incrementar a geração nem invalidar o refresh em voo (é ele
  próprio).
- A assinatura externa é exposta por `subscribeAccessToken(listener)` e
  `getAccessTokenSnapshot()`.
- `AuthContext` remove o `useState` duplicado e lê o token via
  `useSyncExternalStore(subscribeAccessToken, getAccessTokenSnapshot)`.
  Login, loginWithToken e logout apenas chamam set/clear.
- Com isso, qualquer 401 que zere o módulo atualiza o contexto mesmo sem
  `unauthorizedHandler`, remove o drift e mantém `isAuthenticated` coerente.

## Alternativas descartadas

- Manter `useState` e sincronizar via callback do handler: continua frágil
  quando o handler é `null` (o cenário do bug).
- Criar um store/abstração separada: escopo desnecessário; o módulo `api.ts`
  já é o ponto de mutação.
- Persistir o token em `localStorage`/`sessionStorage`: aumenta a superfície
  de XSS; o token continua apenas em memória.

## Arquivos

- `client/frontend/src/services/api.ts`
- `client/frontend/src/contexts/AuthContext.tsx`
- `client/frontend/src/services/api.test.ts`
- `client/frontend/src/contexts/AuthContext.test.tsx`
