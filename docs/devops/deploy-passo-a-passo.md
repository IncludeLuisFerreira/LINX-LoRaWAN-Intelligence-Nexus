# Deploy passo a passo — infraestrutura + Kubernetes

Este guia sobe a infraestrutura AWS com Terraform e, em seguida, aplica os
manifests Kubernetes. **O Terraform não aplica os manifests**: ele cria VPC,
EC2/k3s, ALB, CloudFront, Cognito, IAM, CloudWatch e SSM. O namespace `linx`
é aplicado por `kubectl`.

## 0. Pré-requisitos

- `terraform` >= 1.6
- `aws` CLI autenticada no profile `linx-dev`
- `kubectl`
- chave SSH do cluster (`~/.ssh/vockey.pem` neste ambiente)
- `gh` autenticado (opcional, para disparar workflows de imagem)

```bash
aws login --region us-east-2 --profile linx-dev
aws sts get-caller-identity --profile linx-dev
```

## 1. Provisionar a AWS com Terraform

```bash
cd infra/terraform
# state por ambiente: use environments/prod.backend.hcl para prod
terraform init -backend-config=environments/dev.backend.hcl
terraform plan -out=tfplan
terraform apply tfplan
```

> O state antigo na chave raiz `terraform.tfstate` migra uma única vez com
> backup: veja `infra/terraform/README.md` (seção de migração para `env/dev`).
> O `plan` também pode ser disparado manualmente pelo workflow
> `terraform-ci.yml` (`workflow_dispatch` protegido por OIDC/Environment).

Guarde os outputs:

```bash
terraform output -raw master_public_ip
terraform output -raw ssh_command
terraform output -raw frontend_cloudfront_url
terraform output -raw platform_cloudfront_url
terraform output -raw alb_dns_name
```

Se `terraform init` falhar com `ExpiredToken`, renove a sessão:

```bash
aws login --region us-east-2 --profile linx-dev
```

## 2. Acessar o cluster

Abra um túnel para a API do k3s (o SG restringe a 6443 à VPC):

```bash
ssh -i ~/.ssh/vockey.pem -L 16443:127.0.0.1:6443 ubuntu@<MASTER_PUBLIC_IP>
```

Em outro terminal, confirme o contexto local (deve apontar para
`https://127.0.0.1:16443`):

```bash
kubectl config current-context
kubectl get nodes
```

Alternativa: rode os comandos `kubectl` direto no master via SSH, usando o
`/etc/rancher/k3s/k3s.yaml`.

## 3. Criar namespace e Secrets

```bash
kubectl apply -f infra/kubernetes/base/namespace.yaml
```

### 3.1 `linx-secrets`

```bash
cp infra/kubernetes/linx-secrets.example.env infra/kubernetes/linx-secrets.env
# editar:
#   DATABASE_URL  -> endpoint RDS (terraform output -raw rds_endpoint):5432
#                    (o StatefulSet postgres-0 foi removido em #454)
#   SERVICE_TOKEN
#   PROVISIONER_SERVICE_TOKEN
#   APP_SERVICE_TOKEN_PEPPER
#   RABBITMQ_*
#   CHIRPSTACK_API_TOKEN (deixe change-me; será criado no passo 6)

kubectl create secret generic linx-secrets -n linx \
  --from-env-file=infra/kubernetes/linx-secrets.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

### 3.2 Chave JWT do identity

```bash
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out jwt_private.pem
python -c 'from pathlib import Path; print(Path("jwt_private.pem").read_text().replace("\n", "\\n"))'
```

Crie `infra/kubernetes/linx-jwt-secret.env` com `JWT_PRIVATE_KEY=<valor uma linha>`
e aplique:

```bash
kubectl create secret generic linx-jwt-secret -n linx \
  --from-env-file=infra/kubernetes/linx-jwt-secret.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

### 3.3 Chave de criptografia do app_key

```bash
openssl rand -base64 32
cp infra/kubernetes/linx-app-key-secret.example.env infra/kubernetes/linx-app-key-secret.env
# editar APP_KEY_ENCRYPTION_KEY

kubectl create secret generic linx-app-key-secret -n linx \
  --from-env-file=infra/kubernetes/linx-app-key-secret.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

### 3.4 `linx-control-secrets`

```bash
openssl pkey -in jwt_private.pem -pubout -out jwt_public.pem
cp infra/kubernetes/linx-control-secrets.example.env \
  infra/kubernetes/linx-control-secrets.env
# preencher JWT_PUBLIC_KEY (uma linha com \n) e AGENT_REPORT_TOKEN (openssl rand -hex 32)

kubectl create secret generic linx-control-secrets -n linx \
  --from-env-file=infra/kubernetes/linx-control-secrets.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

### 3.5 `chirpstack-secrets` e `chirpstack-tls`

