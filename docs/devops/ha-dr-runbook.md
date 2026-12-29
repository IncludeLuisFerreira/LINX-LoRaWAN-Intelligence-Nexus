# Runbook HA/DR — Postgres RDS, RabbitMQ quorum, Redis Sentinel e K3s

Âmbito: issue #454 (épico #436), ADRs 0005–0008. Este runbook cobre operação,
failover e DR. **Estado:** preparação local validada; `terraform apply`/
`kubectl apply` e evidências AWS/cluster estão **pendentes** (`ADR 0005`
Proposto/BLOQUEADO até ao gate de orçamento/SCP/RCP/disponibilidade RDS).

## 1. SLOs

| Componente | HA/failover | DR/restore |
| --- | --- | --- |
| PostgreSQL RDS Multi-AZ | RTO <= 5 min, RPO 0 (standby síncrono) | PITR RTO <= 4 h, RPO <= 5 min; dump S3 diário RPO <= 24 h, RTO <= 4 h |
| RabbitMQ quorum 3 AZs | RTO <= 15 min, RPO 0 **condicionado** a quórum 2/3, publisher confirms e reconnect; 1 AZ perdida = 2/3 sem margem extra | Perda total: definitions diárias; mensagens não confirmadas podem perder-se (RPO não garantido) |
| Redis Sentinel 3 AZs | RTO <= 5 min, RPO <= 1 s (AOF everysec); auth/TLS fail-closed | Perda total DB1: rotacionar JWT/invalidar sessões antes de reabrir; DB2 reconstruível |
| K3s control plane | Sem HA; SPOF declarado (ADR 0008) | Reconstrução Terraform + backup de estado k3s |
| Apps críticas (control-api, api-gateway, routing, etc.) | >=2 réplicas, PDB minAvailable>=1, spread por zona | Rollback Deployment/ReplicaSet |

## 2. Gate ADR 0005 (bloqueante de apply)

Antes de qualquer apply de Terraform/K8s com RDS/NAT:

```bash
aws login --region us-east-2 --profile linx-dev
export AWS_PROFILE=linx-dev AWS_REGION=us-east-2

# 1) Orçamento/spend limit: confirmar em AWS Settings > Billing e anexar estimativa.
# 2) SCP/RCP: validar que não bloqueiam rds:*, ec2:CreateNatGateway/AllocateAddress, kms:*.
aws organizations list-policies --filter SERVICE_CONTROL_POLICY 2>/dev/null || true

# 3) Disponibilidade da classe/engine e quotas RDS em us-east-2.
aws rds describe-orderable-db-instance-options --region us-east-2 \
  --engine postgres --db-instance-class db.t4g.micro \
  --query 'OrderableDBInstanceOptions[].{EngineVersion:EngineVersion,MultiAZCapable:MultiAZCapable,AvailabilityZones:AvailabilityZones}' \
  --output json
aws rds describe-orderable-db-instance-options --region us-east-2 \
  --engine postgres --db-instance-class db.t3.micro \
  --query 'OrderableDBInstanceOptions[].EngineVersion' --output json
aws service-quotas get-service-quota --service-code rds --quota-code L-7B6409FD --region us-east-2

# 4) AZs disponíveis.
aws ec2 describe-availability-zones --region us-east-2 \
  --query 'AvailabilityZones[?State==`available`].ZoneName' --output json

# 5) Evidência read-only do RDS (após eventual apply) e redação.
scripts/ha-rds-evidence.sh
```

Anexar à issue #454 a saída **redigida** (sem account IDs/segredos). Sem esta
evidência o ADR 0005 permanece Proposto/BLOQUEADO e o fallback é CNPG/Patroni
em 3 AZs com EBS CSI (ADR 0005, secção 6).

## 3. Ordem de rollout (após gate aprovado)

1. **Terraform** (janela acordada; guardar plano e backup de state):
   `terraform init -backend-config=environments/dev.backend.hcl`;
   `terraform plan -out=tfplan`; rever substituições (Async de subnets,
   master/workers, ASG); aplicar em fases se necessário.
2. **EBS CSI driver** no cluster (uma vez): instalar `aws-ebs-csi-driver`
   (chart oficial) com ServiceAccount/role baseado no instance profile dos nós
   (fase inicial; IRSA fica para evolução). A policy `linx-ebs-csi` já é
   associada ao role `linx-k3s-node` pelo Terraform. Aplicar
   `infra/kubernetes/base/storageclass-ebs-gp3.yaml` e validar:
   `kubectl get csidriver ebs.csi.aws.com && kubectl get storageclass ebs-gp3`.
3. **Certificados/segredos**:
   - `bash infra/scripts/gen-redis-certs.sh` + criar Secret `redis-tls`;
   - adicionar `REDIS_PASSWORD`, `REDIS_SENTINEL_PASSWORD`,
     `RABBITMQ_ERLANG_COOKIE` ao `linx-secrets` (SSM ou arquivo local);
   - `DATABASE_URL`/`CHIRPSTACK_POSTGRES_DSN` para o endpoint RDS.
