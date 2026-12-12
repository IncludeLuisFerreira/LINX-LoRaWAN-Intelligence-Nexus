# PostgreSQL Backup (pg_dump → S3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Backup diário do PostgreSQL do plano de controle para S3 via CronJob no k3s, com dump restaurável e bucket provisionado por Terraform.

**Architecture:** Um CronJob `postgres-backup` roda diariamente uma imagem dedicada (`postgres:15-alpine` + `aws-cli`) que executa `scripts/backup.sh` embutido: `pg_dump -Fc`, valida com `pg_restore -l`, sobe ao S3 com SSE. Credenciais vêm do IMDS do nó (instance profile `linx-k3s-node`, policy mínima) e do Secret `linx-secrets`; o nome do bucket vem do ConfigMap `linx-config`. Retenção de 7 dias via lifecycle do Terraform.

**Tech Stack:** Bash, PostgreSQL 15, AWS CLI v2, Kubernetes (kustomize), Terraform (AWS provider ~>6), GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-12-issue-107-postgres-backup-design.md`

## Global Constraints

- Região única `us-east-2`; sem cross-region.
- `DATABASE_URL` chega como `postgresql+psycopg://...`; normalizar para `postgresql://`.
- Scripts: `set -euo pipefail`, nunca imprimir credenciais, falhar alto em variável ausente.
- Testes de ferramentas de `scripts/` usam `unittest` stdlib (`python3 -m unittest discover -s scripts/tests -t . -v`).
- Nome de bucket único: `linx-backups-<random hex>`.
- Retenção: 7 dias (Expiration) + 1 dia para versões não-correntes.
- Nenhum segredo versionado; `infra/kubernetes/linx-secrets.env` fica fora do git.
- Commits Conventional Commits com `(#107)`; `git add` explícito por arquivo.

## Review Focus

- `DATABASE_URL` sem prefixo SQLAlchemy (`postgresql://`), com `postgres://` ou com querystring (`?sslmode=require`) deve funcionar.
- Bucket ausente/vazio deve falhar com mensagem clara, sem dump órfão local.
- Restore em banco existente deve ser recusado (nunca sobrescrever).
- Job que falha no meio não deve deixar arquivo temporário nem objeto parcial "válido".
- CronJob com `concurrencyPolicy: Forbid` não deve sobrepor execuções.

---

### Task 1: `scripts/backup.sh` + teste

**Files:**
- Create: `scripts/backup.sh`
- Test: `scripts/tests/test_backup_script.py`

**Interfaces:**
- Consumes: variáveis `DATABASE_URL`, `BACKUP_S3_BUCKET`, `BACKUP_S3_PREFIX` (default `postgres`), `AWS_REGION` (default `us-east-2`).
- Produces: comando `backup.sh` que grava `s3://<bucket>/<prefix>/linx-<UTC ts>.dump`; exit 0 em sucesso, non-zero com mensagem em stderr em falha.

- [ ] **Step 1: Write the failing test**

`scripts/tests/test_backup_script.py` (unittest, stubs no `PATH` para `pg_dump`, `pg_restore`, `aws`):

```python
import os, stat, subprocess, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "backup.sh"

class BackupScriptTest(unittest.TestCase):
    def _stub(self, bindir: Path, name: str, body: str) -> None:
        p = bindir / name
        p.write_text("#!/usr/bin/env bash\n" + body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def test_fails_without_database_url(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"PATH": os.environ["PATH"], "BACKUP_S3_BUCKET": "b"}
            r = subprocess.run(["bash", str(SCRIPT)], env=env,
                               capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("DATABASE_URL", r.stderr)

    def test_fails_without_bucket(self):
        with tempfile.TemporaryDirectory() as d:
            env = {"PATH": os.environ["PATH"], "DATABASE_URL": "postgresql://u:p@h/db"}
            r = subprocess.run(["bash", str(SCRIPT)], env=env,
                               capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("BACKUP_S3_BUCKET", r.stderr)

    def test_normalizes_sqlalchemy_url_and_uploads(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            bindir, logs = d / "bin", d / "logs"
            bindir.mkdir(); logs.mkdir()
            self._stub(bindir, "pg_dump",
                f'printf "%s\\n" "$@" > {logs}/pg_dump.args\n'
                'while [ $# -gt 0 ]; do [ "$1" = "--file" ] && { : > "$2"; shift; }; shift; done\n')
            self._stub(bindir, "pg_restore", f'printf "%s\\n" "$@" > {logs}/pg_restore.args\n')
            self._stub(bindir, "aws", f'printf "%s\\n" "$@" > {logs}/aws.args\n')
            env = {"PATH": f"{bindir}:{os.environ['PATH']}",
                   "DATABASE_URL": "postgresql+psycopg://u:p@db:5432/linx",
                   "BACKUP_S3_BUCKET": "linx-backups-test",
                   "BACKUP_S3_PREFIX": "postgres"}
            r = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("postgresql://u:p@db:5432/linx", (logs / "pg_dump.args").read_text())
            self.assertNotIn("+psycopg", (logs / "pg_dump.args").read_text())
            aws_args = (logs / "aws.args").read_text()
            self.assertIn("s3://linx-backups-test/postgres/linx-", aws_args)
            self.assertIn("AES256", aws_args)

if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest scripts.tests.test_backup_script -v`
Expected: FAIL (`backup.sh` não existe / `/bin/bash: ... No such file`).

