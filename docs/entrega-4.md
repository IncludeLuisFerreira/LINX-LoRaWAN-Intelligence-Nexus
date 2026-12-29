# Entrega 4 — Tolerância a Falhas e Segurança

> **Status real desta entrega:** implementado, **aplicado na AWS** e validado
> em 2026-12-06 na conta do profile `linx-dev` (`us-east-2`). IAM, SSM, EBS,
> CloudWatch, K3s, workloads base e Fluent Bit estavam no ar nessa data. ALB e
> mTLS são opt-in e **não foram ativados**. Evidências da execução real na
> seção 8.
>
> **Nota de estado (2026-12-06, pós-#345):** a conta foi limpa depois da
> entrega; não há mais bucket de state, EC2, Log Group, alarmes ou dashboards
> provisionados. O conteúdo abaixo é histórico; para o estado atual de
> observabilidade, veja [`docs/devops/cloudwatch.md`](devops/cloudwatch.md).
>
> - **Issue:** [#339](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/339)
> - **Branch:** `feat/339-entrega-4`
> - **Commits:** `523a397` (RBAC/resiliência), `de3444c` (Terraform
>   IAM/SSM/CloudWatch/ALB/mTLS), `62a7c40` (logs JSON/Fluent Bit/CloudWatch)
> - **Região prevista:** `us-east-2`
> - **Profile previsto:** `linx-dev`

## 1. Resumo executivo

A Entrega 4 cobre duas frentes:

1. **Tolerância a falhas:** probes de readiness/liveness, réplicas, eleição de
   líder com `Lease`, retry com backoff e circuit breaker no cliente gRPC,
   retry no frontend, DLQ/retry de mensagens, limites de recursos e recuperação
   de pods pelo Kubernetes.
2. **Segurança e observabilidade:** RBAC por tenant com 403 cross-tenant,
   claim `permissions` no JWT, `X-Service-Token`, IAM de menor privilégio,
   segredos no SSM, EBS/K3s secrets criptografados, IMDSv2, TLS na borda do
   frontend (Compose), mTLS gRPC opt-in, logs JSON com `request_id`/redaction,
   Fluent Bit, CloudWatch Logs, filtro de erro, alarmes e SNS.

**Legenda de status usada neste documento:**

| Status | Significado |
| --- | --- |
| ✅ Implementado e validado localmente | Código/manifesto pronto e coberto por testes/comandos locais. |
| 🟡 Preparado — requer apply | Código/Terraform/manifesto pronto, mas só existe de fato depois de `terraform apply`/cluster. |
| 🟠 Parcial | Entregue com escopo reduzido; o restante está documentado como próximo passo. |
| ⛔ Fora do escopo | Não faz parte da Entrega 4; candidato à Entrega 5. |

> **Mensagem para a banca:** IAM/SSM/CloudWatch/Fluent Bit foram aplicados e
> validados na AWS em 2026-12-06 (seção 8). Os itens restantes 🟡 são opt-in
> conscientes: ALB (custo) e mTLS (quebra clientes sem certificado). Não
> confunda “preparado” com “aplicado”.

## 2. Arquitetura AWS atual (após `terraform apply`)

### 2.1 Topologia

- **VPC** `10.0.0.0/16` com **duas subnets públicas**: `10.0.1.0/24`
  (primeira AZ disponível; ex. `us-east-2a`) e `10.0.2.0/24` (segunda AZ; ex.
  `us-east-2b`). As AZs são derivadas de `data.aws_availability_zones` conforme
  `aws_region`. A subnet B existe para o ALB, que exige duas AZs; **os workloads
  rodam apenas na primeira AZ**.
- **1 master K3s** (`t3.small`) e **N workers** (`node_count`, default 2,
  `t3.small`), Ubuntu 22.04, IP público, sem ASG.
- **IAM instance profile** `linx-k3s-node` compartilhado por master e workers.
  Sem access keys estáticas.
- **SSM Parameter Store:**
  - `/linx/k3s/token` — `SecureString` gerado por `random_password`;
  - `/linx/app-secrets` — `SecureString` opcional em formato env-file
    (`KEY=value`), usado para sincronizar o Secret `linx-secrets`.
- **EBS:** volume root `gp3` de 20 GiB **criptografado** (chave AWS-managed
  `alias/aws/ebs`).
- **IMDSv2 obrigatório** (`http_tokens = "required"`, hop limit 2).
- **K3s server** sobe com `--secrets-encryption`, criptografando Secrets do
  Kubernetes em repouso no etcd.
- **CloudWatch:** Log Group `/linx/dev/k3s/containers`, retenção configurável
  (default 7 dias), métricas `LINX/Application/LogErrors` e
  `LogErrorsByService`, três dashboards por domínio, quatro consultas Logs
  Insights salvas e alarmes de CPU/status/erros; com ALB, 5XX/unhealthy hosts.
- **SNS:** tópico `linx-<environment>-alerts`, com subscription de e-mail
  opcional (só entrega após confirmação).
- **ALB opt-in** (`enable_alb = true`): target group `instance` na porta 30080,
  health check `GET /health`, master e workers registrados como targets, HTTP
  80 e HTTPS 443 opcional via ACM. Cobre **apenas** o `identity-api`.
- **Fluent Bit** como DaemonSet no namespace `linx`, rodando também no master,
  lendo `/var/log/containers/*.log` e enviando ao CloudWatch com credenciais do
  instance profile via IMDSv2.
- **Kubernetes Secrets:** `linx-secrets` (segredos compartilhados),
  `linx-jwt-secret` (chave RSA do `identity-api`) e `linx-app-key-secret`
  (chave AES-256-GCM do `app_key`).
- **mTLS gRPC opt-in** no `agent-bridge` pelo overlay
  `infra/kubernetes/overlays/mtls`; o default continua texto claro.

### 2.2 Componentes e arquivos

| Componente | Configuração | Arquivo principal |
| --- | --- | --- |
| VPC/subnets/IGW/SG | 2 subnets públicas, SSH só do `ssh_cidr`, 6443 restrito à VPC, NodePort opt-in | `infra/terraform/main.tf` |
| EC2/K3s | 1 master + N workers, user-data via template, token buscado no SSM | `infra/terraform/templates/k3s-master.sh.tftpl`, `k3s-worker.sh.tftpl` |
| IAM | Role inline `linx-k3s-node` com Logs/Metrics, leitura de SSM e `kms:Decrypt` | `infra/terraform/main.tf` |
| SSM | Token do K3s e segredos opcionais da app | `infra/terraform/main.tf` |
| CloudWatch/SNS | Log Group, filtro de erro, alarmes, subscription opcional | `infra/terraform/main.tf` |
| ALB | Opt-in, target group 30080, health `/health`, HTTP/HTTPS | `infra/terraform/main.tf` |
| Manifests base | Namespace, ConfigMap, Secrets, Deployments, StatefulSet, services | `infra/kubernetes/base/*.yaml` |
| Fluent Bit | DaemonSet e ConfigMap | `infra/kubernetes/base/fluent-bit.yaml` |
| mTLS | Overlay opt-in do `agent-bridge` | `infra/kubernetes/overlays/mtls/kustomization.yaml` |
| Sync de segredos | SSM → Secret `linx-secrets` | `infra/scripts/sync-linx-secrets-from-ssm.sh` |
| Secret mTLS | Certificados → Secret `linx-grpc-tls` | `infra/scripts/create-grpc-tls-secret.sh` |
| Logs JSON | Formatter, redaction, request id | `linx_core/shared/src/linx_shared/logging.py` |
| RBAC | Membership e 403 cross-tenant | `linx_core/services/identity_api/src/identity_api/authorization.py` |
| Membership API | Criação/listagem/remoção de vínculos | `linx_core/services/identity_api/src/identity_api/routes/membership.py` |
| Resiliência gRPC | Retry, circuit breaker, mTLS cliente | `middleware/services/client_agent/src/agent/grpc_client.py` |
| Retry frontend | Axios para métodos idempotentes | `client/frontend/src/services/api.ts` |
| Reconnect WebSocket | Backoff exponencial | `client/frontend/src/hooks/useTelemetrySocket.ts` |

### 2.3 O que NÃO está incluído

- EKS (o cluster é K3s em EC2).
- Auto Scaling Group (ASG); instâncias são fixas.
- RDS Multi-AZ / banco gerenciado; o Postgres é StatefulSet no K3s.
- Amazon MQ ou Redis em HA; RabbitMQ e Redis são singletons de laboratório.
- NAT Gateway/subnets privadas; os nós ficam em subnet pública com IGW.
- WAF, Shield Advanced ou ingress controller.
- Frontend rodando no Kubernetes.
- ALB cobrindo frontend ou gRPC (`agent-bridge`).
- Backup/DR automatizado (pg_dump para S3, restore testado, failover).
- Métricas Prometheus/Grafana e dashboards.
- HPA, PodDisruptionBudget, NetworkPolicy e spread multi-AZ dos pods.

## 3. Matriz requisito → implementação → como testar/evidência

### 3.1 Tolerância a falhas

| Requisito | Implementação | Como testar/evidência |
| --- | --- | --- |
| Health checks/probes | `identity-api`: readiness `GET /health` (200/503 conforme DB) e liveness `tcpSocket` na 8000. `agent-bridge`: `tcpSocket` 50051. Workers: readiness executando `health.check()` (Postgres + RabbitMQ) e liveness apenas processo (`os.kill(1, 0)`), para não reiniciar em cascata quando a dependência cai. Postgres: `pg_isready`. Redis/Rabbit: `ping`/`rabbitmq-diagnostics`. | `kubectl -n linx describe pod <pod>` (seção 5.4); `kubectl -n linx get endpoints identity-api`; `linx_core/services/jobs_worker/tests/test_health.py`. |
| Réplicas | `identity-api` 2, `agent-bridge` 2, `jobs-worker` 3, `jobs-status-worker` 2; Postgres primary + replica. | `kubectl -n linx get deploy,statefulset`; testes de recuperação em 5.4. |
| Leader election | `jobs_worker` disputa o `Lease` `jobs-worker` (`coordination.k8s.io/v1`); só a líder executa `outbox-relay` e `job-reaper`. Lease de 15s, retry a cada 2s, RBAC mínimo `get/create/update`. | `linx_core/shared/tests/test_leader_election.py`; `kubectl -n linx get lease jobs-worker -w` e demo 5.4. |
| Retry/backoff gRPC | `SaasGrpcClient` retenta apenas códigos transitórios (`UNAVAILABLE`, `DEADLINE_EXCEEDED`, `RESOURCE_EXHAUSTED`, `ABORTED`) com backoff exponencial e *full jitter* (default 3 tentativas, base 0,5s, teto 8s). Erros definitivos (`UNAUTHENTICATED`, `PERMISSION_DENIED`, `INVALID_ARGUMENT`, `NOT_FOUND`) falham na primeira tentativa. | `middleware/services/client_agent/tests/test_grpc_client.py`; logs `gRPC GetAppConfig transitório...` na demo. |
| Circuit breaker | Implementação própria thread-safe `CLOSED/OPEN/HALF_OPEN` (default: 5 falhas consecutivas, recuperação 30s). Erros definitivos não contam para o threshold. | `test_circuit_breaker_opens_after_threshold_and_fails_fast`, `test_half_open_closes_after_successful_trial`; demo 5.4. |
| Retry frontend | Axios retenta somente métodos idempotentes (`GET`, `HEAD`, `OPTIONS`) em erro de rede/5xx, 2 retries com 1s/2s. `POST/PUT/PATCH/DELETE` **não** são retentados. | `client/frontend/src/services/api.test.ts`; simule indisponibilidade/5xx do `identity-api` e observe as retentativas no console. |
| Reconnect WebSocket | Backoff exponencial 1s→30s, timeout de conexão de 5s, fallback REST enquanto `offline`. | `client/frontend/src/hooks/useTelemetrySocket.test.tsx`. |
| DLQ | `telemetry_consumer` publica payload inválido/falha definitiva na DLQ por tenant e só dá `ack` após confirmação. `jobs_worker`/`jobs_status_worker` usam DLX/DLQ e `job-reaper` recupera jobs com lease expirado. | Testes de mensageria existentes; logs `dead-lettering message after ...`; demo pode inspecionar filas no RabbitMQ. |
| Limites/recursos | Todos os containers têm `requests`/`limits` de CPU e memória. | `kubectl -n linx describe pod <pod>` (seção Resources); `kubectl top` não é evidência obrigatória (sem metrics-server). |
| Recuperação de pod | Deployments/StatefulSet recriam pods; readiness tira o pod dos endpoints; liveness não depende de banco/Rabbit. | Demo 5.4: deletar pod e acompanhar `Running`/`Ready`. |

### 3.2 Segurança

| Requisito | Implementação | Como testar/evidência |
| --- | --- | --- |
| JWT/OAuth2/Argon2id | JWT RS256 com `iss`/`aud`; access token em memória, refresh em cookie `httpOnly`; login JSON (`POST /api/v1/auth/login`) e OAuth2 password form (`POST /api/v1/auth/token`); senhas com Argon2id e rehash no login; rate limit de login. | Testes `linx_core/services/identity_api/tests/test_auth.py` e `test_security.py`; demo 5.5. |
| RBAC/membership cross-tenant | `ensure_tenant_access`: admin global acessa tudo; membro só acessa tenant com vínculo; escrita de tenant exige `is_admin` do vínculo, e devices também aceitam `is_device_admin` (`device_write=True`); sem vínculo → **403** `Tenant access denied`. Token de serviço interno (`principal is None`) mantém bypass. | `linx_core/services/identity_api/tests/test_tenant_rbac.py`; demo 5.5. |
| Claim `permissions` | Access token carrega `permissions`: admin global recebe o conjunto administrativo; membro recebe `tenant:<id>:read`, `tenant:<id>:admin` (se admin do tenant), `device:<id>:create` (se device admin). `device:read` é claim de UI para membros; a autorização real de devices continua por tenant no backend. | `test_security.py::test_access_token_member_permissions_come_from_memberships`; demo 5.5. |
| `X-Service-Token` | `identity_api` aceita `X-Service-Token` em chamadas internas; `agent-bridge` exige `AGENT_SERVICE_TOKEN` no metadata gRPC; `/health` do `client_agent` exige o token. Falha fechada quando o token não está configurado (503). | `linx_core/services/agent_bridge/tests/test_auth.py`, `middleware/services/client_agent/tests/test_auth.py`; demo 5.5. |
| IAM least privilege | Role `linx-k3s-node` só com Logs/Metrics (`logs:DescribeLogGroups` e `cloudwatch:PutMetricData` ficam em `*` porque a API não tem recurso por grupo), leitura dos parâmetros SSM do projeto e `kms:Decrypt` na `alias/aws/ssm`. Sem chaves estáticas. | `aws iam list-role-policies --role-name linx-k3s-node`; `aws iam get-instance-profile`; demo 5.5. |
| SSM | Token do K3s e segredos da app em `SecureString`; sync para K8s sem imprimir valores. | `aws ssm describe-parameters`; `infra/scripts/sync-linx-secrets-from-ssm.sh`; demo 5.2/5.5. |
| EBS/KMS/Secrets encryption | Root EBS gp3 criptografado (`alias/aws/ebs`); SSM com `alias/aws/ssm`; K3s com `--secrets-encryption`. | Demo 5.5: `describe-volumes`, `k3s secrets-encrypt status`. |
| TLS frontend (Compose) | Borda nginx `frontend-tls` com TLS 1.3, redirect 80→443, HSTS e headers de segurança. **Não está no K8s.** | `client/docker-compose.yml`, `client/frontend/nginx-tls.conf`, `client/frontend/scripts/check-nginx-tls.sh`. |
| mTLS gRPC (overlay opt-in) | `agent-bridge` recebe `GRPC_CERT_CHAIN_PATH`, `GRPC_PRIVATE_KEY_PATH`, `GRPC_CA_CERT_PATH`; `client_agent` usa `GRPC_CA_CERT_PATH`, `GRPC_CLIENT_CERT_PATH`, `GRPC_CLIENT_KEY_PATH`. Ativar quebra cliente sem certificado. | `infra/kubernetes/overlays/mtls/kustomization.yaml`; demo 5.4. |
| SG hardening | SSH só do `ssh_cidr` (validação rejeita `0.0.0.0/0`/`::/0`), 6443 só da VPC, NodePort desligado por default, SG do ALB separado. Egress total é trade-off consciente. | `terraform validate`; `aws ec2 describe-security-groups`; demo 5.5. |
| IMDSv2 | `http_tokens = "required"`, hop limit 2 no master e workers. | Demo 5.5: `curl` sem token → 401; com token → role `linx-k3s-node`. |
| K3s secrets encryption | Server instalado com `--secrets-encryption`; segredos antigos precisam ser reescritos para criptografar. | Demo 5.5: `systemctl cat k3s`, `sudo k3s secrets-encrypt status`. |

### 3.3 Logs e monitoramento

| Requisito | Implementação | Como testar/evidência |
| --- | --- | --- |
| JSON logs com `request_id` | `linx_shared.logging` emite `timestamp`, `level`, `service`, `environment`, `logger`, `message`, `request_id`, `exception`/`trace_id`/`event`/`duration_ms` quando aplicável. `RequestIdMiddleware` lê/gera `X-Request-ID` e devolve o header. `LOG_FORMAT=json` no ConfigMap. | `linx_core/shared/tests/test_logging.py`; `kubectl -n linx logs deploy/identity-api` deve mostrar uma linha JSON por evento. |
| Redaction | `RedactionFilter` mascara `Authorization: Bearer`, `X-Service-Token`, `token=`, `password=`, `secret=`, `api_key=`, `apikey=` e `ticket=`. | Testes de redaction em `test_logging.py`; demo gera log com token e confere `***`. |
| Fluent Bit | DaemonSet em todos os nós, parser CRI + parser JSON, output `cloudwatch_logs`, `auto_create_group false`, credenciais do instance profile via IMDSv2, sem token de ServiceAccount. | `kubectl -n linx get ds fluent-bit`; `kubectl -n linx logs ds/fluent-bit`; demo 5.6. |
| CloudWatch Logs | Log Group `/linx/dev/k3s/containers`, streams `<nó>-...`, retenção `log_retention_days`. | `aws logs tail /linx/dev/k3s/containers --follow --region us-east-2`; demo 5.6. |
| Filtro de erro | `{ $.level = "ERROR" || $.level = "CRITICAL" }` → métrica `LINX/Application/LogErrors`; alarme `linx-dev-logs-errors-total` em `>= 5` por 5 min, `notBreaching` sem dados. | `aws logs describe-metric-filters`; `aws cloudwatch describe-alarms`; demo 5.6. |
| Alarmes CPU/status/ALB | `cpu-control-plane-high`, `cpu-worker-N-high`, `status-control-plane-failed`, `status-worker-N-failed`, `alb-5xx-target`, `alb-identity-api-unhealthy` (estes dois só com `enable_alb`). | `aws cloudwatch describe-alarms --alarm-name-prefix linx-dev-`; demo 5.6. |
| Dashboards | `linx-dev-dashboard-overview`, `-application`, `-infrastructure`, com consultas Logs Insights salvas. | `terraform -chdir=infra/terraform output cloudwatch_dashboard_urls`; console do CloudWatch; demo 5.6. |
| SNS | Todos os alarmes publicam em `linx-<environment>-alerts`; e-mail opcional com confirmação. | `aws sns list-subscriptions-by-topic`; demo 5.6. |

### 3.4 Documentação e evidências

- Este documento (`docs/entrega-4.md`) consolida status, matriz, roteiro,
  limitações e checklist.
- `docs/devops/cloudwatch.md` detalha coleta, consultas, alarmes e
  troubleshooting.
- `infra/terraform/README.md` cobre bootstrap do state, apply/destroy, SSM,
  IMDSv2, EBS, K3s secrets encryption e ALB.
- `infra/kubernetes/README.md` cobre namespace, Secrets, probes, leader
  election, Fluent Bit e mTLS.
- Testes locais listados na seção 8.

## 4. Pré-requisitos para a demonstração de segunda-feira

1. **AWS:** `aws login --region us-east-2 --profile linx-dev` e
   `export AWS_PROFILE=linx-dev`. Confirme a região selecionada em
   **AWS Settings → View all projects → Overview → Additional Info → Region**.
   Se a conta for a nova experiência AWS, a região é fixa por projeto.
2. **Permissões IAM:** a identidade usada precisa criar VPC, subnets, IGW, SG,
   EC2, IAM role/instance profile, SSM Parameter, CloudWatch Logs/métricas,
   SNS e (se optar) ALB/ACM.
3. **Key pair EC2** existente na região (`key_name` no `terraform.tfvars`).
4. **Ferramentas locais:** Terraform >= 1.10, AWS CLI v2, `kubectl` (para
   renderizar/validar; o acesso ao cluster é via SSH no master), `jq`
   (opcional, para os exemplos), `grpcurl` (mTLS) e `openssl`.
5. **Domínio/ACM (opcional):** só para HTTPS no ALB. Sem certificado, o ALB
   fica em HTTP 80 ou use `kubectl port-forward` (recomendado para a demo).
6. **Custo:** master + 2 workers `t3.small` custam na ordem de **US$ 45/mês**
   on-demand (3 × ~US$ 0,02/h), mais EBS 20 GiB por nó; o ALB adiciona
   ~US$ 16/mês + LCU. Confirme na calculadora da AWS. Se houver **spend
   limit**, ele pode pausar o projeto ao ser atingido.
7. **Dados:** em um cluster existente criado pela versão anterior, o apply
   desta versão **recria master e workers** (mudança de `user_data`, instance
   profile e root volume). Isso apaga PVCs `local-path` (incluindo o Postgres
   do laboratório) e `emptyDir`. Faça backup/export do que importa ou trate o
   ambiente como descartável.

> **Aviso:** não rode `terraform apply` em cima de um cluster com dados que
> você não pode perder. Leia o plano antes e confirme a linha
> `must be replaced` para `aws_instance.master`/`aws_instance.worker`.

## 5. Roteiro de demonstração

### 5.1 Aplicar o Terraform

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
# edite key_name e ssh_cidr (seu IP /32); mantenha enable_alb=false para a demo
terraform init
terraform plan -var-file=terraform.tfvars
terraform apply -var-file=terraform.tfvars
```

> Se o bucket `linx-k3s-tfstate` ainda não existir, faça o bootstrap único
> descrito em `infra/terraform/README.md` antes do `terraform init`. O state é
> remoto e compartilhado: não rode dois applies ao mesmo tempo.

Saídas úteis:

```bash
terraform output master_public_ip
terraform output -raw ssh_command
terraform output worker_asg_name
terraform output cloudwatch_log_group_name
terraform output sns_alerts_topic_arn
```

Volte para a raiz do repositório antes dos próximos passos:

```bash
cd ../..
```

Entre no master:

```bash
ssh -i ~/.ssh/<key_name>.pem ubuntu@<master_public_ip>
kubectl get nodes
```

> O `kubectl` roda no master porque a porta 6443 é restrita à VPC.

### 5.2 Popular segredos e aplicar os manifests

**Opção A — recomendada para a demo:** popular o SSM manualmente e sincronizar.

```bash
# Na sua máquina (não versione este arquivo)
cp infra/kubernetes/linx-secrets.example.env /tmp/linx-secrets.env
# edite os valores reais; DATABASE_URL aponta para o endpoint RDS (#454)...
aws ssm put-parameter \
  --name /linx/app-secrets \
  --type SecureString \
  --value "file:///tmp/linx-secrets.env" \
  --overwrite \
  --region us-east-2
rm -f /tmp/linx-secrets.env
```

No master, na raiz do repositório (se não estiver clonado, copie ao menos
`infra/scripts/` e `infra/kubernetes/`):

```bash
kubectl apply -f infra/kubernetes/base/namespace.yaml
bash infra/scripts/sync-linx-secrets-from-ssm.sh
```

Crie também os Secrets dedicados (JWT e chave do `app_key`), conforme
`infra/kubernetes/README.md`. Copie os examples para arquivos `.env` locais,
preencha os valores e **não versione**:

```bash
cp infra/kubernetes/linx-jwt-secret.example.env \
  infra/kubernetes/linx-jwt-secret.env
cp infra/kubernetes/linx-app-key-secret.example.env \
  infra/kubernetes/linx-app-key-secret.env
# edite os dois arquivos; veja os comandos de geração no README

kubectl -n linx create secret generic linx-jwt-secret \
  --from-env-file=infra/kubernetes/linx-jwt-secret.env \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n linx create secret generic linx-app-key-secret \
  --from-env-file=infra/kubernetes/linx-app-key-secret.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

Aplique os manifests e acompanhe:

```bash
kubectl apply -k infra/kubernetes
kubectl -n linx rollout status deployment/identity-api
kubectl -n linx rollout status deployment/agent-bridge
kubectl -n linx rollout status deployment/jobs-worker
kubectl -n linx rollout status deployment/jobs-status-worker
kubectl -n linx rollout status statefulset/postgres
kubectl -n linx rollout status daemonset/fluent-bit
kubectl -n linx get pods -o wide
```

Confira probes e recursos:

```bash
kubectl -n linx describe pod -l app=identity-api | \
  grep -A8 -E 'Readiness|Liveness|Limits|Requests'
kubectl -n linx get endpoints identity-api
```

> Se as imagens `:dev` não estiverem publicadas/acessíveis, os pods ficam em
> `ImagePullBackOff`. Use as tags `sha-*`/digest publicadas pelo CI ou o
> fallback offline descrito em `infra/kubernetes/README.md`.

### 5.3 Expor a API

**Opção segura/recomendada (sem NodePort):**

```bash
# No master, em um terminal dedicado (mantenha aberto)
kubectl -n linx port-forward svc/identity-api 8000:8000

# Na sua máquina, em outro terminal (mantenha aberto)
ssh -i ~/.ssh/<key_name>.pem -L 8000:localhost:8000 ubuntu@<master_public_ip>
# a API fica em http://localhost:8000
```

**Opção ALB opt-in (custa dinheiro e expõe a API):**

```bash
# No master
kubectl apply -k infra/kubernetes/overlays/nodeport

# Na sua máquina, com enable_alb=true e, se quiser HTTPS, alb_certificate_arn
terraform -chdir=infra/terraform apply -var-file=terraform.tfvars
terraform -chdir=infra/terraform output -raw alb_dns_name
curl -i "http://<alb_dns_name>/health"
```

Trade-off: o port-forward é temporário, autenticado pelo seu SSH e não exige
abrir porta pública; o ALB é durável, mas custa por hora/LCU, cobre **somente**
`identity-api` e exige o overlay NodePort. Nunca ligue `nodeport_enabled=true`
com `ssh_cidr` amplo.

### 5.4 Testes de falha ao vivo

#### a) Deletar um pod do `identity-api`

```bash
kubectl -n linx get pods -l app=identity-api
POD=$(kubectl -n linx get pods -l app=identity-api -o jsonpath='{.items[0].metadata.name}')
kubectl -n linx delete pod "$POD"
kubectl -n linx get pods -l app=identity-api -w
```

Esperado: o Deployment recria o pod; ele só entra em `Ready` depois do
`readinessProbe` (`GET /health`). O Service continua atendendo pela outra
réplica.

#### b) Failover do líder `jobs-worker`

```bash
kubectl -n linx get lease jobs-worker -o jsonpath='{.spec.holderIdentity}{"\n"}'
HOLDER=$(kubectl -n linx get lease jobs-worker -o jsonpath='{.spec.holderIdentity}')
kubectl -n linx delete pod "$HOLDER"
kubectl -n linx get lease jobs-worker -w
```

Esperado: outro pod assume o Lease em **~10–15s** (lease de 15s + retry de
2s). Em shutdown gracioso o Lease é liberado e o failover pode ser mais rápido.
Confirme também os logs `leader election: acquired`.

#### c) Derrubar o RabbitMQ

```bash
kubectl -n linx scale deployment/rabbitmq --replicas=0
kubectl -n linx get pods -l app=jobs-worker
kubectl -n linx get pods -l app=jobs-worker -o jsonpath='{range .items[*]}{.metadata.name}{" ready="}{.status.containerStatuses[0].ready}{"\n"}{end}'
```

Esperado: os pods continuam `Running` (liveness não depende do RabbitMQ), mas
ficam `Ready=false`, pois o readiness executa `health.check()` (Postgres +
Rabbit). Não há restart em cascata. Restaure:

```bash
kubectl -n linx scale deployment/rabbitmq --replicas=1
kubectl -n linx rollout status deployment/rabbitmq
```

#### d) Derrubar o `agent-bridge` e observar o `client_agent`

O `client_agent` roda fora do cluster (ambiente do tenant/Compose). Suba-o
conforme `middleware/README.md`, com `SAAS_GRPC_HOST` apontando para o
`agent-bridge` via túnel/port-forward, e acompanhe os logs:

```bash
# No master
kubectl -n linx scale deployment/agent-bridge --replicas=0
# Na máquina do client_agent, observe os logs:
# gRPC GetAppConfig transitório... / Circuit breaker CLOSED -> OPEN
```

Esperado: após 5 falhas transitórias, o circuit breaker abre e as chamadas
falham rápido com `CircuitBreakerOpenError`; após 30s ele vai para `HALF_OPEN`
e fecha com uma chamada de teste bem-sucedida. Restaure:

```bash
kubectl -n linx scale deployment/agent-bridge --replicas=2
kubectl -n linx rollout status deployment/agent-bridge
```

#### e) `/health` 200 e 503 sem derrubar liveness

```bash
curl -i http://localhost:8000/health          # 200 {"status":"ok","db":true}
kubectl -n linx scale statefulset/postgres --replicas=0
sleep 15
curl -i http://localhost:8000/health          # 503 {"status":"degraded","db":false}
kubectl -n linx get pods -l app=identity-api  # pods seguem Running (liveness TCP)
kubectl -n linx get endpoints identity-api    # endpoints vazios/parciais
kubectl -n linx scale statefulset/postgres --replicas=2
kubectl -n linx rollout status statefulset/postgres
```

> O liveness do `identity-api` é `tcpSocket`, não `GET /health`: uma queda de
> banco remove o pod dos endpoints, mas não reinicia todos os pods em loop.

#### f) mTLS opt-in (com e sem certificado cliente)

```bash
# Na raiz do repo, na máquina com kubectl
bash scripts/gen-grpc-certs.sh
bash infra/scripts/create-grpc-tls-secret.sh
kubectl apply -k infra/kubernetes/overlays/mtls
kubectl -n linx rollout status deployment/agent-bridge
```

Em um terminal dedicado (na máquina com `kubectl`):

```bash
kubectl -n linx port-forward svc/agent-bridge 50051:50051
```

Com certificado cliente (deve listar o serviço):

```bash
grpcurl -cacert certs/grpc/ca/ca.crt \
  -cert certs/grpc/client/client.crt \
  -key certs/grpc/client/client.key \
  -import-path proto -proto linx_agent.proto \
  localhost:50051 list
```

Sem certificado cliente (deve falhar no handshake TLS):

```bash
grpcurl -cacert certs/grpc/ca/ca.crt \
  -import-path proto -proto linx_agent.proto \
  localhost:50051 list
# esperado: falha de TLS/handshake, não lista o serviço
```

Rollback para o canal texto claro:

```bash
kubectl apply -k infra/kubernetes
```

### 5.5 Testes de segurança

Defina a URL (port-forward/ALB) e obtenha tokens:

```bash
API=http://localhost:8000

# Admin global (usuário existente no seed/bootstrap ou criado pelo admin)
ADMIN_TOKEN=$(curl -s -X POST "$API/api/v1/auth/login" \
  -H 'Content-Type: application/json' \
  -d '{"email":"<admin-email>","password":"<admin-password>"}' \
  | jq -r .access_token)

# Membro do tenant A
MEMBER_TOKEN=$(curl -s -X POST "$API/api/v1/auth/login" \
  -H 'Content-Type: application/json' \
  -d '{"email":"<member-email>","password":"<member-password>"}' \
  | jq -r .access_token)
```

1. **Sem token e token inválido → 401:**

   ```bash
   curl -i "$API/api/v1/tenant"
   curl -i "$API/api/v1/tenant" -H "Authorization: Bearer token-invalido"
   ```

2. **Member do tenant A:** `GET` no tenant A → 200; tenant B → 403; lista
   filtrada.

   ```bash
   curl -i "$API/api/v1/tenant/<tenant-a-id>" \
     -H "Authorization: Bearer $MEMBER_TOKEN"
   curl -i "$API/api/v1/tenant/<tenant-b-id>" \
     -H "Authorization: Bearer $MEMBER_TOKEN"
   curl -s "$API/api/v1/tenant" \
     -H "Authorization: Bearer $MEMBER_TOKEN" | jq '.[].id'
   ```

3. **Application/device de outro tenant → 403:**

   ```bash
   curl -i "$API/api/v1/tenant/<tenant-b-id>/applications" \
     -H "Authorization: Bearer $MEMBER_TOKEN"
   curl -i "$API/api/v1/devices?app_id=<app-do-tenant-b>" \
     -H "Authorization: Bearer $MEMBER_TOKEN"
   ```

4. **Admin global → 200; service token → 200:**

   ```bash
   curl -i "$API/api/v1/tenant/<tenant-b-id>" \
     -H "Authorization: Bearer $ADMIN_TOKEN"

   # Se o kubectl só existir no master, extraia o token lá e traga com segurança
   SERVICE_TOKEN=$(kubectl -n linx get secret linx-secrets \
     -o jsonpath='{.data.SERVICE_TOKEN}' | base64 -d)
   curl -i "$API/api/v1/tenant/<tenant-b-id>" \
     -H "X-Service-Token: $SERVICE_TOKEN"
   ```

5. **Criar membership (admin) e conferir o 403 do membro:**

   ```bash
   curl -s -X POST "$API/api/v1/tenant/<tenant-a-id>/members" \
     -H "Authorization: Bearer $ADMIN_TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"user_id":"<member-user-id>","is_admin":false}'
   ```

   > Se o member ainda não existe, crie-o antes com `POST /api/v1/user`
   > (admin) e use o `id` retornado. Os passos 2, 3 e 6 pressupõem que o
   > vínculo já existe; se necessário, execute este passo antes deles e refaça
   > o login do member — a claim `permissions` é emitida no login.

6. **Claim `permissions` no JWT (admin x member):**

   ```bash
   decode_jwt() {
     python3 - "$1" <<'PY'
   import base64, json, sys
   payload = sys.argv[1].split(".")[1]
   payload += "=" * (-len(payload) % 4)
   print(json.dumps(json.loads(base64.urlsafe_b64decode(payload)), indent=2))
   PY
   }

   decode_jwt "$ADMIN_TOKEN"  | jq '.permissions'
   decode_jwt "$MEMBER_TOKEN" | jq '.permissions'
   ```

   O admin deve ter o conjunto administrativo; o member deve ter
   `tenant:<tenant-a-id>:read` (e `device:read`), sem permissões do tenant B.

7. **SSM SecureString:**

   ```bash
   aws ssm describe-parameters \
     --region us-east-2 \
     --parameter-filters "Key=Name,Values=/linx/k3s/token" \
     --query 'Parameters[0].{Name:Name,Type:Type,Tier:Tier}'
   # esperado: Type=SecureString
   ```

8. **EBS criptografado / IMDSv2 / SG sem SSH público:**

   ```bash
   aws ec2 describe-volumes --region us-east-2 \
     --query 'Volumes[].{Id:VolumeId,Encrypted:Encrypted,Type:VolumeType,Size:Size}' \
     --output table

   # No master: metadata sem token -> 401; com token -> role linx-k3s-node
   curl -s -o /dev/null -w '%{http_code}\n' \
     http://169.254.169.254/latest/meta-data/iam/security-credentials/
   TOKEN=$(curl -sX PUT http://169.254.169.254/latest/api/token \
     -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')
   curl -s -H "X-aws-ec2-metadata-token: $TOKEN" \
     http://169.254.169.254/latest/meta-data/iam/security-credentials/

   aws ec2 describe-security-groups --region us-east-2 \
     --filters Name=group-name,Values=k3s-cluster-sg \
     --query 'SecurityGroups[].IpPermissions[?FromPort==`22`]'
   # confirme CidrIp = seu IP /32, nunca 0.0.0.0/0
   ```

9. **K3s secrets encryption:**

   ```bash
   systemctl cat k3s | grep -- '--secrets-encryption'
   sudo k3s secrets-encrypt status
   ```

### 5.6 Logs e CloudWatch

```bash
aws logs tail /linx/dev/k3s/containers --follow --region us-east-2
```

No console (**CloudWatch → Logs → Log groups → `/linx/dev/k3s/containers` → Logs
Insights**):

```sql
fields @timestamp, level, service, request_id, message
| filter level = "ERROR" or level = "CRITICAL"
| sort @timestamp desc
| limit 50
```

Filtre um `request_id` específico:

```sql
fields @timestamp, level, service, logger, request_id, message, exception
| filter request_id = "SEU_REQUEST_ID"
| sort @timestamp asc
```

Gere logs `ERROR` JSON e confira o filtro/alarme:

```bash
kubectl -n linx run cloudwatch-log-test \
  --rm -it --restart=Never --image=busybox:1.36 -- \
  sh -c 'i=0; while [ $i -lt 6 ]; do echo "{\"level\":\"ERROR\",\"service\":\"log-test\",\"message\":\"teste $i\"}"; i=$((i+1)); sleep 1; done'
```

Depois:

```bash
# 1. o agente está enviando?
kubectl -n linx logs ds/fluent-bit --tail=50

# 2. o evento chegou?
aws logs filter-log-events \
  --region us-east-2 \
  --log-group-name /linx/dev/k3s/containers \
  --filter-pattern '{ $.service = "log-test" }' \
  --query 'events[].message' --output text

# 3. filtro de métrica e estado dos alarmes
aws logs describe-metric-filters --region us-east-2 \
  --log-group-name /linx/dev/k3s/containers

aws cloudwatch describe-alarms --region us-east-2 \
  --alarm-name-prefix "linx-dev-" \
  --query 'MetricAlarms[].{Name:AlarmName,State:StateValue,Metric:MetricName}' \
  --output table

# 4. subscription SNS (pode estar PendingConfirmation)
TOPIC_ARN=$(terraform -chdir=infra/terraform output -raw sns_alerts_topic_arn)
aws sns list-subscriptions-by-topic \
  --topic-arn "$TOPIC_ARN" --region us-east-2 \
  --query 'Subscriptions[].{Protocol:Protocol,Endpoint:Endpoint,Arn:SubscriptionArn}' \
  --output table
```

> O alarme `linx-dev-logs-errors-total` só dispara com **5 ou mais** logs
> ERROR/CRITICAL em 5 minutos. O teste acima gera 6 eventos; aguarde o período
> de avaliação. O e-mail do SNS só chega após confirmar a subscription.

### 5.7 Evidências para prints/vídeo

Capture, no mínimo:

- `terraform output` (master IP, Log Group, SNS ARN) e `kubectl get nodes`.
- `kubectl -n linx get pods -o wide` com todas as réplicas `Running/Ready`.
- `kubectl -n linx describe pod` mostrando readiness/liveness e limits.
- Antes/depois de deletar o pod `identity-api` e o holder do Lease.
- `kubectl -n linx get lease jobs-worker -o yaml` com `holderIdentity`.
- Logs JSON do `identity-api` com `request_id` e um token redigido (`***`).
- `curl` 401 sem token, 403 cross-tenant, 200 admin/service token.
- Payload decodificado do JWT com `permissions` de admin e member.
- `aws ssm describe-parameters` (`SecureString`), `describe-volumes`
  (`Encrypted: true`), IMDSv2 (401 sem token) e SG SSH restrito.
- `systemctl cat k3s`/`k3s secrets-encrypt status`.
- `aws logs filter-log-events` com o evento de teste e
  `aws cloudwatch describe-alarms` com o estado do alarme.
- mTLS: sucesso com certificado cliente e falha sem certificado.
- `kubectl -n linx logs ds/fluent-bit` mostrando envio.

### 5.8 Cleanup e custos

```bash
# Destrói EC2/VPC/SSM/CloudWatch/SNS/ALB gerenciados pelo state
terraform -chdir=infra/terraform destroy -var-file=terraform.tfvars
```

- O bucket do state S3 **não** é gerenciado pelo Terraform; remova-o
  manualmente se não for mais usar.
- Se criou o ALB/subscription fora do Terraform, remova no console/CLI.
- Se o `/linx/app-secrets` for efêmero de demo, apague o parâmetro
  explicitamente; não apague segredos de ambientes reais.
- Confira o **spend limit** em **AWS Settings → Billing** e os recursos
  restantes (EBS órfão, Elastic IP, ALB, Log Group).
- O Log Group é destruído junto com o restante do state; exporte as evidências
  antes do `terraform destroy`.

## 5.9 HA/DR pós-#454 — SLOs e limitações (preparação local, sem apply)

> **Estado:** os manifestos/scripts/Terraform de HA/DR da issue #454 estão
> preparados e validados localmente. **Não foram aplicados** nesta entrega:
> o ADR 0005 (RDS Multi-AZ) está **Proposto/BLOQUEADO** até ao gate de
> orçamento/SCP/RCP/disponibilidade em `us-east-2`, e as evidências de
> failover/PITR/quórum/Sentinel/AZ estão pendentes na issue #454. Não
> interpretar esta secção como HA já em produção.

| Componente | HA/failover | DR/restore |
| --- | --- | --- |
| PostgreSQL (RDS Multi-AZ, ADR 0005) | RTO <= 5 min, RPO 0 (standby síncrono) | PITR RTO <= 4 h, RPO <= 5 min; dump S3 diário RPO <= 24 h, RTO <= 4 h |
| RabbitMQ (quorum 3 AZs + EBS CSI, ADR 0007) | RTO <= 15 min, RPO 0 condicionado a quórum 2/3, publisher confirms e reconnect | Perda total: definitions diárias; mensagens não confirmadas podem perder-se |
| Redis (Sentinel 3+3, AOF/auth/TLS, ADR 0006) | RTO <= 5 min, RPO <= 1 s (AOF everysec); auth/TLS fail-closed | Perda total DB1: rotacionar JWT/invalidar sessões antes de reabrir; DB2 reconstruível |
| K3s control plane (ADR 0008) | Sem HA; master único é SPOF declarado | Reconstrução via Terraform/backup de estado |
| Workloads críticos | >=2 réplicas, PDB e topology spread (control-api, api-gateway, routing, identity-api, integration-edge, frontend, jobs-*) | Rollback de Deployment/ReplicaSet |

Limitações que continuam válidas (não prometer além do implementado):
- **EBS é AZ-bound:** PVC/PV de RabbitMQ/Redis fica preso à AZ; falha de AZ
  perde a réplica dessa AZ e não migra volume (runbook de recriação de PVC e
  ressincronização). RabbitMQ fica degradado 2/3 até recuperar a 3ª réplica.
- **NAT único** em `us-east-2a` é SPOF de egress das subnets privadas; o
  failover RDS não depende dele (3 NATs só com orçamento aprovado).
- **K3s master único:** queda do control plane bloqueia agendamento/failover
  de pods mesmo com dados em RDS/RabbitMQ/Redis.
- **Redis async/AOF everysec:** janela de perda <=1 s; perda total de DB1 pode
  reabrir tokens antigos (miss=versão 0) até rotação de JWT/sessões.
- **RabbitMQ quorum:** filas clássicas transitórias não ganham HA; sem
  publisher confirms não há RPO=0; migração clássica->quorum exige janela,
  drenagem, definitions exportadas e rollback testado.
- **Dependências de rollout:** EBS CSI driver/StorageClass `ebs-gp3`, Secret
  `redis-tls`, chaves `REDIS_*`/`RABBITMQ_ERLANG_COOKIE` e migração dos clientes
  Python para Sentinel/TLS continuam pendentes de execução em cluster; sem
  isso, não aplicar os manifests em produção.
- **Custo a validar:** RDS Multi-AZ + storage/backups + NAT Gateway + volumes
  EBS adicionais; gate orçamental/spend limit bloqueia o apply.

Ver [`docs/devops/ha-dr-runbook.md`](devops/ha-dr-runbook.md),
[`failover-runbook.md`](devops/failover-runbook.md),
[`az-bound-storage-runbook.md`](devops/az-bound-storage-runbook.md) e
[`backup-restore.md`](devops/backup-restore.md).

## 6. Limitações e trade-offs conscientes

> Limitações históricas da Entrega 4 (antes da preparação HA/DR da issue
> #454). O estado preparado e os SLOs/limitações atualizados estão na secção
> 5.9; nenhum item de #454 foi aplicado nesta entrega.

- **Single-AZ de workloads:** master e workers ficam na primeira AZ disponível
  (ex. `us-east-2a`); a subnet B existe só para o ALB. Não há spread multi-AZ
  nem tolerância a queda de AZ.
- **Master único (SPOF):** se o master cair, o control plane para. Workers
  continuam rodando pods, mas não há HA de API server/etcd.
- **Postgres primary fixo:** `postgres-0` é primary e `postgres-1` replica; não
  há failover automático. Se o primary cair, é intervenção manual.
- **RabbitMQ e Redis single:** sem cluster/HA; são adequados ao laboratório,
  não a produção.
- **Sem ASG/HPA/RDS Multi-AZ:** não há reposição automática de nó, autoscaling
  de pods nem banco gerenciado.
- **ALB não cobre frontend/gRPC:** só `identity-api`/`/health` na 30080; não há
  ingress controller, WAF nem TLS para o `agent-bridge`.
- **Sem WAF/Shield:** a borda pública é o SG + ALB opcional.
- **Backup diário, sem DR multi-region:** há `pg_dump` diário ao S3 (issue
  #107, runbook em `docs/devops/backup-restore.md`) com restore documentado;
  não há replicação cross-region, failover automático nem PITR.
- **Sem métricas Prometheus:** observabilidade é CloudWatch Logs + alarmes;
  não há `/metrics`, dashboards ou tracing distribuído.
- **Imagens `:dev` mutáveis:** o manifesto usa `imagePullPolicy: Always` e tag
  `dev`; para produção, fixe `sha-*`/digest.
- **`terraform apply` pode recriar os nós:** mudanças em `user_data`,
  `iam_instance_profile` e `root_block_device` forçam replacement; em cluster
  existente isso apaga PVCs `local-path`/`emptyDir`.
- **Segredos no state se bootstrap via Terraform:** usar
  `linx_app_secrets_env` grava o env-file no state S3. O caminho recomendado é
  popular o SSM manualmente e manter o state restrito/criptografado.
- **KMS AWS-managed:** usa `alias/aws/ssm` e `alias/aws/ebs`, sem CMK com
  rotação/grants customizados.
- **NodePort desligado por default:** a demo deve usar port-forward/SSH ou o
  ALB opt-in.
- **Sem NetworkPolicy/SSM Session Manager:** segmentação de rede e acesso
  administrativo ficam para a próxima entrega.

**Candidatos à Entrega 5:** RDS/Postgres gerenciado com Multi-AZ, RabbitMQ/Redis
HA, ASG + HPA + PDB, workloads multi-AZ, ingress/ALB para frontend e gRPC, WAF,
backup/DR automatizado, Prometheus/Grafana/OpenTelemetry, secrets manager com
rotação, imagens imutáveis por digest e GitOps/CI-CD de deploy.

## 7. Checklist final do operador

### Antes do apply

- [ ] `aws login --region us-east-2 --profile linx-dev` funcionando.
- [ ] Região confirmada em AWS Settings (`us-east-2`).
- [ ] Key pair existe na região e `key_name` preenchido.
- [ ] `ssh_cidr` é o seu IP público `/32` (nunca `0.0.0.0/0`).
- [ ] `terraform plan` revisado; replacements de master/workers aceitos.
- [ ] Backup/export de dados locais (PVC/emptyDir) feito ou ambiente descartável.
- [ ] Spend limit/custo ciente; ALB começa desligado.
- [ ] (Opcional) certificado ACM na mesma região para HTTPS.

### Apply e deploy

- [ ] `terraform init` + `terraform apply` concluídos.
- [ ] Outputs `master_public_ip`, `ssh_command`, `cloudwatch_log_group_name`,
      `sns_alerts_topic_arn` anotados.
- [ ] `/linx/app-secrets` populado como `SecureString` (env-file).
- [ ] `sync-linx-secrets-from-ssm.sh` executado no master.
- [ ] Secrets `linx-jwt-secret` e `linx-app-key-secret` criados.
- [ ] `kubectl apply -k infra/kubernetes` concluído.
- [ ] Todos os Deployments/StatefulSet/DaemonSet com rollout completo.
- [ ] `kubectl get endpoints identity-api` não vazio.
- [ ] Fluent Bit `Running` em todos os nós.
- [ ] SNS subscription confirmada (se e-mail configurado).

### Demonstração

- [ ] Pod `identity-api` deletado e recriado/Ready.
- [ ] Lease `jobs-worker` migrou de holder.
- [ ] RabbitMQ em 0: workers `Ready=false` sem restart; restaurado.
- [ ] `agent-bridge` parado: retry/circuit breaker observados; restaurado.
- [ ] `/health` 200 → 503 com DB fora; liveness não reiniciou pods; restaurado.
- [ ] mTLS: sucesso com certificado e falha sem certificado; rollback aplicado.
- [ ] 401 sem token/token inválido.
- [ ] Member: tenant A 200, tenant B 403, lista filtrada, app/device 403.
- [ ] Admin global 200; service token 200.
- [ ] Claim `permissions` conferida em admin e member.
- [ ] SSM `SecureString`, EBS `Encrypted`, IMDSv2, SG SSH `/32`, K3s
      `--secrets-encryption` conferidos.
- [ ] Logs JSON com `request_id` e redaction conferidos.
- [ ] Evento de teste no CloudWatch e estado do alarme/SNS conferidos.
- [ ] Evidências (prints/vídeo) capturadas.

### Depois da demo

- [ ] `terraform destroy` executado (se o cluster não for mantido).
- [ ] Bucket de state/ALB/subscription/parâmetro efêmero revisados.
- [ ] Spend limit e recursos órfãos conferidos.

## 8. Execução real na AWS (2026-12-06)

Deploy executado na conta do profile `linx-dev`, região `us-east-2`:

- `terraform apply`: **19 added, 5 changed, 0 destroyed**.
- 3 nós K3s `Ready` (1 master + 2 workers).
- Workloads base `Running/Ready`: 2 identity-api, 2 agent-bridge, 3 jobs-worker,
  2 jobs-status-worker, Postgres primary/replica, RabbitMQ, Redis, 3 Fluent Bit.
- `GET /health` do identity-api: `200 {"status":"ok","db":true}`.
- Logs JSON chegando ao CloudWatch Log Group `/linx/k3s/containers` (nome
  anterior à reorganização do CloudWatch na #345).
- Alarme `linx-dev-log-errors` entrou em `ALARM` durante o incidente de
  read-only (41 erros), comprovando coleta + filtro de métrica + alarme. Nome
  anterior à reorganização; o nome atual está na seção 3.3.
- Falhas ao vivo:
  - pod do identity-api deletado → recriado e `Ready`;
  - holder do Lease `jobs-worker` deletado → novo líder assumiu;
  - RabbitMQ em `replicas=0` → 3 jobs-workers `Ready=false` sem restart
    (liveness não depende do broker) → recuperados ao subir RabbitMQ.
- Segurança via API: sem token `401`, token inválido `401`, member no tenant A
  `200`, tenant B `403`, lista filtrada para A, admin global `200`, applications
  do tenant B para member `403`.

### Correções operacionais descobertas no deploy

1. **Secret incompleto:** `PROVISIONER_SERVICE_TOKEN` faltava no
   `linx-secrets` antigo; identity-api e jobs-worker entravam em CrashLoop.
   O script `sync-linx-secrets-from-ssm.sh` agora valida as chaves obrigatórias
   antes de criar o Secret.
2. **DATABASE_URL no Service headless:** `@postgres.linx.svc.cluster.local`
   resolvia para a réplica read-only e causava
   `ReadOnlySqlTransaction`. O valor correto para escrita é
   `postgres-0.postgres.linx.svc.cluster.local` (o example já documenta).
   O script agora emite warning se detectar o host headless.
3. **Probes do RabbitMQ:** `timeoutSeconds: 1` reiniciava o broker durante o
   boot; ajustado para 5s (readiness/liveness) com delays maiores.
4. **Cloud-init dos workers:** o master levou mais de 10min no first boot em
   `t3.small`; a espera dos workers foi aumentada de 600s para 1200s.
5. **ChirpStack ausente:** criação de tenant via API depende do ChirpStack
   (`CHIRPSTACK_HOST=localhost:8080` no cluster). Para a demo de RBAC, os dois
   tenants e o vínculo foram semeados diretamente no Postgres primary.

O ALB opt-in permaneceu desligado (`enable_alb=false`) e o overlay mTLS não foi
aplicado; ambos seguem documentados como próximos passos.

## 9. Validação local já executada

Comandos executados nesta sessão (2026-12-06), incluindo o `terraform apply`
real e as validações no cluster:

| Comando | Resultado |
| --- | --- |
| `cd linx_core/shared && .venv/bin/python -m pytest tests/test_logging.py -q` | **25 passed** |
| `cd linx_core/services/identity_api && .venv/bin/python -m pytest tests/test_tenant_rbac.py -q` | **8 passed** |
| `cd linx_core/services/identity_api && .venv/bin/python -m pytest tests/test_security.py -q` | **26 passed** |
| `cd middleware/services/client_agent && .venv/bin/python -m pytest tests/test_grpc_client.py -q` | **20 passed** |
| `cd client/frontend && npm test -- --run src/services/api.test.ts src/hooks/useTelemetrySocket.test.tsx` | **38 passed** |
| `cd client/frontend && npx tsc --noEmit` | **exit 0** |
| `cd infra/terraform && terraform init -backend=false && terraform validate` | **Success! The configuration is valid.** |
| `kubectl kustomize infra/kubernetes` | render OK (838 linhas) |
| `kubectl kustomize infra/kubernetes/overlays/mtls` | render OK (Secret/volume/env presentes) |
| `kubectl kustomize infra/kubernetes/overlays/nodeport` | render OK (`nodePort: 30080`) |
| `git diff --check` | **exit 0** (sem erros de whitespace) |
| `.venv/bin/mkdocs build --strict` | **exit 0** (build estrito concluído) |

> `mkdocs` não está no `PATH` do host; o binário existe em `.venv/bin/mkdocs`.
> Se o ambiente não tiver o venv, registre “mkdocs indisponível no host” e
> valide o YAML/nav com um loader que reconheça o tag
> `tag:yaml.org,2002:python/name:...` — `yaml.safe_load` puro falha nesse tag.
> O CI de docs (`.github/workflows/docs-ci.yml`) roda
> `poetry run mkdocs build --strict` em PRs que tocam `docs/**`/`mkdocs.yml`.

### O que o CI cobre e o que não cobre

- **Cobre:** `backend-ci.yml` (black/isort/flake8/mypy/pytest por serviço),
  `middleware-ci.yml` (testes do `client_agent`), `frontend-ci.yml` (lint,
  testes, `tsc`, build e checagens de nginx/TLS), `k8s-ci.yml` (kustomize base
  e overlays `dockerhub`/`ecr`) e `docs-ci.yml` (mkdocs strict).
- **Não cobre:** `terraform validate`, `terraform plan/apply`, criação real de
  AWS, testes de failover no cluster, mTLS real, CloudWatch/SNS e alarmes.
  O workflow de Terraform foi removido na #287; o apply é manual.
- **Não coberto pelo k8s-ci:** os overlays `mtls` e `nodeport` não são
  renderizados no CI; a validação deles é manual (feita nesta sessão).