4. **StorageClass -> Redis/RabbitMQ -> workloads**:
   `kubectl apply -k infra/kubernetes/overlays/<ambiente>` em janela; validar
   PDBs, PVCs `ebs-gp3`, spread por zona e quórum/Sentinel antes de tráfego.
   O Redis HA/TLS/Sentinel 3+3 fica isolado no overlay opt-in
   `infra/kubernetes/overlays/ha-redis`; o base mantém o Redis legado de
   compatibilidade até os clientes (identity-api, control-api,
   integration-edge, ChirpStack) serem migrados para Sentinel/TLS.
5. **Migração de filas clássicas -> quorum**: exportar definitions, drenar
   produtores, apagar/redeclarar com `x-queue-type=quorum`, validar
   `type=quorum`/`replica_count=3`; manter definitions clássicas para rollback.

> Não apagar dados/StatefulSets antigos antes de validar RDS, backup/restore,
> Sentinel e quórum. `postgres.yaml` foi removido dos manifests; o dump S3
> diário mantém-se (`postgres-backup`) como camada secundária.

## 4. Evidências/testes de failover e DR

Executar em ambiente dev descartável, registando timestamp início/fim, tempo
medido e saída redigida na issue #454:

| Teste | Comando | Alvo |
| --- | --- | --- |
| RDS config (read-only) | `scripts/ha-rds-evidence.sh` | Multi-AZ, público=false, backup>=7, encrypted, 3 subnets |
| RDS failover | `CONFIRM_FAILOVER=yes DATABASE_URL=... scripts/ha-rds-failover-test.sh` | RTO<=300 s, RPO=0 (marcador persiste) |
| RDS PITR | `CONFIRM_PITR_RESTORE=yes PITR_SOURCE_URL=... PITR_VALIDATE_URL=... scripts/ha-rds-pitr-test.sh` | RTO<=4 h, RPO<=5 min (marcador/commit timestamp), rede/Multi-AZ preservados, Alembic/tabelas válidos |
| Dump S3 restore | `scripts/restore-test.sh s3://<bucket>/postgres/<dump>` | RTO<=4 h, dump válido |
| RabbitMQ quórum | `scripts/ha-rabbitmq-quorum-test.sh`; `CONFIRM_RABBITMQ_FAILOVER=yes ...` | 3 réplicas, quorum, RTO<=15 min |
| Redis Sentinel | `scripts/ha-redis-sentinel-test.sh`; `CONFIRM_SENTINEL_FAILOVER=yes ...` | master no Sentinel, AOF, noeviction, auth/TLS, RTO<=5 min |
| Falha worker/AZ | `scripts/ha-az-failure-test.sh`; `CONFIRM_AZ_FAILURE=yes WORKER_INSTANCE_ID=... ...` | pods sobrevivem; PVC EBS da AZ falhada fica Pending (ver runbook AZ-bound) |

Resultados/limitações esperadas:
- RDS Multi-AZ não protege contra erro lógico/corrupção: usar PITR; RPO=5 min
  do PITR é distinto do RPO=0 do failover síncrono.
- RabbitMQ sem publisher confirms não garante RPO=0; mensagens não confirmadas
  podem perder-se em DR total.
- Redis DB1 vazio após perda total pode reabrir tokens antigos (miss=versão 0):
  executar procedimento de emergência (rotacionar JWT/invalidar sessões) antes
  de reabrir tráfego.
- EBS é AZ-bound: PVC de AZ falhada não migra; recuperação exige recriar PVC e
  ressincronizar (ver `az-bound-storage-runbook.md`).
- Master K3s único: queda do control plane bloqueia agendamento/recuperação de
  pods mesmo com dados disponíveis; reconstruir via Terraform/backup de estado.

## 5. DR total e K3s master

1. Confirmar âmbito (1 AZ vs região/conta; ADR 0008 assume sem multi-região).
2. Postgres: restaurar RDS via PITR (`scripts/ha-rds-pitr-test.sh` adaptado ou
   console/CLI `restore-db-instance-to-point-in-time`), apontar
   `DATABASE_URL`/`CHIRPSTACK_POSTGRES_DSN` para o novo endpoint, validar
   Alembic e smoke tests; alternativamente restaurar dump S3 num RDS novo com
   `scripts/restore-test.sh`.
3. RabbitMQ: recriar cluster 3 réplicas com `ebs-gp3`, reaplicar Job
   `rabbitmq-routing-bootstrap` (idempotente; apagar/recriar Job se já existir)
   e restaurar definitions/usuários/vhosts a partir do backup diário. Validar
   quorum e publishers/consumers.
4. Redis: subir 3+3 com `redis-tls` e secrets; confirmar `noeviction`, AOF e
   `SENTINEL get-master-addr-by-name mymaster`; se DB1 foi perdido, executar
   rotação de JWT/invalidação de sessões antes de aceitar tráfego.
5. K3s master: provisionar master via Terraform, restaurar backup de estado
   k3s/SQLite (se existir) ou re-registar workers/manifests; validar nós,
   StorageClass e workloads.
6. Registar RTO/RPO reais e desvios na issue #454; não fechar a issue sem
   evidências dos testes de failover.