- [ ] **Step 3: Implement `scripts/backup.sh`**

Requisitos: `set -euo pipefail`; `die()` para stderr; `normalize_db_url()` substitui `postgresql+psycopg://` e `postgres://` por `postgresql://`; timestamp UTC `date -u +%Y%m%dT%H%M%SZ`; `mktemp -d` + `trap` de limpeza; `pg_dump --format=custom --no-owner --no-privileges --file=<tmp>/<nome> <url>`; validação `pg_restore --list <dump>`; upload `aws s3 cp <dump> s3://$BUCKET/$PREFIX/<nome> --sse AES256 --only-show-errors --region "$AWS_REGION"`; log final `s3://...` sem credenciais.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest scripts.tests.test_backup_script -v`
Expected: 3 testes PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/backup.sh scripts/tests/test_backup_script.py
git commit -m "feat(devops): add pg_dump-to-S3 backup script (#107)"
```

---

### Task 2: `scripts/restore-test.sh` + teste de guarda

**Files:**
- Create: `scripts/restore-test.sh`
- Test: `scripts/tests/test_restore_test_script.py`

**Interfaces:**
- Consumes: argumento 1 ou `BACKUP_SOURCE` (arquivo local ou `s3://`), `RESTORE_DATABASE_URL` (URL de manutenção, ex. `postgresql://u:p@host:5432/postgres`), opcional `AWS_REGION`.
- Produces: banco temporário `linx_restore_test_<epoch>` criado, restaurado, validado e dropado; exit 0 com resumo (`tables=<n> alembic=<rev>`), non-zero em falha.

- [ ] **Step 1: Write the failing test**

Checks: (a) `bash -n` passa; (b) falha sem fonte; (c) falha sem `RESTORE_DATABASE_URL`.

```python
import os, subprocess, unittest
from pathlib import Path
SCRIPT = Path(__file__).resolve().parents[1] / "restore-test.sh"

class RestoreTestScriptTest(unittest.TestCase):
    def test_syntax(self):
        self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPT)]).returncode, 0)

    def test_fails_without_source(self):
        env = {"PATH": os.environ["PATH"], "RESTORE_DATABASE_URL": "postgresql://x"}
        r = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("BACKUP_SOURCE", r.stderr)

    def test_fails_without_target(self):
        env = {"PATH": os.environ["PATH"]}
        r = subprocess.run(["bash", str(SCRIPT), "/tmp/x.dump"], env=env,
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("RESTORE_DATABASE_URL", r.stderr)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest scripts.tests.test_restore_test_script -v`
Expected: FAIL.

- [ ] **Step 3: Implement `scripts/restore-test.sh`**

Fluxo: validar fonte e `RESTORE_DATABASE_URL`; se `s3://`, baixar via `aws s3 cp`; derivar base URL removendo o path (`${url%/*}`) e montar `newurl="$base/$dbname"`; `psql "$base" -c "CREATE DATABASE \"$dbname\""`; `trap` com `DROP DATABASE IF EXISTS`; `pg_restore --no-owner --no-privileges --exit-on-error -d "$newurl" "$dump"`; contar tabelas em `information_schema.tables`; ler `alembic_version.version_num`; imprimir resumo.

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest scripts.tests.test_restore_test_script -v`
Expected: 3 testes PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/restore-test.sh scripts/tests/test_restore_test_script.py
git commit -m "feat(devops): add backup restore verification script (#107)"
```

---

### Task 3: Imagem de backup + workflow de publish

**Files:**
- Create: `infra/backup/Dockerfile`
- Create: `scripts/.dockerignore`
- Create: `.github/workflows/publish-postgres-backup-image.yml`

**Interfaces:**
- Consumes: `scripts/backup.sh` (Task 1).
- Produces: imagem `includeluisferreira/linx-postgres-backup:dev|sha-<7>|latest` com `/usr/local/bin/backup.sh` executável e `pg_dump`/`pg_restore` 15 + `aws`.

- [ ] **Step 1: Write `scripts/.dockerignore`**

