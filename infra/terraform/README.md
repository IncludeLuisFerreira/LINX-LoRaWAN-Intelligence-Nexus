# Terraform — Cluster K3s (AWS)

Infraestrutura da sandbox LINX em `us-east-2`: VPC com 3 subnets públicas e
3 privadas (NAT único), um master K3s e ASG de `node_count` workers em 3 AZs,
RDS PostgreSQL Multi-AZ/PITR (preparado, **apply bloqueado pelo gate do ADR
0005**), IAM de menor privilégio + policy EBS CSI, token no SSM Parameter
Store, CloudWatch (log group, métricas, alarmes e SNS) e ALB opcional. O state fica em S3 com lock nativo (`use_lockfile`, Terraform >= 1.10),
em **um bucket único** com chave por ambiente (`env/dev/terraform.tfstate` e
`env/prod/terraform.tfstate`).

> O CI de `.github/workflows/terraform-ci.yml` roda apenas `fmt -check`,
> `validate -backend=false` e `test` (com `mock_provider`) em PR/push. Não há
> `apply`/`destroy` automatizado: o `plan` via GitHub Actions é somente
> `workflow_dispatch` em `main`, protegido por Environment + OIDC, e o `apply`
> é local, com credenciais próprias. Veja
> [`docs/devops/k3s-aws-ci-cd.md`](../../docs/devops/k3s-aws-ci-cd.md).

## O que é provisionado

| Camada | Recursos |
| --- | --- |
| Rede | VPC `10.0.0.0/16`; 3 subnets públicas `10.0.1-3.0/24` (AZs a/b/c); 3 subnets privadas `10.0.11-13.0/24` (RDS); 1 NAT Gateway em `us-east-2a` (SPOF de egress das privadas) + route table privada. AZs derivadas de `data.aws_availability_zones`. |
| Computação | 1 master K3s (`t3.small`, SPOF declarado ADR 0008) + ASG de workers `t3.small` (`node_count` default 3, `max_worker_count` 6) distribuído pelas 3 subnets públicas; Ubuntu 22.04, IMDSv2 obrigatório, root EBS gp3 20 GiB criptografado. |
| RDS (preparado) | `aws_db_instance.postgres` Multi-AZ, `publicly_accessible=false`, 3 subnets privadas, SG `linx-rds` (TCP/5432 só do SG dos nós), storage cifrado, `backup_retention_period>=7`, `deletion_protection=true`, `skip_final_snapshot=false`. **Apply bloqueado** até ao gate do ADR 0005 (orçamento/SCP/RCP/disponibilidade). |
| K3s | Server com `--secrets-encryption`; token gerado por `random_password`, salvo em `/linx/k3s/token` (SSM `SecureString`) e buscado no first boot via instance profile. |
| IAM | Role/instance profile `linx-k3s-node` com CloudWatch Logs/Metrics, leitura dos parâmetros SSM do projeto, `kms:Decrypt` em `alias/aws/ssm`, S3 backup **e restore** (`postgres/*`) e attachment da policy `linx-ebs-csi` (volumes/snapshots/KMS EBS; IRSA fica como evolução). Sem chaves estáticas. |
| Observabilidade | Log Group `/linx/${var.environment}/k3s/containers`, dois filtros de métrica, tópico SNS, alarmes de CPU/status/erros, três dashboards por domínio e quatro consultas Logs Insights. O Fluent Bit é um DaemonSet em `infra/kubernetes/base/fluent-bit.yaml`, com `LOG_GROUP_NAME` ajustado por overlay/patch de ambiente, aplicado separadamente. |
| ALB | Opt-in (`enable_alb = true`), público, em duas AZs. Target groups `instance` na 30080 (`identity-api`, health `GET /health`) e na 30081 (`frontend`, health `GET /`), além do listener dedicado 8080 para o CloudFront da SPA. HTTP 80 e HTTPS 443 opcional via certificado ACM. |
| Segredos da app | Parâmetro SSM opcional `/linx/app-secrets` (`SecureString`, env-file) criado só quando `linx_app_secrets_env` é informado. |
| Backup | Bucket S3 `linx-backups-<hex>` com versioning, SSE-S3, Public Access Block e lifecycle de 7 dias (`postgres/`); o CronJob `postgres-backup` sobe o dump diário. Policy mínima `PostgresBackupS3` no role do nó. |

## Backend S3 — bootstrap (uma única vez)

O bucket precisa de **versioning**, **criptografia em repouso** e **Public
Access Block**. O state contém o token K3s e, se usado, o conteúdo de
`/linx/app-secrets`: trate-o como material sensível.

