# Design — #446: revogação de tokens e comportamento fail-closed

## Política e TTL/versionamento

- Access JWT: TTL 15 min; claims `ver` (global, legado=0), `tenant_ver`
  (mapa `tenant_id -> versão`, ausente=0) e `sid` (sessão).
- Refresh JWT: TTL 7 dias; claims `ver`, `jti`, `sid` (mesmo `sid` do access;
  refresh preserva, não rotaciona). Refresh compara `ver` com
  `User.token_version` no DB e rejeita `jti`/`sid` denylisted.
- `User.token_version` NOT NULL default 0 (migration). Bump global em
  desativar/deletar usuário e mudança de `is_admin` global.
- `auth:tenant_ver:{sub}:{tenant_id}` sobe ao remover/rebaixar membership e
  ao remover tenant; invalida somente aquele vínculo.
- Redis único de auth: `AUTH_REDIS_URL` do control = `REDIS_URL` DB 1 do
  identity; `EXT_REDIS_URL` DB 2 fica só cache/rate-limit externo.
- Redis `noeviction` obrigatório; TTL da versão = 8 dias (>7d refresh +15m).
- Logout: sem bump global; denylist `refresh:revoked:{jti}` (7d) e
  `auth:sid:revoked:{sid}` (15m). Redis off → 503 sem apagar cookie.
- Fail-closed: rate-limit identity/refresh/logout/checagens control_api → 503.
  Refresh off usa código estável `auth.refresh_revocation_unavailable`.
  Flags fail-open default false; quando ligadas logam métrica dedicada.
- Janela de deploy: tokens legados sem `ver`/`sid` valem como 0 e só são
  invalidados no primeiro bump/expiração.
