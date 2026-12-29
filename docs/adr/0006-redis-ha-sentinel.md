# ADR 0006 — Redis HA com Sentinel, auth/TLS e impacto de perda

- **Status:** Aceito para implementação local — evidência de failover/TLS em ambiente dev pendente (sem apply nesta issue)
- **Data:** 2026-12-28
- **Issue:** #454
- **Relacionado:** ADR 0004 (revogação/versionamento de tokens)

## Contexto

O Redis actual é um único Deployment sem persistência
(`--save "" --appendonly no`, `maxmemory-policy noeviction`), sem auth/TLS.
O seu uso real não é apenas cache/rate-limit:

- **DB 1 (`REDIS_URL`/`AUTH_REDIS_URL`, partilhado por `identity_api` e
  `control_api`):** versões de token `auth:ver:{sub}`,
  `auth:tenant_ver:{sub}:{tenant_id}`, denylist de `sid`/refresh `jti`
  (ADR 0004), refresh/logout e sessões; falha é **fail-closed (503)** quando
  `AUTH_*_FAIL_OPEN`/`*_RATE_LIMIT*` não estão explicitamente ligados.
- **DB 2 (`EXT_REDIS_URL`):** rate-limit e cache de credenciais da API
  externa (`control_api`/`integration_edge`), além de chaves de fan-out SSE
  e filas duráveis de webhooks do `telemetry_edge` (leases, retries, DLQ).
- `maxmemory-policy noeviction` é requisito do ADR 0004 para não haver miss
  fail-open em chaves de auth; verificação no startup deve manter-se.

## Decisão

1. **Topologia:** 3 pods Redis (1 master + 2 réplicas) + 3 Sentinel, com
   `topologySpreadConstraints`/anti-afinidade por AZ em 3 AZs
   (`us-east-2a/b/c`). Cada Redis tem PVC `ebs-gp3` na sua AZ (via EBS CSI);
   Sentinel pode ser sidecar/StatefulSet sem volume persistente, com quorum 2.
2. **Persistência e replicação:** `appendonly yes`, `appendfsync everysec`
   e `repl-diskless-sync`/réplica assíncrona; `noeviction` obrigatório.
   Sentinel com `quorum=2`, `down-after-milliseconds` e `failover-timeout`
   documentados. Failover automático promove réplica; RTO alvo **<= 5 min**,
   RPO alvo **<= 1 s** (perda máxima de escritas async/AOF everysec).
3. **Auth/TLS:** `requirepass`/ACL users diferentes para DB1 auth e DB2 ext
   (mínimo de privilégios por prefixo), `masteruser`/`masterauth` para
   replicação, Sentinel com `requirepass` e `sentinel auth-pass` (TLS se
   suportado pela versão); certificados em Secret, `rediss://`/TLS
   obrigatório nos clients. `noeviction` e auth são verificados no startup;
   falha de auth/TLS é fail-closed.
4. **Impacto de perda de dados:**
   - Perda de até ~1 s (failover normal): pode perder bumps/denylist/rate
     counters recentes; janela documentada e alertada; rate-limit reset é
     aceitável, revogação recente deve ser reconciliada/retestada.
   - Perda total do DB 1 (todos os volumes/3 AZs): chaves de versão e
     denylist ausentes podem fazer tokens antigos voltarem a parecer válidos
     (miss = versão 0 no ADR 0004). Procedimento de emergência: rotacionar o
     segredo de assinatura JWT/forçar novo login e invalidar sessões antes
     de reabrir tráfego; não tratar Redis vazio como estado válido.
   - Perda do DB 2: cache/rate-limit reconstruíveis; webhooks/SSE em voo
     podem perder entregas não confirmadas (at-least-once deixa de cobrir o
     que estava apenas em memória/Redis) — documentar como RPO aceite para
     estas filas ou migrar estado crítico para store durável se o negócio
     exigir.
5. **Mudança de clientes/URLs:** substituir `Redis.from_url(...)` por uma
   factory comum que use `Sentinel` (lista de hosts Sentinel, master name,
   `db=1` ou `db=2`, password/ACL, TLS CA). Novas variáveis de ambiente
   (`REDIS_SENTINEL_HOSTS`, `REDIS_SENTINEL_MASTER`, `REDIS_SENTINEL_PASSWORD`,
   `REDIS_TLS_CA`), mantendo `AUTH_REDIS_URL`/`REDIS_URL`/`EXT_REDIS_URL`
   como compatibilidade durante a migração ou derivando configuração de
   Sentinel. Afecta `identity_api`, `control_api`, `integration_edge` e
   `telemetry_edge`; actualizar testes de startup/DB 1/DB 2, compose e
   kustomize/helm. Reconnect/retry com backoff e timeout curto; sem cache de
   cliente partilhado que ignore troca de master.

## Consequências

- Redis passa a ter 3x pods/volumes e complexidade de Sentinel; custo e
  operação aumentam, mas a autenticação deixa de ter SPOF de processo.
- Clientes precisam de suporte Sentinel/TLS; durante rollout, Feature flag/
  env permite fallback para `redis://` single em dev, nunca em prod.
- Testes obrigatórios: matar master e medir failover/escrita; restart com
  AOF; auth/TLS negado sem certificado; `noeviction` verificado.


## Estado de implementação local (ciclo 3 — sem apply)

- `infra/kubernetes/overlays/ha-redis/redis.yaml` (symlink em
  `base/redis.yaml`): StatefulSet Redis 3 réplicas (PVC `ebs-gp3` por réplica,
  AOF `everysec`, `noeviction`, auth+TLS, `tls-replication yes`, script de
  descoberta de master) + StatefulSet Sentinel 3 réplicas (quorum 2, TLS/auth,
  `tls-replication yes`, PDBs `minAvailable=2`, topology spread 3 AZs).
  Cutover isolado no overlay opt-in `overlays/ha-redis`; o base mantém
  `redis-legacy.yaml` (Service `redis`) para os clientes atuais até à migração
  para Sentinel/TLS.
- `infra/kubernetes/base/storageclass-ebs-gp3.yaml` e IAM `linx-ebs-csi`.
- `scripts/ha-redis-sentinel-test.sh` (evidência/failover); certificados via
  `infra/scripts/gen-redis-certs.sh` (Secret `redis-tls`).
- Segredos esperados em `linx-secrets`: `REDIS_PASSWORD`,
  `REDIS_SENTINEL_PASSWORD`; `linx-config` publica `REDIS_SENTINEL_HOSTS`/
  `REDIS_SENTINEL_MASTER`.
- **Pendente:** refatorar clientes Python para factory Sentinel/TLS
  (`identity_api`, `control_api`, `integration_edge`, `telemetry_edge`) e
  executar testes de failover/auth/TLS/fail-closed em dev; até lá o cutover
  não deve ser aplicado em prod. `redis` Service mantém-se apenas legado.