```bash
AWS_REGION=us-east-2
BUCKET=linx-k3s-tfstate

aws s3api create-bucket --bucket "$BUCKET" --region "$AWS_REGION" \
  --create-bucket-configuration LocationConstraint="$AWS_REGION"

aws s3api put-bucket-versioning --bucket "$BUCKET" \
  --versioning-configuration Status=Enabled

# SSE-S3 (AES256), sem custo adicional de KMS.
aws s3api put-bucket-encryption --bucket "$BUCKET" \
  --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'

aws s3api put-public-access-block --bucket "$BUCKET" \
  --public-access-block-configuration \
  'BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true'
```

Confira:

```bash
aws s3api get-bucket-versioning --bucket "$BUCKET" --region "$AWS_REGION"
aws s3api get-bucket-encryption --bucket "$BUCKET" --region "$AWS_REGION"
aws s3api get-public-access-block --bucket "$BUCKET" --region "$AWS_REGION"
```

> O lock via DynamoDB **não é usado**: o `use_lockfile` grava o lock num objeto
> `terraform.tfstate.tflock` no S3 e não exige DynamoDB.

> Se `create-bucket` falhar com `BucketAlreadyExists`, troque
> `linx-k3s-tfstate` por um nome globalmente único nos arquivos
> `environments/dev.backend.hcl` e `environments/prod.backend.hcl`.

O backend é parcial em `main.tf` (`backend "s3" {}`); bucket, key, região e
`use_lockfile` vêm de `environments/<environment>.backend.hcl`. Os dois
ambientes compartilham o bucket, mas têm state e lock separados pela key.

Depois:

```bash
terraform -chdir=infra/terraform init \
  -backend-config=environments/dev.backend.hcl
terraform -chdir=infra/terraform plan -var-file=terraform.tfvars
```

Para o ambiente `prod`, use `environments/prod.backend.hcl` e um tfvars com
`environment = "prod"` (o nome do arquivo de tfvars é livre; o default é
`terraform.tfvars`). A variável `environment` aceita apenas `dev` ou `prod`.

### Migração única do state raiz para `env/dev` (dev)

O state atual do ambiente dev está na chave raiz `terraform.tfstate` do bucket
`linx-k3s-tfstate`. A configuração nova **não** mantém compatibilidade
simultânea com a chave raiz: faça a migração uma única vez, com backup e sem
outro `terraform` rodando no mesmo bucket.

```bash
BUCKET=linx-k3s-tfstate
BACKUP="/tmp/linx-k3s-tfstate-raiz-$(date -u +%Y%m%dT%H%M%SZ).json"
aws s3 cp "s3://${BUCKET}/terraform.tfstate" "$BACKUP"
test -s "$BACKUP"

cd infra/terraform
terraform init -backend-config=environments/dev.backend.hcl -migrate-state
# confirme "yes" para copiar o state para env/dev/terraform.tfstate
terraform plan -var-file=terraform.tfvars   # esperado: "No changes"
```

Guarde o backup até validar o `plan`. O `prod` começa novo em
`env/prod/terraform.tfstate`, sem herdar nem migrar o state raiz. Depois da
migração, a fonte de verdade do dev é `env/dev/terraform.tfstate`; não rode
mais comandos com a configuração antiga apontando para a chave raiz.

Se um state local antigo (anterior ao backend S3) ainda existir, copie-o para
`infra/terraform/terraform.tfstate` antes do `init -migrate-state` acima; o
Terraform oferece a cópia para o S3 também.

## Variáveis

Copie o exemplo e ajuste os valores locais (o `terraform.tfvars` é ignorado
pelo git):

```bash
cp infra/terraform/terraform.tfvars.example infra/terraform/terraform.tfvars
```

| Variável | Default | Observação |
| --- | --- | --- |
| `aws_region` | `us-east-2` | Região dos recursos regionais. |
| `aws_profile` | `linx-dev` | Profile do AWS CLI. |
| `environment` | `dev` | Usado em tags e nomes (até 12 caracteres). |
| `key_name` | — | **Obrigatório**: EC2 Key Pair existente. |
| `ssh_cidr` | — | **Obrigatório**: CIDR /32 do seu IP. `0.0.0.0/0` e `::/0` são rejeitados pela validação. |
| `node_count` | `3` | Workers desejados/mínimos no ASG (recomendado 3 para 3 AZs). |
| `max_worker_count` | `6` | Máximo do ASG de workers. |
| `rds_instance_class` | `db.t4g.micro` | Classe RDS (validar no gate ADR 0005). |
| `rds_engine_version` | `15` | Versão major PostgreSQL. |
| `rds_allocated_storage` | `20` | Storage inicial (GiB). |
| `rds_max_allocated_storage` | `100` | Storage máximo (GiB). |
| `rds_backup_retention_period` | `7` | Dias de backup/PITR (mínimo 7). |
| `rds_db_name` | `linx` | Database inicial. |
| `rds_username` | `linx` | Master user. |
| `rds_password` | `""` | Sensível; definir via `TF_VAR_rds_password`/tfvars local (>=12 chars). Vazio bloqueia plan/apply (Gate ADR 0005). |
| `master_instance_type` | `t3.small` | Tipo do master. Workers usam `t3.small`. |
| `nodeport_enabled` | `false` | Se `true`, libera 30000-32767 no SG a partir de `ssh_cidr`. |
| `log_retention_days` | `7` | Retenção do CloudWatch Log Group. |
| `alert_email` | `""` | Assinatura e-mail do SNS (exige confirmação). |
| `cpu_alarm_threshold` | `80` | Limite (%) dos alarmes de CPU. |
| `enable_alb` | `false` | ALB público opt-in (gera custo). |
| `alb_certificate_arn` | `""` | Certificado ACM para HTTPS; vazio mantém HTTP forward. |
| `alb_ingress_cidr` | `""` | CIDR de HTTP/HTTPS no ALB; vazio usa `ssh_cidr`. |
| `linx_app_secrets_parameter_name` | `/linx/app-secrets` | Nome do parâmetro SSM de segredos da app. |
| `linx_app_secrets_env` | `""` | Conteúdo env-file do parâmetro; sensível; vazio não cria. |

