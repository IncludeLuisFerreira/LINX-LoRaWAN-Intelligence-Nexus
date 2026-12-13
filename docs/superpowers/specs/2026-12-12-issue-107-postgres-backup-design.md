# Issue #107 — Backup diário do PostgreSQL para S3

## Intenção e porquê

A issue #107 (Sprint 7 — Resiliência) pede `pg_dump` diário do PostgreSQL do
plano de controle enviado ao S3, com dump restaurável. Hoje
`docs/entrega-4.md` lista "sem backup/DR automatizado" como limitação
explícita; esta entrega fecha esse critério do Sprint.

O deploy real é **k3s + kustomize** (`infra/kubernetes`, validado por
`k8s-ci.yml`); o Docker Compose é ambiente de desenvolvimento. Portanto o
agendamento vive no cluster, não no Compose.

## Objetivos

- Dump `pg_dump --format=custom` (`-Fc`) do banco do plano de controle,
  enviado ao S3 **diariamente** por um CronJob do Kubernetes.
- Dump restaurável: `pg_restore` funciona em banco limpo (verificação
  documentada e script de restore-test).
- Retenção de **7 dias** no bucket, via lifecycle rule do Terraform.
- Permissão de menor privilégio: o role do nó (`linx-k3s-node`) ganha apenas
  as ações S3 necessárias ao prefixo de backup; sem chaves estáticas.
- Nome de bucket único (sufixo aleatório), criado por Terraform, exposto no
  ConfigMap `linx-config`.

## Não-objetivos

- Backup de Redis/RabbitMQ.
- Cópia cross-region / cross-account.
- PITR/WAL archiving (é dump lógico diário, não replicação contínua).
- Restauração automática; o restore é runbook manual.

## Anti-objetivos

- Cron dentro de container de aplicação, ou cron no Compose como única
  solução (não cobre o cluster).
- Instalar `aws-cli`/`postgresql-client` em tempo de execução do Job.
- Commitar credenciais ou nome de bucket com dados sensíveis.

## Restrições

- Região única `us-east-2`; sem replicação cross-region.
- `DATABASE_URL` usa esquema SQLAlchemy (`postgresql+psycopg://`); o script
  deve normalizar para o `pg_dump` (`postgresql://`).
- Pods herdam o instance profile do nó via IMDSv2 (hop limit 2).
- `kubectl kustomize` é o renderizador do CI; `configMapGenerator` com
  arquivos fora da raiz é evitado para não depender de load-restrictor.
- Versão do `pg_dump` deve casar com o servidor (PostgreSQL 15).

## Abordagens consideradas

| Abordagem | Trade-off | Decisão |
| --- | --- | --- |
| **A. CronJob k8s + imagem dedicada** (`postgres:15-alpine` + `aws-cli`), script versionado em `scripts/backup.sh` embutido na imagem, bucket/IAM no Terraform | Cobre o deploy real; reprodutível; sem instalação em runtime. Custo: mais arquivos e um workflow de publish | **Escolhida** |
| B. Serviço `cron` no docker-compose | Menos arquivos, mas não roda onde o Postgres real está; IAM/S3 do cluster ficam sem solução | Rejeitada |
| C. CronJob reusando `amazon/aws-cli` + `dnf install postgresql-client` | Um arquivo a menos, porém frágil (depende de repos a cada execução) e lento | Rejeitada |

## Design

### Script `scripts/backup.sh`

- Entradas por ambiente: `DATABASE_URL` (obrigatória), `BACKUP_S3_BUCKET`
  (obrigatória), `BACKUP_S3_PREFIX` (default `postgres`), `AWS_REGION`
  (default `us-east-2`).
- Normaliza `postgresql+psycopg://` → `postgresql://`.
- `set -euo pipefail`; falha alto se variável ausente ou comando indisponível.
- `pg_dump --format=custom --no-owner --no-privileges` → arquivo temporário
  `linx-<YYYY-mm-ddTHHMMSSZ>.dump`.
- Valida o dump com `pg_restore --list` antes do upload.
- Upload: `aws s3 cp` para `s3://$BUCKET/$PREFIX/<arquivo>`, com SSE e
  `--only-show-errors`.
- Remove o temporário (trap). Loga caminho S3 final (sem credenciais).
- Retenção é responsabilidade do lifecycle do bucket (não do script), o que
  mantém o script simples e idempotente.

### Script `scripts/restore-test.sh`

- Executa `pg_restore` de um dump (`s3://...` ou arquivo local) em um banco
  alvo descartável (`RESTORE_DATABASE_URL`), criado por ele mesmo
  (`linx_restore_test_<timestamp>`), com contagem de tabelas e `alembic_version`
  como prova, e drop no final (trap).