```text
**/*.pem
**/*.key
__pycache__
```

- [ ] **Step 2: Write `infra/backup/Dockerfile`**

```dockerfile
FROM postgres:15-alpine
RUN apk add --no-cache aws-cli ca-certificates tzdata
COPY backup.sh /usr/local/bin/backup.sh
RUN chmod 0755 /usr/local/bin/backup.sh
USER postgres
ENTRYPOINT ["/usr/local/bin/backup.sh"]
```

- [ ] **Step 3: Write publish workflow**

Reusa `./.github/workflows/publish-linx-core-image.yml` com `service: postgres-backup`, `dockerfile: infra/backup/Dockerfile`, `repository: includeluisferreira/linx-postgres-backup`, `context: scripts`, `push: ${{ github.event_name != 'pull_request' }}`; triggers em `paths: scripts/backup.sh`, `infra/backup/**`, o próprio workflow + `workflow_dispatch`. Espelhar o bloco de `secrets`.

- [ ] **Step 4: Verificar build local**

Run: `docker build -f infra/backup/Dockerfile -t linx-postgres-backup:test scripts`
Expected: build OK; `docker run --rm --entrypoint sh linx-postgres-backup:test -c 'command -v pg_dump aws'` lista ambos.

- [ ] **Step 5: Commit**

```bash
git add infra/backup/Dockerfile scripts/.dockerignore .github/workflows/publish-postgres-backup-image.yml
git commit -m "chore(devops): build and publish postgres backup image (#107)"
```

---

### Task 4: CronJob no kustomize + ConfigMap + CI

**Files:**
- Create: `infra/kubernetes/base/postgres-backup.yaml`
- Modify: `infra/kubernetes/base/kustomization.yaml`
- Modify: `infra/kubernetes/base/linx-config.yaml`
- Modify: `.github/workflows/k8s-ci.yml`

**Interfaces:**
- Consumes: imagem (Task 3), Secret `linx-secrets` (`DATABASE_URL`).
- Produces: `CronJob/postgres-backup` no namespace `linx`; chaves `BACKUP_S3_BUCKET`, `BACKUP_S3_PREFIX`, `AWS_REGION` no ConfigMap `linx-config`.

- [ ] **Step 1: Add ConfigMap keys**

Em `linx-config.yaml` adicionar:

```yaml
  # Backup do PostgreSQL (issue #107). Preencha BACKUP_S3_BUCKET com
  # `terraform -chdir=infra/terraform output -raw backup_bucket_name`.
  BACKUP_S3_BUCKET: ""
  BACKUP_S3_PREFIX: "postgres"
  AWS_REGION: "us-east-2"
```

- [ ] **Step 2: Write `postgres-backup.yaml`**

`batch/v1 CronJob` `postgres-backup` em `linx`, `schedule: "0 3 * * *"`, `concurrencyPolicy: Forbid`, `startingDeadlineSeconds: 600`, `successfulJobsHistoryLimit: 3`, `failedJobsHistoryLimit: 3`; jobTemplate: `backoffLimit: 1`, `activeDeadlineSeconds: 1800`, `restartPolicy: Never`; pod: `automountServiceAccountToken: false`, container `postgres-backup` com `image: includeluisferreira/linx-postgres-backup:dev`, `imagePullPolicy: Always`, `command: ["/usr/local/bin/backup.sh"]`, `env` (`DATABASE_URL` do Secret; `BACKUP_S3_BUCKET`, `BACKUP_S3_PREFIX`, `AWS_REGION` do ConfigMap), resources requests `50m/128Mi` limits `500m/512Mi`.

- [ ] **Step 3: Register in kustomization**

Adicionar `- postgres-backup.yaml` em `resources`.

- [ ] **Step 4: Strengthen k8s-ci**

No passo "Render base manifests" acrescentar:

```bash
          echo "$out" | grep -q "^kind: CronJob$"
          echo "$out" | grep -A2 "^  name: postgres-backup$" | grep -q "schedule:"
```

- [ ] **Step 5: Verify render**

Run: `kubectl kustomize infra/kubernetes | grep -A6 "name: postgres-backup"`
Expected: CronJob com `schedule: "0 3 * * *"`.

- [ ] **Step 6: Commit**

```bash
git add infra/kubernetes/base/postgres-backup.yaml infra/kubernetes/base/kustomization.yaml infra/kubernetes/base/linx-config.yaml .github/workflows/k8s-ci.yml
git commit -m "feat(devops): add daily postgres backup CronJob (#107)"
```

---

### Task 5: Terraform bucket + IAM + output

**Files:**
- Create: `infra/terraform/backup.tf`
- Modify: `infra/terraform/iam.tf`
- Modify: `infra/terraform/outputs.tf`
- Modify: `infra/terraform/README.md`