Descubra seu IP público:

```bash
curl -s https://checkip.amazonaws.com
```

## Apply e destroy locais

```bash
aws login --region us-east-2 --profile linx-dev
export AWS_PROFILE=linx-dev

cd infra/terraform
terraform init -backend-config=environments/dev.backend.hcl
terraform plan -var-file=terraform.tfvars
terraform apply -var-file=terraform.tfvars
```

> O provider `hashicorp/aws` `~> 6.0` resolve as credenciais gravadas pelo
> `aws login` no `~/.aws/config`. O provider v5 falha com
> `No valid credential sources found` nesse fluxo.

Para destruir (o bucket do state **não** é gerenciado pelo Terraform e
permanece):

```bash
terraform destroy -var-file=terraform.tfvars
```

> O state é por ambiente (`env/dev` e `env/prod`). Não rode dois `apply` no
> mesmo ambiente ao mesmo tempo: o lock nativo do S3 serializa as operações,
> mas o segundo comando falha enquanto o primeiro estiver em execução.

### Atualização de um cluster já existente

Esta versão move o token para o SSM, adiciona instance profile, exige IMDSv2 e
criptografa o volume root. Em um cluster criado pela versão anterior, o `plan`
vai mostrar **`must be replaced`** para o master e os workers, porque
`user_data`, `iam_instance_profile` e `root_block_device` mudaram (e
`user_data_replace_on_change = true`). Isso recria as instâncias e apaga dados
locais: PVCs `local-path`/`emptyDir` de workloads antigos (o Postgres do
laboratório foi removido em #454 e vive em RDS; os volumes HA usam `ebs-gp3`).
Faça backup/export do que importa e planeje uma janela, ou trate como
recriação de ambiente descartável. O bucket/state não é afetado.

## Acesso e verificação

```bash
terraform -chdir=infra/terraform output master_public_ip
terraform -chdir=infra/terraform output -raw ssh_command
terraform -chdir=infra/terraform output worker_asg_name

ssh -i ~/.ssh/<key_name>.pem ubuntu@<master_public_ip>
kubectl get nodes
kubectl -n linx get pods
```

O output `k3s_token` é sensível. Evite imprimi-lo em terminal compartilhado;
prefira ler o valor diretamente do SSM quando necessário (veja abaixo).

## SSM: token do K3s

O token do cluster **não fica mais no `user_data`**. O Terraform gera um
`random_password`, grava em `/linx/k3s/token` como `SecureString` (chave
AWS-managed `alias/aws/ssm`) e o `user_data` do master/workers (renderizado por
`templatefile` a partir de `infra/terraform/templates/*.tftpl`, com o shebang na
coluna 0):

1. instala o AWS CLI v2;
2. obtém o token com `aws ssm get-parameter --with-decryption` usando o
   instance profile `linx-k3s-node`;
3. exporta `K3S_TOKEN` apenas em memória e instala o K3s.

Verifique o parâmetro sem imprimir o valor:

```bash
aws ssm describe-parameters \
  --region us-east-2 \
  --parameter-filters "Key=Name,Values=/linx/k3s/token" \
  --query 'Parameters[0].{Name:Name,Type:Type,Tier:Tier}'
# esperado: Type=SecureString, Tier=Standard
```

No master, confirme que o instance profile consegue ler o parâmetro:

```bash
aws ssm get-parameter --name /linx/k3s/token --with-decryption \
  --region us-east-2 --query 'Parameter.Value' --output text >/dev/null && echo OK
```

> O `user_data` roda com `set -euo pipefail` e sem `-x`, para não vazar o token
> nos logs do cloud-init. A role só tem `ssm:GetParameter`/`GetParameters` nos
> parâmetros do projeto (`/linx/k3s/token` e no nome configurado em
> `linx_app_secrets_parameter_name`).

## Segredos da aplicação (`/linx/app-secrets`)

O parâmetro é **opcional** e usa o formato env-file aceito por
`kubectl create secret generic --from-env-file`:

```dotenv
DATABASE_URL=postgresql+psycopg://user:pass@host:5432/db
POSTGRES_PASSWORD=...
SERVICE_TOKEN=...
```

Há dois caminhos:

**A. Popular manualmente (recomendado para segredos reais).** Deixe
`linx_app_secrets_env` vazio; o Terraform não cria nem sobrescreve o parâmetro,
mas a role já tem permissão no nome configurado.

```bash
cp infra/kubernetes/linx-secrets.example.env /tmp/linx-secrets.env
# edite /tmp/linx-secrets.env; nunca versione esse arquivo

aws ssm put-parameter \
  --name /linx/app-secrets \
  --type SecureString \
  --value "file:///tmp/linx-secrets.env" \
  --overwrite \
  --region us-east-2

rm -f /tmp/linx-secrets.env
```

**B. Bootstrap via Terraform.** Preencha `linx_app_secrets_env` em um
`terraform.tfvars` local (ignorado pelo git) ou via
`TF_VAR_linx_app_secrets_env`. O conteúdo fica no state remoto — o bucket do
backend precisa estar criptografado e com acesso restrito. O limite do tier
Standard é 4 KiB.

> ⚠️ Se você criou o parâmetro pela opção B e depois esvaziar
> `linx_app_secrets_env`, o `apply` **destrói** o parâmetro SSM. Para migrar
> para o modo manual, remova o recurso do state antes
> (`terraform state rm 'aws_ssm_parameter.app_secrets[0]'`) ou mantenha a
> variável preenchida.

### Sincronizar no cluster

No master (o AWS CLI v2 já foi instalado pelo `user_data` e o instance profile
tem permissão no parâmetro):

```bash
# com o repositório clonado no master
bash infra/scripts/sync-linx-secrets-from-ssm.sh
```

Se o repositório não estiver no master, copie apenas o script:

```bash
scp -i ~/.ssh/<key_name>.pem \
  infra/scripts/sync-linx-secrets-from-ssm.sh ubuntu@<master_public_ip>:/tmp/
ssh -i ~/.ssh/<key_name>.pem ubuntu@<master_public_ip> \
  'bash /tmp/sync-linx-secrets-from-ssm.sh'
```

> O `--from-env-file=/dev/stdin` foi validado com kubectl v1.31 (dry-run local).
> Se o master usar uma versão antiga que não aceite stdin não-seekable, copie
> o valor para um arquivo temporário `0600` (com `trap` para removê-lo) antes
> de rodar o `kubectl create secret`.

O script:

- lê `LINX_APP_SECRETS_PARAMETER` (default `/linx/app-secrets`) e `AWS_REGION`
  (default `us-east-2`);
- valida que o parâmetro existe, não está vazio e contém ao menos uma linha
  `KEY=value`;
- aplica o Secret `linx-secrets` no namespace `linx` de forma idempotente
  (`kubectl create ... --dry-run=client -o yaml | kubectl apply -f -`);
- **não imprime valores** (só nomes de chaves/erros).

Verifique apenas as chaves do Secret, sem valores:

```bash
kubectl -n linx get secret linx-secrets \
  -o go-template='{{range $k,$v := .data}}{{$k}}{{"\n"}}{{end}}'
```

Depois de atualizar o parâmetro, rode o script e reinicie os consumidores para
garantir o rollout com os valores novos:

```bash
kubectl -n linx rollout restart \
  deployment/identity-api \
  deployment/jobs-worker deployment/jobs-status-worker
kubectl -n linx rollout status deployment/identity-api
```

## K3s secrets encryption

O server sobe com `--secrets-encryption`, que criptografa os Secrets do
Kubernetes em repouso no etcd. Em um cluster **já existente**, a flag só
criptografa segredos gravados depois da habilitação: os Secrets antigos
continuam em texto claro até serem reescritos.

No master, confirme a flag:

```bash
systemctl cat k3s | grep -- '--secrets-encryption'
sudo k3s secrets-encrypt status
```

Para reescrever os Secrets existentes (cluster de laboratório; faça backup e
não rode às cegas em produção):

```bash
for ns in $(kubectl get ns -o jsonpath='{.items[*].metadata.name}'); do
  for s in $(kubectl -n "$ns" get secrets -o jsonpath='{.items[*].metadata.name}'); do
    kubectl -n "$ns" get secret "$s" -o json |
      kubectl -n "$ns" replace -f - >/dev/null 2>&1 || true
  done
done
```

Alguns Secrets gerenciados pelo sistema podem ser imutáveis; o `|| true` evita
abortar o loop. Confirme novamente com `sudo k3s secrets-encrypt status` e
verifique os pods depois da reescrita.

## IAM, IMDSv2 e EBS

A role `linx-k3s-node` (inline policy de mesmo nome) permite apenas:

- `logs:CreateLogStream`, `logs:PutLogEvents` e `logs:DescribeLogStreams` no
  Log Group `/linx/${var.environment}/k3s/containers` e seus streams;
- `logs:DescribeLogGroups` em `*` (a API não tem recurso por grupo);
- `cloudwatch:PutMetricData` em `*` (idem);
- `ssm:GetParameter`/`ssm:GetParameters` em `/linx/k3s/token` e no parâmetro de
  segredos configurado;
- `kms:Decrypt` na chave AWS-managed `alias/aws/ssm`.

Não há access keys: os nós usam o instance profile `linx-k3s-node`. O IMDSv2 é
obrigatório (`http_tokens = "required"`, hop limit 2) e o volume root é gp3 de
20 GiB criptografado com a chave AWS-managed `alias/aws/ebs`.

Verificação local:

```bash
aws iam list-role-policies --role-name linx-k3s-node
aws iam get-instance-profile --instance-profile-name linx-k3s-node \
  --query 'InstanceProfile.Roles[0].RoleName'

aws ec2 describe-instances --region us-east-2 \
  --filters "Name=tag:Project,Values=linx" \
  --query 'Reservations[].Instances[].{Id:InstanceId,HttpTokens:MetadataOptions.HttpTokens,HttpEndpoint:MetadataOptions.HttpEndpoint}'
```

No master, prove que o IMDSv2 está ativo e que a role está anexada:

```bash
TOKEN=$(curl -sX PUT http://169.254.169.254/latest/api/token \
  -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')
curl -s -H "X-aws-ec2-metadata-token: $TOKEN" \
  http://169.254.169.254/latest/meta-data/iam/security-credentials/
# esperado: linx-k3s-node
```

> Uma chamada ao IMDS sem o token retorna `401` — é o comportamento esperado
> com `http_tokens = "required"`.

## CloudWatch e SNS

O Terraform cria o Log Group `/linx/${var.environment}/k3s/containers`, dois
filtros de métrica (`LINX/Application/LogErrors` e `LogErrorsByService`), o
tópico SNS `linx-<environment>-alerts`, os alarmes, três dashboards por domínio
e quatro consultas Logs Insights salvas. O nome do Log Group é a fonte de verdade
para o `LOG_GROUP_NAME` do Fluent Bit.

O Fluent Bit é um DaemonSet aplicado separadamente. O base tem default `dev`
(`/linx/dev/k3s/containers`); cada overlay de deploy aplica o patch `dev`, e os
wrappers `infra/kubernetes/overlays/prod/<deploy>` aplicam `prod`
(`/linx/prod/k3s/containers`). Depois do `terraform apply`, aplique **somente** o
manifesto/overlay do agente para não arrastar outras mudanças do kustomize:

```bash
# dev (equivale ao base/fluent-bit.yaml)
kubectl apply -f infra/kubernetes/base/fluent-bit.yaml
# prod
kubectl kustomize infra/kubernetes/overlays/prod/nodeport | kubectl apply -f -
kubectl -n linx rollout status ds/fluent-bit
```

Catálogo de dashboards, nomes, consultas, demo, janela de transição do Log
Group e troubleshooting:
[`docs/devops/cloudwatch.md`](../../docs/devops/cloudwatch.md).

## ALB opt-in (custo)

O ALB é opcional e **não** é criado com os defaults. Para habilitar:

```hcl
enable_alb          = true
alb_certificate_arn = "arn:aws:acm:us-east-2:<account>:certificate/<id>" # opcional
alb_ingress_cidr    = "" # vazio usa ssh_cidr
```

Pré-requisitos:

1. aplicar o overlay NodePort que expõe o `identity-api` na porta 30080 e o
   `frontend` na 30081:

   ```bash
   kubectl apply -k infra/kubernetes/overlays/nodeport
   ```

2. para HTTPS, ter um certificado ACM **na mesma região** (`us-east-2`),
   validado por DNS ou e-mail. Sem certificado, o listener HTTP 80 faz
   `forward` direto para o target group;
3. liberar o CIDR de origem em `alb_ingress_cidr` ou aceitar o fallback
   `ssh_cidr`.

Comportamento:

- target group `instance` na porta 30080 para o `identity-api` (health
  `GET /health`) e na 30081 para o `frontend` (health `GET /`), matcher `200`,
  intervalo 30s, timeout 5s;
- attachments no master **e** em todos os workers (o K3s server é
  schedulable por padrão, então os pods podem ser agendados no master);
- HTTP 80 → forward (sem certificado) ou redirect 301 para HTTPS 443 (com
  certificado); listener 8080 → frontend, com `/api/*` para o `identity-api`;
- HTTPS 443 com `ELBSecurityPolicy-TLS13-1-2-2021-06`;
- SG próprio do ALB e regras ALB → nós nas 30080/30081 (independente de
  `nodeport_enabled`; o ALB não usa a faixa pública de NodePort);
- alarmes de 5XX e unhealthy hosts.

Verificação:

```bash
terraform -chdir=infra/terraform output -raw alb_dns_name
terraform -chdir=infra/terraform output alb_https_enabled

curl -i "http://$(terraform -chdir=infra/terraform output -raw alb_dns_name)/health"
# com certificado: use https:// e espere o redirect 301 no HTTP
```

> **Custo:** o ALB cobra por hora (~US$ 0,0225/h em us-east-2, ~US$ 16/mês) e
> por LCU. Para um orçamento de estudante, mantenha `enable_alb = false` e use
> `kubectl port-forward`/SSH no master. O certificado público no ACM é gratuito.
>
> O ALB cobre o `api-gateway` via NodePort 30080 (roteando identity/control) e o
> `frontend` (SPA) via NodePort 30081. Ele **não** expõe um ingress controller
> (o host gRPC do `agent_bridge` foi removido na #336).

## Site estático + Cognito (issue #347)

O `web_site.tf` cria o bucket S3 privado, o OAC e a distribuição CloudFront com
duas origens:

- `s3-frontend` (default e `/_astro/*`) — site estático com CloudFront Function
  que resolve `/about/` e `/about` para `/about/index.html`;
- `alb-identity` (`/api/*`) — apenas quando `enable_alb = true`; encaminha
  cookies/query/headers sem cache para o `identity_api`.

O CloudFront acessa o ALB por **HTTP 80** na rede origin-facing. Com
`alb_certificate_arn`, o listener HTTP 80 tem uma regra `priority=10` que
encaminha `/api/*` sem redirect; o restante continua com 301 para HTTPS.

Todos os recursos de `web_site.tf` e `cognito.tf` usam `count = enable_alb ? 1 : 0`.
Com `enable_alb = false`, nada do site/Cognito é criado e os outputs
`frontend_*`/`cognito_*` são `null`; o login Cognito não existe.

O Cognito (`cognito.tf`) cria o user pool, o domínio da Hosted UI e o app client
com callbacks em `http://localhost:4321/api/auth/callback`,
`https://<cloudfront-do-site>/api/auth/callback` e
`https://<cloudfront-da-plataforma>/auth/callback`.

Pré-requisitos:

1. `enable_alb = true` (cria o site/Cognito e a origem `/api/*`; com `false`
   nada do site é criado);
2. aplicar o overlay NodePort do `identity-api`;
3. configurar o `identity_api` com os outputs:
   `COGNITO_DOMAIN`, `COGNITO_CLIENT_ID`, `COGNITO_USER_POOL_ID`,
   `COGNITO_REGION`, `SITE_URL=https://<cloudfront>` e
   `ALLOWED_ORIGINS=<origem da SPA>`;
4. publicar o build estático e invalidar o cache:

   ```bash
   (cd website && npm run build)
   aws s3 sync website/dist/ "s3://$(terraform output -raw frontend_bucket_name)" --delete
   aws cloudfront create-invalidation \
     --distribution-id "$(terraform output -raw frontend_cloudfront_distribution_id)" \
     --paths "/*"
   ```

O CloudFront usa certificado default `*.cloudfront.net`; domínio próprio/ACM
continua fora desta entrega. Rotas estáticas desconhecidas retornam o 403 do
S3/OAC (não há `custom_error_response`, para não transformar erros JSON de
`/api/*` em HTML).

## SPA da plataforma (issue #357)

O `platform.tf` cria uma distribuição CloudFront separada para a SPA React
(`client/frontend`), com origem no listener **8080** do ALB:

- default → SPA sem cache (`/`, deep links e `/api/*`);
- `/assets/*` → SPA com `Managed-CachingOptimized` (nomes com hash do Vite);
- `/api/*` → target group do `identity_api` (mesma regra do listener 80).

O listener 8080 é HTTP interno (TLS termina no CloudFront) e só aceita tráfego
da prefix list `cloudfront.origin-facing` **e** do header `X-Origin-Verify`
gerado por `random_password` e injetado como custom header da origem. O
default action do listener é `403`; regras sem o header não alcançam os
targets, evitando que outra distribuição CloudFront use a origem 8080.

Pré-requisitos: overlay NodePort aplicado (30080 e 30081), imagem publicada
(`sha-*` via `infra/kubernetes/overlays/platform`) e `PLATFORM_APP_URL` no
ConfigMap `linx-config` igual ao `platform_cloudfront_url`:

```bash
terraform -chdir=infra/terraform output -raw platform_cloudfront_url
kubectl -n linx edit configmap linx-config   # ajuste PLATFORM_APP_URL
kubectl -n linx rollout restart deployment/identity-api
kubectl -n linx rollout restart deployment/frontend
```

Depois do login em `mode=platform`, o `identity_api` devolve o usuário para
`<PLATFORM_APP_URL>/auth/callback`; a SPA troca o code pelo JWT e abre o tenant
do usuário (ou a lista quando não houver tenant).

## Deploy dos manifests (manual)

A API do K3s (6443) é restrita à VPC, então não dá para rodar `kubectl` direto
da sua máquina. Rode no master via SSH ou renderize localmente e envie por
pipe:

```bash
# opção 1: repositório clonado no master
ssh -i ~/.ssh/<key_name>.pem ubuntu@<master_public_ip>
kubectl apply -f infra/kubernetes/base/namespace.yaml
bash infra/scripts/sync-linx-secrets-from-ssm.sh
kubectl apply -k infra/kubernetes

# opção 2: renderizar localmente e aplicar via SSH
kubectl kustomize infra/kubernetes |
  ssh -i ~/.ssh/<key_name>.pem ubuntu@<master_public_ip> 'kubectl apply -f -'
```

As imagens padrão são as tags `:dev` do Docker Hub. Detalhes de Namespace,
Secrets, mTLS e overlays estão em
[`infra/kubernetes/README.md`](../kubernetes/README.md).

### Bucket de backup (issue #107)

O Terraform cria `linx-backups-<hex>`. Depois do apply, preencha o ConfigMap
`linx-config` com o nome do bucket (o CronJob `postgres-backup` lê essa chave):

```bash
terraform -chdir=infra/terraform output -raw backup_bucket_name
# edite BACKUP_S3_BUCKET em infra/kubernetes/base/linx-config.yaml e reaplique
kubectl apply -k infra/kubernetes
```

O runbook de backup/restore está em
[`docs/devops/backup-restore.md`](../../docs/devops/backup-restore.md).

## Limitações e trade-offs

- **Workloads em uma única AZ:** master e workers ficam na subnet da primeira
  AZ disponível (ex. `us-east-2a`). A subnet da segunda AZ (ex. `us-east-2b`)
  existe só para o ALB (que exige duas AZs). Não há spread multi-AZ dos pods.
- **Sem NAT/private subnets:** os nós ficam em subnet pública e usam o IGW para
  egress. Economiza ~US$ 32/mês de NAT, mas expõe os nós à internet (o SG
  restringe as portas de entrada). Produção pediria subnets privadas + NAT ou
  VPC endpoints.
- **Sem ASG:** as instâncias são `aws_instance` fixas. Se um nó morrer, ele não
  é recriado automaticamente; o master é ponto único de falha do control plane.
- **Sem RDS Multi-AZ:** o Postgres do laboratório é um PVC no k3s, não um banco
  gerenciado. Backup/HA de banco não fazem parte deste Terraform.
- **Agente de log no manifesto:** o Log Group e as permissões são criados pelo
  Terraform, mas o envio depende do DaemonSet Fluent Bit aplicado com
  `kubectl apply -k infra/kubernetes`. Sem o manifesto, o alarme de erros fica
  sem dados (`notBreaching`).
- **ALB opt-in e limitado:** cobre `identity-api`/`/health` na 30080, a SPA na
  30081 e o listener 8080 para o CloudFront da plataforma; não cobre WAF/Shield.
  Gera custo fixo.
- **NodePort desligado por padrão:** com `nodeport_enabled = false`, a faixa
  30000-32767 não é acessível pela internet; use SSH/port-forward ou o ALB.
- **Estado contém segredos:** token K3s e, se usado, o env-file de segredos
  ficam no state. Versioning + SSE + Public Access Block no bucket são
  obrigatórios; restrinja quem lê o bucket e o state.
- **SSM tier Standard:** limite de 4 KiB para o parâmetro de segredos. Acima
  disso seria necessário usar Secrets Manager ou dividir o env-file.
- **Sem SSM Session Manager:** o acesso é por SSH com key pair; a role não tem
  `ssm:StartSession`. Mantenha `ssh_cidr` restrito ao seu IP.
- **KMS AWS-managed:** usa `alias/aws/ssm` e `alias/aws/ebs`; não há CMK com
  rotação/grants customizados. KMS customer-managed é opcional e fora do
  default por custo.

## Diagnóstico

Se `terraform init` falhar com `403 Forbidden`/`AccessDenied` ou `ExpiredToken`,
as credenciais do profile `linx-dev` expiraram (a sessão do `aws login` dura 12
horas):

```bash
aws login --region us-east-2 --profile linx-dev
```

Se o erro citar `AccessDenied` em operações que antes funcionavam, verifique o
**spend limit** do projeto em AWS Settings > Billing.

IP público e SSH do master:

```bash
terraform -chdir=infra/terraform output master_public_ip
terraform -chdir=infra/terraform output -raw ssh_command
```

No master:

```bash
kubectl get nodes
kubectl -n linx get pods -o wide
kubectl -n linx get events --sort-by=.lastTimestamp | tail -20

# se o K3s não subiu no first boot (token SSM/IAM/cloud-init)
sudo cloud-init status --long
sudo tail -100 /var/log/cloud-init-output.log
```

Health do `identity-api` sem exposição externa:

```bash
kubectl -n linx port-forward svc/identity-api 8000:8000 &
curl -s http://localhost:8000/health   # {"status":"ok","db":true}
```

Sintomas comuns:

| Sintoma | Causa provável |
| --- | --- |
| `ImagePullBackOff` | Docker Hub inacessível ou tag `:dev` inexistente. |
| `CrashLoopBackOff` com variável obrigatória | Secret `linx-secrets` ausente/desatualizado; rode o sync do SSM. |
| `Pending` | Recursos insuficientes nos nós (`t3.small`). |
| Nó não registra no cluster | Token SSM inacessível (IAM/KMS), master ainda subindo ou SG 6443. |
| ALB 503 | Overlay `nodeport` não aplicado, health check `/health` (identity) ou `/` (frontend) falhando ou SG ALB → 30080/30081. |
| `aws ssm get-parameter` falha no nó | Instance profile ausente, parâmetro em outro nome ou propagação de IAM (aguarde e tente de novo). |

## Outputs

| Output | Conteúdo |
| --- | --- |
| `master_public_ip` | IP público do master. |
| `ssh_command` | Comando SSH pronto (usa `~/.ssh/<key_name>.pem`). |
| `worker_asg_name` | Nome do Auto Scaling Group dos workers. |
| `k3s_token` | Token do cluster (sensível). |
| `ssm_k3s_token_name` | Nome do parâmetro SSM do token. |
| `cloudwatch_log_group_name` | Nome do Log Group. |
| `sns_alerts_topic_arn` | ARN do tópico SNS de alarmes. |
| `alb_dns_name` | DNS do ALB (null com `enable_alb = false`). |
| `alb_https_enabled` | `true` se ALB + certificado ACM estão configurados. |
| `backup_bucket_name` | Bucket S3 dos dumps diários do PostgreSQL (`postgres-backup`). |
| `frontend_bucket_name` | Bucket S3 privado do site (null com `enable_alb = false`). |
| `frontend_cloudfront_url` | URL pública do site no CloudFront (null com `enable_alb = false`). |
| `frontend_cloudfront_distribution_id` | ID da distribuição (null com `enable_alb = false`). |
| `platform_cloudfront_url` | URL HTTPS da SPA da plataforma (null com `enable_alb = false`). |
| `platform_cloudfront_distribution_id` | ID da distribuição CloudFront da SPA (null com `enable_alb = false`). |
| `cognito_user_pool_id` | ID do User Pool (null com `enable_alb = false`). |
| `cognito_client_id` | Client ID público da Hosted UI (null com `enable_alb = false`). |
| `cognito_domain` | Domínio Cognito (null com `enable_alb = false`). |
| `cognito_hosted_ui_url` | Base HTTPS da Hosted UI (null com `enable_alb = false`). |
| `cognito_issuer` | Issuer OIDC para validar o `id_token` (null com `enable_alb = false`). |
| `cognito_callback_urls` | Callbacks registrados (`localhost:4321`, site e SPA; vazio com `enable_alb = false`). |
| `cognito_logout_urls` | Logout URLs registradas (vazio com `enable_alb = false`). |


## HA/DR (#454) — gate e evidências pendentes

- **ADR 0005 Proposto/BLOQUEADO:** não executar `terraform apply` de RDS/NAT/VPC/
  ASG antes de anexar à issue #454 a evidência de orçamento/spend limit,
  SCP/RCP, disponibilidade de classe/engine e quotas em `us-east-2`. Comandos
  em [`docs/devops/ha-dr-runbook.md`](../../docs/devops/ha-dr-runbook.md)
  secção 2.
- Depois do apply autorizado: guardar `terraform plan`/backup do state, rever
  substituições de subnets/instâncias, e validar com
  `scripts/ha-rds-evidence.sh`.
- EBS CSI: policy `linx-ebs-csi` criada e associada ao role dos nós; instalar
  o chart `aws-ebs-csi-driver` no cluster e aplicar
  `infra/kubernetes/base/storageclass-ebs-gp3.yaml` (ver runbook HA/DR).
- Outputs novos: `rds_endpoint`, `rds_address`, `rds_port`,
  `rds_db_subnet_group_name`, `private_subnet_ids`, `nat_gateway_id`,
  `worker_asg_name`, `ebs_csi_policy_arn`.
- Testes locais (sem credenciais AWS):
  `terraform fmt -check -recursive`, `terraform init -backend=false -input=false`,
  `terraform validate`, `terraform test -no-color` (mock provider).