```bash
cp infra/kubernetes/chirpstack-secrets.example.env \
  infra/kubernetes/chirpstack-secrets.env
# preencher CHIRPSTACK_POSTGRES_DSN (endpoint RDS) e CHIRPSTACK_API_SECRET

kubectl create secret generic chirpstack-secrets -n linx \
  --from-env-file=infra/kubernetes/chirpstack-secrets.env \
  --dry-run=client -o yaml | kubectl apply -f -

openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.crt \
  -days 3650 -subj "/CN=linx-chirpstack-ca"
openssl req -newkey rsa:2048 -nodes -keyout server.key -out server.csr \
  -subj "/CN=chirpstack.linx.svc.cluster.local"
printf 'subjectAltName=DNS:chirpstack.linx.svc.cluster.local,IP:127.0.0.1\nextendedKeyUsage=serverAuth\n' > ext.cnf
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -out server.crt -days 825 -extfile ext.cnf
cat server.crt server.key > tls.pem

kubectl create secret generic chirpstack-tls -n linx \
  --from-file=ca.crt=ca.crt --from-file=tls.pem=tls.pem \
  --dry-run=client -o yaml | kubectl apply -f -
```

## 4. Publicar as imagens

As imagens são publicadas pelo GitHub Actions. No merge para `develop`, os
workflows publicam a tag `dev`; para produção, `main` publica `latest`.

Workflows relevantes:

- `.github/workflows/publish-identity-api-image.yml`
- `.github/workflows/publish-control-api.yml`
- `.github/workflows/publish-jobs-worker-image.yml`
- `.github/workflows/publish-jobs-status-worker-image.yml`
- `.github/workflows/publish-docker-provisioner-image.yml`
- `.github/workflows/publish-frontend-image.yml`
- `.github/workflows/publish-tenant-app-image.yml`

Para disparar manualmente:

```bash
gh workflow run publish-control-api.yml --ref develop
gh workflow run publish-docker-provisioner-image.yml --ref develop
```

Confira:

```bash
docker manifest inspect includeluisferreira/control-api:dev
docker manifest inspect includeluisferreira/docker-provisioner:dev
```

## 5. Aplicar os manifests

Com o túnel aberto e os Secrets criados:

```bash
kubectl apply -k infra/kubernetes/overlays/nodeport
```

O overlay `nodeport` expõe:

| Serviço | NodePort | Uso |
| --- | --- | --- |
| `api-gateway` | 30080 | ALB → `/api/*` (identity + control) |
| `frontend` | 30081 | ALB → SPA |

Acompanhe:

```bash
kubectl -n linx get pods -o wide
kubectl -n linx rollout status deployment/identity-api
kubectl -n linx rollout status deployment/control-api
kubectl -n linx rollout status deployment/chirpstack
kubectl -n linx rollout status deployment/docker-provisioner
kubectl -n linx rollout status deployment/jobs-worker
kubectl -n linx rollout status deployment/jobs-status-worker
```

## 6. Criar a API key do ChirpStack

Após o `chirpstack` ficar Ready:

```bash
kubectl -n linx exec deploy/chirpstack -c chirpstack -- \
  chirpstack --config /etc/chirpstack create-api-key --name linx-core
```

Copie **apenas o valor depois de `token: `** (sem o prefixo; colocar o
prefixo faz o gRPC responder `Base64 error: Invalid symbol 58`) e atualize
`CHIRPSTACK_API_TOKEN` em `infra/kubernetes/linx-secrets.env`:

```bash
kubectl -n linx create secret generic linx-secrets \
  --from-env-file=infra/kubernetes/linx-secrets.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n linx rollout restart deployment/identity-api deployment/control-api
```

## 7. Validar o fluxo

```bash
kubectl -n linx get pods
kubectl -n linx get svc
```

Testes manuais:

1. Acesse o site/platform CloudFront.
2. Faça login com Cognito.
3. Crie uma aplicação.
4. Confira o job e o container do tenant:

```bash
kubectl -n linx run psql-client --rm -i --restart=Never \
  --image=postgres:16-alpine --labels=app=postgres-backup \
  -- psql "$DATABASE_URL" \
  -c "select type,status,attempts,error from jobs order by created_at desc limit 5"
kubectl -n linx exec deploy/docker-provisioner -c dind -- docker ps -a
```

O job deve terminar `succeeded` e o container `linx-app-<id>` deve ficar
`healthy`.

## 8. Troubleshooting rápido

| Sintoma | Causa provável |
| --- | --- |
| `ImagePullBackOff` | tag `dev` ainda não publicada; rode o workflow ou use `sha-<commit>` |
| `control-api` em `CreateContainerConfigError` | falta `linx-control-secrets` |
| `chirpstack` em `CreateContainerConfigError` | faltam `chirpstack-secrets` ou `chirpstack-tls` |
| `connection refused` para `postgres` | `DATABASE_URL` ainda aponta para o Postgres in-cluster removido (#454); use o endpoint RDS (`rds_endpoint`) |
| `chirpstack.tenant_create_failed` | `CHIRPSTACK_HOST`/CA errados ou API key inválida |
| job preso em `pending` | `jobs-status-worker` com 0 réplicas ou RabbitMQ fora |
| container do tenant não sobe | DinD/provisioner fora ou imagem do tenant não puxada |
| 404 em `/api/v1/tenant/{id}/applications` | `api-gateway`/`control-api` não aplicados |

## 9. Reset local

```bash
kubectl delete -k infra/kubernetes/overlays/nodeport
```

Isso remove os workloads do namespace `linx`. Não remove VPC/EC2/ALB do
Terraform.