**Interfaces:**
- Consumes: role `aws_iam_role.k3s_node` (existente).
- Produces: `aws_s3_bucket.backups` (nome `linx-backups-<hex>`), output `backup_bucket_name`; policy `PostgresBackupS3` no role do nó.

- [ ] **Step 1: Write `backup.tf`**

```hcl
resource "random_id" "backup_suffix" { byte_length = 3 }

resource "aws_s3_bucket" "backups" {
  bucket        = "linx-backups-${random_id.backup_suffix.hex}"
  force_destroy = false
}

resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket                  = aws_s3_bucket.backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    id     = "expire-postgres-dumps"
    status = "Enabled"
    filter { prefix = "postgres/" }
    expiration { days = 7 }
    noncurrent_version_expiration { noncurrent_days = 1 }
  }
}
```

- [ ] **Step 2: Add IAM statement**

Em `iam.tf`, dentro do policy do `k3s_node`, após `DecryptSsmSecureStrings`:

- `Sid = "PostgresBackupS3"`: `s3:PutObject`, `s3:AbortMultipartUpload`, `s3:GetObject` em `"${aws_s3_bucket.backups.arn}/*"`; `s3:ListBucket` em `aws_s3_bucket.backups.arn`.

- [ ] **Step 3: Add output**

```hcl
output "backup_bucket_name" {
  description = "Bucket S3 dos dumps diários do PostgreSQL (issue #107)."
  value       = aws_s3_bucket.backups.bucket
}
```

- [ ] **Step 4: Update README Terraform**

Na tabela "O que é provisionado": linha `Backup | Bucket S3 <nome> com versioning, SSE-S3, Public Access Block e lifecycle de 7 dias; policy mínima no role do nó`. Seção curta: `terraform output -raw backup_bucket_name` → preencher `BACKUP_S3_BUCKET` no `linx-config`.

- [ ] **Step 5: Verify**

Run: `terraform -chdir=infra/terraform fmt -check -recursive` e `terraform -chdir=infra/terraform validate`
Expected: sem diff de formatação; validate OK (após `init`, se credenciais disponíveis; se não, registrar como não executado).

- [ ] **Step 6: Commit**

```bash
git add infra/terraform/backup.tf infra/terraform/iam.tf infra/terraform/outputs.tf infra/terraform/README.md
git commit -m "feat(devops): provision S3 backup bucket and node policy (#107)"
```

---

### Task 6: Runbook + validação final + PR

**Files:**
- Create: `docs/devops/backup-restore.md`
- Modify: `docs/entrega-4.md` (remover "sem backup" da lista de limitações, se aplicável)

**Interfaces:**
- Consumes: tudo das tasks anteriores.
- Produces: runbook operacional.

- [ ] **Step 1: Write runbook**

Conteúdo: pré-requisitos; aplicar TF e preencher `BACKUP_S3_BUCKET`; aplicar manifests; disparar job manual (`kubectl create job --from=cronjob/postgres-backup backup-manual-$(date +%s) -n linx`); conferir logs e objeto (`kubectl logs job/...`, `aws s3 ls`); restaurar (`docker run --rm -v "$PWD/scripts:/scripts:ro" -e RESTORE_DATABASE_URL -e AWS_REGION --entrypoint bash includeluisferreira/linx-postgres-backup:dev /scripts/restore-test.sh s3://...`); validar `alembic_version`; troubleshooting (IMDS, permissão S3, bucket vazio).

- [ ] **Step 2: Run full tooling tests**

Run: `python3 -m unittest discover -s scripts/tests -t . -v`
Expected: todos PASS.

- [ ] **Step 3: Lint scripts**

Run: `bash -n scripts/backup.sh scripts/restore-test.sh` e `shellcheck scripts/backup.sh scripts/restore-test.sh` (se instalado; senão registrar).
Expected: sem erros.

- [ ] **Step 4: Commit**

```bash
git add docs/devops/backup-restore.md docs/entrega-4.md
git commit -m "docs(devops): add postgres backup and restore runbook (#107)"
```

- [ ] **Step 5: Branch, push e PR**

```bash
git fetch origin
git switch -c feat/107-postgres-backup origin/develop
# (commits já feitos; se a branch foi criada antes, rebase antes do primeiro push)
git push -u origin feat/107-postgres-backup
gh pr create --base develop --title "feat(devops): PostgreSQL backup (pg_dump daily to S3) (#107)" --body "..."
```

PR body: o que foi feito, por que, arquivos, como testar (passos manuais), o que o CI cobre (`k8s-ci` renderiza CronJob; backend-ci não cobre os scripts) e pendências (`terraform validate` local, apply requer credenciais).
