# Backup e restore do PostgreSQL

Runbook do backup lógico diário e restore do PostgreSQL do plano de controle
(issue #107, atualizado em #454). **Com o RDS Multi-AZ/PITR (ADR 0005)** a via
primária de DR é PITR (RTO <= 4 h, RPO <= 5 min); este dump S3 (`pg_dump -Fc`,
RPO até 24 h, RTO <= 4 h) mantém-se como camada secundária. O CronJob
`postgres-backup` (`infra/kubernetes/base/postgres-backup.yaml`) corre todos os
dias às 03:00 UTC e envia ao bucket S3 do Terraform (`backup_bucket_name`).
O StatefulSet Postgres in-cluster foi removido (#454); `DATABASE_URL` aponta
para o endpoint RDS.

## Componentes

| Peça | Onde |
| --- | --- |
| Script de dump | `scripts/backup.sh` (embutido na imagem) |
| Imagem | `includeluisferreira/linx-postgres-backup` (`infra/backup/Dockerfile`) |
| Agendamento | CronJob `postgres-backup`, namespace `linx` |
| Bucket | `linx-backups-<hex>` (`infra/terraform/backup.tf`), lifecycle 7 dias |
| Permissão | Policies `PostgresBackupS3` (PutObject/AbortMultipartUpload) e `PostgresRestoreS3`/`PostgresRestoreListS3` (GetObject/ListBucket) no role `linx-k3s-node` (IMDSv2) |
| Teste de restore | `scripts/restore-test.sh` |

O objeto fica em `s3://<bucket>/postgres/linx-<UTC>.dump`, em formato custom
(`pg_dump -Fc`), restaurável com `pg_restore`.

## Habilitar (primeira vez)

1. Após o apply do Terraform (bloqueado até ao gate do ADR 0005), capture o
   bucket e o endpoint RDS:

   ```bash
   terraform -chdir=infra/terraform output -raw backup_bucket_name
   terraform -chdir=infra/terraform output -raw rds_endpoint
   ```

2. Preencha `BACKUP_S3_BUCKET` em `infra/kubernetes/base/linx-config.yaml` com
   o valor acima (vazio faz o pod falhar no start, por design).
3. O Secret `linx-secrets` precisa de `DATABASE_URL` válido apontando para o
   endpoint RDS (não `postgres-0`/Service headless).
4. Aplique os manifests no master (ver `infra/terraform/README.md`):

   ```bash
   kubectl apply -k infra/kubernetes
   kubectl -n linx get cronjob postgres-backup
   ```

## Verificar o agendamento

```bash
kubectl -n linx get cronjob postgres-backup
# NAME              SCHEDULE    SUSPEND   ACTIVE   LAST SCHEDULE   AGE
# postgres-backup   0 3 * * *   False     0        <timestamp>     1d
```

## Disparar um backup manual

```bash
kubectl -n linx create job --from=cronjob/postgres-backup \
  "backup-manual-$(date +%s)"
kubectl -n linx logs -f "job/backup-manual-<epoch>"
```

Logs de sucesso terminam com `[backup] backup complete: s3://...`.

## Confirmar o objeto no S3

```bash
BUCKET="$(terraform -chdir=infra/terraform output -raw backup_bucket_name)"
aws s3 ls "s3://${BUCKET}/postgres/" --region us-east-2
```

> O role do nó tem escrita (`PutObject`/`AbortMultipartUpload`) e também
> leitura/listagem (`GetObject`/`ListBucket`) em `postgres/*` para validação de
> restore dentro do cluster. Este comando e o restore continuam a poder usar
> credenciais locais, fora do cluster.

## Testar a restauração

`RESTORE_DATABASE_URL` aponta para um banco de manutenção (nunca o banco de
origem), por exemplo um RDS restaurado por PITR ou instância de teste. O script
cria um banco descartável, restaura, valida e o dropa:

```bash
# rodando a partir da imagem de backup (tem psql, pg_restore e aws)
BUCKET="$(terraform -chdir=infra/terraform output -raw backup_bucket_name)"
docker run --rm \
  -v "$PWD/scripts:/scripts:ro" \
  -e RESTORE_DATABASE_URL="postgresql://<user>:<pass>@<rds-maintenance-endpoint>:5432/postgres" \
  -e AWS_REGION=us-east-2 \
  --entrypoint bash \
  includeluisferreira/linx-postgres-backup:dev \
  /scripts/restore-test.sh "s3://${BUCKET}/postgres/linx-<UTC>.dump"
```

Saída esperada: `[restore-test] restore ok: tables=<n> alembic=<rev>`.

> Para **PITR** (via primária, ADR 0005), usar
> `scripts/ha-rds-pitr-test.sh` / `restore-db-instance-to-point-in-time` com
> `PITR_SOURCE_URL`/`PITR_VALIDATE_URL`, validando marcador/commit timestamp
> (RPO <= 5 min), classe/subnet group/SG/Multi-AZ e `alembic_version` antes de
> apontar `DATABASE_URL`. Ver
> [`failover-runbook.md`](failover-runbook.md) e
> [`ha-dr-runbook.md`](ha-dr-runbook.md).

Também aceita um dump local: `scripts/restore-test.sh /caminho/linx-<UTC>.dump`.

## Retenção

O lifecycle do bucket (`infra/terraform/backup.tf`) expira objetos em
`postgres/` após **7 dias** e versões não-correntes após 1 dia. Não há poda no
script: ajustar a retenção é alterar o Terraform.

## Troubleshooting

| Sintoma | Causa provável |
| --- | --- |
| `ERROR: BACKUP_S3_BUCKET is required` | `BACKUP_S3_BUCKET` vazio no ConfigMap `linx-config`. |
| `ERROR: aws CLI not found` | Imagem errada; use `includeluisferreira/linx-postgres-backup`. |
| `AccessDenied` no `aws s3 cp` | Role do nó sem a policy `PostgresBackupS3` ou Terraform não aplicado. |
| `AccessDenied` no `aws s3 ls`/restore dentro do cluster | Role do nó sem `PostgresRestoreListS3`/`PostgresRestoreS3` ou instance profile/IMDSv2 sem credenciais; confirme Terraform aplicado (`GetObject`/`ListBucket` em `postgres/*`). |
| `Unable to locate credentials` | IMDSv2 bloqueado no pod; `automountServiceAccountToken` não substitui o instance profile. |
| `pg_dump: error: connection ...` | `DATABASE_URL` inválido no Secret ou RDS inacessível (SG `linx-rds`/failover). |
| Restore: `database ... already exists` | Execução anterior deixou o banco; dropar manualmente o `linx_restore_test_*` e repetir. |
