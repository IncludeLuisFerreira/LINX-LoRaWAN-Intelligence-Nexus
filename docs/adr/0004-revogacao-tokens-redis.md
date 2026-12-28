# ADR 0004 — Revogação/versionamento de tokens via Redis compartilhado

- **Status:** Aceito
- **Data:** 2026-12-27
- **Contexto da issue:** #446
- **Relacionado:** emenda ao ADR 0002

## Decisão

- `control_api` consulta no Redis de auth compartilhado (`AUTH_REDIS_URL`,
  **DB 1**, exatamente o mesmo `REDIS_URL`/DB 1 do `identity_api`) a denylist
  `auth:sid:revoked:{sid}` e as versões `auth:ver:{sub}` (global) e
  `auth:tenant_ver:{sub}:{tenant_id}`. O `EXT_REDIS_URL` (DB 2) permanece
  exclusivo de cache/rate-limit da API externa — nunca estado de auth.
  Isso é uma exceção explícita ao "stateless sem acoplamento" do ADR 0002,
  registrada na emenda daquele ADR.
- Chave de versão ausente = versão 0 (compatível com tokens legados sem
  claim `ver`/`tenant_ver`). Para que miss não seja fail-open por evicção, o
  Redis DEVE operar com `maxmemory-policy noeviction` (verificado no startup
  em produção; configurado em compose/helm/env).
- TTLs: acesso 15 min; refresh 7 dias; chave de versão 8 dias (maior que
  access + refresh, renovada a cada bump); denylist de `sid` 15 min;
  denylist de refresh `jti` 7 dias.
- Sem drift de versão: `User.token_version` é verdade no DB e o Redis recebe
  `SET auth:ver:{sub} <valor exato> EX ttl` após o commit; bumps de
  `tenant_ver` (Redis é verdade) são compensados no rollback do DB; falha de
  commit não deixa bump órfão.
- Falha do Redis em checagem/bump/refresh/logout/rate-limit é fail-closed
  (503). Flags `AUTH_*_FAIL_OPEN`/`EXT_AUTH_REVOCATION_FAIL_OPEN`/`*_RATE_LIMIT*`
  default `false`; quando explicitamente ligadas, registram log e métrica
  dedicados de degradação.
- Janela de deploy: tokens emitidos antes da migration não têm `ver` (e
  refresh/access antigos não têm `sid`); são tratados como versão 0 e
  sobrevivem até o primeiro bump/expiração natural.

## Consequências

- Redis passa a ser dependência de disponibilidade para autenticação do
  `control_api` e `identity_api`; monitorar com alerta de indisponibilidade e
  de erro de policy.
- Remoção/rebaixamento de membership invalida apenas o vínculo
  `(sub, tenant_id)` (sem over-revocation global); logout revoga apenas a
  sessão corrente (`sid` + `jti`), sem bump de `token_version`.
