# Runbook de failover — RDS Multi-AZ, RabbitMQ quorum e Redis Sentinel

Complementa `docs/devops/ha-dr-runbook.md`. Todos os comandos destrutivos têm
dry-run por omissão; executar apenas em dev/janela aprovada e anexar evidência
redigida à issue #454.

## 1. PostgreSQL RDS Multi-AZ (HA: RTO <= 5 min, RPO 0)

Sintomas: erros de ligação/timeout no endpoint RDS; alarmes/eventos RDS;
aplicação `health`/readiness em 503.

1. Confirmar evento e estado (read-only):
   ```bash
   AWS_REGION=us-east-2 DB_ID=linx-dev-postgres scripts/ha-rds-evidence.sh
   aws rds describe-events --source-identifier "$DB_ID" --source-type db-instance \
     --duration 60 --region us-east-2
   ```
2. Failover automático: o RDS promove o standby; **não** reiniciar pods em
   cascata. Confirmar reconexão da aplicação (`pool_pre_ping`/retry) e que o
   endpoint voltou a aceitar leitura/escrita.
3. Failover manual/teste controlado:
   ```bash
   CONFIRM_FAILOVER=yes DATABASE_URL='postgresql://user:pass@<endpoint>:5432/postgres' \
     DB_ID=linx-dev-postgres scripts/ha-rds-failover-test.sh
   ```
   Critério: marcador commitado antes do failover persiste (RPO=0) e
   leitura/escrita volta em <= 300 s.
4. Se o failover não recuperar em 5 min: escalar; validar SG `linx-rds` e
   estado da instância; considerar restore PITR se houver corrupção (secção 2).
5. Rollback: não aplicável a failover gerido; se um incidente de configuração,
   corrigir via Terraform plan revisto.

## 2. PostgreSQL PITR (DR: RTO <= 4 h, RPO <= 5 min)

Quando usar: corrupção/erro lógico, drop acidental, falha multi-AZ.

1. Identificar timestamp seguro (`LatestRestorableTime` menos margem).
2. Teste/restore:
   ```bash
   CONFIRM_PITR_RESTORE=yes DB_ID=linx-dev-postgres \
     PITR_SOURCE_URL='postgresql://user:pass@<source-endpoint>:5432/linx' \
     PITR_VALIDATE_URL='postgresql://user:pass@<restored-endpoint>:5432/linx' \
     scripts/ha-rds-pitr-test.sh
   ```
   O script preserva classe/subnet group/Security Groups/Multi-AZ da origem e
   valida marcador/commit timestamp (RPO <= 5 min), marcador posterior ao
   restore-time ausente, `alembic_version` e tabelas.
3. Validar `alembic_version`, contagem de tabelas e smoke tests; só então
   apontar `DATABASE_URL`/`CHIRPSTACK_POSTGRES_DSN` para o novo endpoint e
   reiniciar workloads de forma controlada.
4. Manter o dump S3 diário (`postgres-backup`) como camada secundária:
   `scripts/restore-test.sh s3://<bucket>/postgres/<dump>`.

## 3. RabbitMQ quorum (HA: RTO <= 15 min com quórum 2/3)

Sintomas: filas indisponíveis, publishers/consumers com erro, pods
`Ready=false`.

1. Confirmar quórum e filas:
   ```bash
   scripts/ha-rabbitmq-quorum-test.sh
   kubectl -n linx get pdb rabbitmq
   ```
   Verificar 2/3 réplicas saudáveis; quorum 2 mantém filas quorum disponíveis.
   Evitar drains voluntários que derrubem 2 réplicas.
2. Se uma réplica ficou presa em PVC da AZ falhada: seguir
   `az-bound-storage-runbook.md` (apagar PVC da ordem afectada para provisionar
   noutra AZ e ressincronizar do quórum) — até lá apenas 2/3, sem tolerância a
   segunda falha.
3. Teste controlado de perda de 1 pod/AZ:
   ```bash
   CONFIRM_RABBITMQ_FAILOVER=yes RABBITMQ_TEST_QUEUE=linx.telemetry.audit \
     scripts/ha-rabbitmq-quorum-test.sh
   ```
   Validar publishers/consumers com confirms/reconnect e RTO <= 15 min.
4. Após recuperação, reexecutar/recriar o Job `rabbitmq-routing-bootstrap`
   (idempotente) se usuários/permissões se perderem e confirmar que consumers
   retomaram.
5. Rollback de migração clássica->quorum: restaurar definitions clássicas
   exportadas e voltar ao broker anterior se a validação falhar; aceitar perda
   apenas de mensagens em voo no período de teste.

## 4. Redis Sentinel (HA: RTO <= 5 min, RPO <= 1 s)

Sintomas: falhas auth/rate-limit fail-closed (503), master inacessível.

1. Confirmar topologia e config:
   ```bash
   scripts/ha-redis-sentinel-test.sh
   kubectl -n linx exec redis-sentinel-0 -- sh -c \
     'REDISCLI_AUTH="$REDIS_SENTINEL_PASSWORD" redis-cli --tls --cacert /etc/redis/tls/ca.crt -h 127.0.0.1 -p 26379 SENTINEL get-master-addr-by-name mymaster'
   ```
2. Failover automático: Sentinel promove réplica; confirmar `CONFIG GET
   maxmemory-policy` = `noeviction`, `appendonly yes` e que clientes
   Sentinel/TLS reconectam. Teste controlado:
   ```bash
   CONFIRM_SENTINEL_FAILOVER=yes scripts/ha-redis-sentinel-test.sh
   ```
   Critério: novo master em <= 300 s e escrita confirmada.
3. Falha de volume/AZ de uma réplica: tratar como perda dessa réplica (não
   migrar volume); Sentinel continua com 1 master + 1 réplica sobrevivente.
   Recriar PVC na AZ disponível conforme runbook AZ-bound e ressincronizar.
4. **Perda total do DB1:** não aceitar tráfego; rotacionar segredo JWT/forçar
   novo login e invalidar sessões antes de reabrir (miss=versão 0 poderia
   reabrir tokens antigos). Perda DB2: cache/rate-limit reconstruíveis;
   webhooks/SSE em voo podem perder-se (RPO aceite documentado no ADR 0006).
5. Rollback: manter URLs/secret antigos documentados apenas para dev; em prod
   só avançar com Sentinel/TLS validados.

## 5. Failover de workloads críticos

- `control-api`, `api-gateway`, `routing`, `identity-api`, `frontend`,
  `integration-edge`, `jobs-*`: >=2 réplicas, PDB e topology spread por zona.
  Validar com `kubectl -n linx get pdb` e `kubectl drain` controlado.
- Rollback de Deployment: `kubectl -n linx rollout undo deployment/<nome>` ou
  aplicar overlay/ReplicaSet anterior; registar erros e resultado na #454.