- Recusa rodar se o banco alvo já existir; nunca escreve no banco de origem.

### Imagem `infra/backup/Dockerfile`

- `FROM postgres:15-alpine`; `apk add --no-cache aws-cli ca-certificates`.
- `COPY backup.sh /usr/local/bin/backup.sh`, `chmod +x`, `USER postgres`.
- Contexto de build = `scripts/` (pequeno, sem PEM/chaves); `-f` aponta para o
  Dockerfile. `scripts/.dockerignore` ignora `*.pem`/`*.key` (exigência do
  workflow reutilizável de publish).
- Workflow `.github/workflows/publish-postgres-backup-image.yml` reusa
  `publish-linx-core-image.yml` (repo `includeluisferreira/linx-postgres-backup`).

### Manifesto `infra/kubernetes/base/postgres-backup.yaml`

- `CronJob` `postgres-backup`, namespace `linx`, `schedule: "0 3 * * *"`,
  `concurrencyPolicy: Forbid`, `restartPolicy: Never`, `backoffLimit: 1`,
  `activeDeadlineSeconds: 1800`, `successfulJobsHistoryLimit: 3`,
  `failedJobsHistoryLimit: 3`, `startingDeadlineSeconds: 600`.
- Container único: `includeluisferreira/linx-postgres-backup:dev`,
  `imagePullPolicy: Always`, `command: ["/usr/local/bin/backup.sh"]`.
- `env`: `DATABASE_URL` do Secret `linx-secrets`; `BACKUP_S3_BUCKET`,
  `BACKUP_S3_PREFIX`, `AWS_REGION` do ConfigMap `linx-config`;
  `AWS_EC2_METADATA_DISABLED=false`.
- `automountServiceAccountToken: false` (credenciais vêm do IMDS do nó).
- `nodeSelector`/tolerations: nenhum; roda em qualquer nó worker.
- Recursos: requests `cpu: 50m/memory: 128Mi`, limits
  `cpu: 500m/memory: 512Mi`.
- Adicionado ao `kustomization.yaml` do base.

### ConfigMap `linx-config`

Novas chaves: `BACKUP_S3_BUCKET: ""` (preencher após `terraform apply`),
`BACKUP_S3_PREFIX: "postgres"`, `AWS_REGION: "us-east-2"`.

### Terraform

- `infra/terraform/backup.tf`: bucket `linx-backups-<random hex>`,
  versioning, SSE-S3 (AES256), Public Access Block total, lifecycle
  `Expiration` 7 dias + `NoncurrentVersionExpiration` 1 dia, `force_destroy`
  false.
- `infra/terraform/iam.tf`: novo statement `PostgresBackupS3` no role
  `linx-k3s-node` com apenas `s3:PutObject` e `s3:AbortMultipartUpload` em
  `${bucket}/postgres/*` (escrita mínima do CronJob). Leitura de dumps
  (`GetObject`/`ListBucket`) fica fora do role do nó: o restore roda fora do
  cluster, com credenciais locais.
- `infra/terraform/outputs.tf`: output `backup_bucket_name`.
- Atualizar `infra/terraform/README.md` (tabela "O que é provisionado" +
  seção de backup).

### CI

- `k8s-ci.yml`: asserção de que o render do base contém `kind: CronJob` e
  `name: postgres-backup`.
- `restore-test` fica manual (runbook), pois exige banco alvo e credenciais.

### Documentação `docs/devops/backup-restore.md`

Runbook: aplicar Terraform, preencher `BACKUP_S3_BUCKET`, aplicar manifests,
disparar job manual (`kubectl create job --from=cronjob/postgres-backup`),
verificar objeto no S3, restaurar com `restore-test.sh` e validar
`alembic_version`, além de como revogar/limpar.

## Critérios de aceite mapeados

| Critério da issue | Como é atendido |
| --- | --- |
| Dump diário gerado e enviado ao S3 | CronJob `0 3 * * *` + `scripts/backup.sh` + bucket Terraform |
| Dump restaurável | `pg_restore --list` no script + `scripts/restore-test.sh` + runbook |
| Cron configurado e ativo | Manifesto no base kustomize, validado no `k8s-ci.yml` |

## O que fica com quem constrói

- Nome exato das tags de imagem no overlay (`dev` no base, `sha-*` no overlay
  platform) — seguir o padrão vigente.
- Formato do log do script (texto simples, stderr para erros).
- Ajuste fino de recursos do Job.
