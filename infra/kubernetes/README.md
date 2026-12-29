# Service Discovery no k3s (issue #257)

Manifestos Kubernetes para expor o plano de controle (`identity_api`) internamente via
CoreDNS do k3s. Namespace `linx`, aplicação via `kubectl apply -k`.

Passo a passo completo de infra + deploy: [`docs/devops/deploy-passo-a-passo.md`](../../docs/devops/deploy-passo-a-passo.md).

No caminho padrão as imagens são públicas no Docker Hub e o cluster as puxa
automaticamente. Não é necessário buildar nem importar imagens localmente; o
fallback offline existe apenas para clusters sem acesso a registry.

## Pré-requisitos

- Cluster k3s local (recomendado: `k3d cluster create linx`) **ou** acesso ao
  k3s da sandbox provisionado por `infra/terraform`.
- `kubectl` (context apontando para o cluster).
- `grpcurl` (evidência gRPC).
- Imagem `busybox` para o teste de DNS.
- Acesso ao Docker Hub para o fluxo padrão (as imagens são públicas).

## Criar o cluster local (k3d)

Pule esta seção apenas se já tiver um cluster acessível. Se você executou a
limpeza/reset ou o contexto `kubectl` sumiu, **crie o cluster antes de tudo** —
sem ele, o apply falha.

```bash
k3d cluster create linx
kubectl wait --for=condition=Ready node/k3d-linx-server-0 --timeout=180s
kubectl config current-context   # deve mostrar k3d-linx
```

## Imagens padrão (Docker Hub)

| Serviço | Imagem padrão |
| --- | --- |
| `identity-api` | `includeluisferreira/identity-api:dev` |
| `control-api` | `includeluisferreira/control-api:dev` |
| `frontend` | `includeluisferreira/linx-frontend:dev` |
| `jobs-worker` | `includeluisferreira/jobs-worker:dev` |
| `jobs-status-worker` | `includeluisferreira/jobs-status-worker:dev` |
| `docker-provisioner` | `includeluisferreira/docker-provisioner:dev` |
| `chirpstack` | `chirpstack/chirpstack:4.19.2` |
| `api-gateway` | `nginx:1.27-alpine` |

Os repositórios são públicos e a base usa `imagePullPolicy: Always`, porque a tag
`dev` é mutável. O cluster puxa as imagens no primeiro agendamento; **não há
`ctr images import` no caminho padrão**.

Tags publicadas pelo CI: `dev` (branch `develop`), `latest` (branch `main`) e
`sha-<short-sha>` (ambas as branches, imutável). Use `sha-*` ou um digest para
produção e rollback; veja [Publicação das imagens](#publicação-das-imagens-github-actions).

### Build local opcional (debug)

Necessário apenas para testar alterações antes de publicar. Use
`--platform linux/amd64` para coincidir com as imagens publicadas e com os nós
do cluster:

```bash
docker build --platform linux/amd64 \
  -t includeluisferreira/identity-api:dev \
  -f linx_core/services/identity_api/Dockerfile linx_core
docker build --platform linux/amd64 \
```

Para usar a imagem local sem publicar, siga o fallback offline abaixo.

### Fallback offline (sem acesso ao registry)

Este **não é o fluxo normal**; use somente quando o cluster não conseguir puxar
do Docker Hub. Importe a imagem já buildada com o mesmo nome que o manifest
espera, direto no containerd do nó:

```bash
# k3d local
# Não use `k3d image import`: o modo padrão sofre race (k3d#1484) e o
# --mode=direct pode travar em deadlock no k3d v5.9.0. Importe direto no
# containerd de TODOS os nós (senão pods agendados nos demais nós ficam em
# ImagePullBackOff):
for node in $(kubectl get nodes -o jsonpath='{.items[*].metadata.name}'); do
  docker save includeluisferreira/identity-api:dev \
    includeluisferreira/jobs-worker:dev includeluisferreira/jobs-status-worker:dev \
    | docker exec -i "$node" ctr -n k8s.io images import -
done
```

```bash
# sandbox AWS (sem registry)
docker save includeluisferreira/identity-api:dev \
  includeluisferreira/jobs-worker:dev includeluisferreira/jobs-status-worker:dev \
  | ssh <host> 'sudo k3s ctr images import -'
```

No k3s single-node a importação cai no único nó; em clusters multi-node, use o
loop acima.

Como a base usa `imagePullPolicy: Always`, o kubelet ainda tentaria o registry.
Depois do import, troque a política para `IfNotPresent` **apenas neste ambiente**
(não versione essa mudança). O namespace e o Secret precisam existir antes do
apply (veja a seção seguinte). Aplique primeiro e faça o patch em seguida; os
pods podem ficar em `ImagePullBackOff` até a política nova chegar:

```bash
kubectl apply -k infra/kubernetes

kubectl -n linx patch deployment identity-api --type=strategic -p '{
  "spec":{"template":{"spec":{
    "initContainers":[
      {"name":"wait-for-db","imagePullPolicy":"IfNotPresent"},
      {"name":"migrate","imagePullPolicy":"IfNotPresent"}
    ],
    "containers":[
      {"name":"identity-api","imagePullPolicy":"IfNotPresent"}
    ]
  }}}
}'

```

## Namespace e Secret

Nenhum segredo real é commitado. O namespace precisa existir **antes** do
Secret; crie-o primeiro e depois copie/preencha o template. Os serviços rejeitam
placeholders (`change-me`) no startup:

```bash
kubectl apply -f infra/kubernetes/base/namespace.yaml

cp infra/kubernetes/linx-secrets.example.env infra/kubernetes/linx-secrets.env
# editar linx-secrets.env; #454: DATABASE_URL aponta para o endpoint RDS
# (terraform output -raw rds_endpoint); postgres-0 foi removido

# idempotente: pode rodar de novo sem "AlreadyExists"
kubectl create secret generic linx-secrets -n linx \
  --from-env-file=infra/kubernetes/linx-secrets.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

O `--dry-run=client -o yaml` gera o Secret e o `kubectl apply` o cria ou
atualiza, sem falhar em execuções repetidas. As chaves mínimas são as do
template: `DATABASE_URL`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`,
`POSTGRES_REPLICATION_PASSWORD`, `SERVICE_TOKEN`, `PROVISIONER_SERVICE_TOKEN`,
`CHIRPSTACK_API_TOKEN`,
`RABBITMQ_ADMIN_USER`, `RABBITMQ_ADMIN_PASSWORD`, `RABBITMQ_TENANT_SECRET` e
`RABBITMQ_AMQP_URL` (usada pelo `jobs_worker` e pelo `jobs_status_worker`;
aponte para um broker real).

### Sincronizar do SSM (cluster AWS)

No cluster provisionado por `infra/terraform`, o Secret pode ser sincronizado
do parâmetro SSM `/linx/app-secrets` em vez de um arquivo local. Popule o
parâmetro conforme o [README do Terraform](../terraform/README.md) e, **no
master**, rode:

```bash
bash infra/scripts/sync-linx-secrets-from-ssm.sh
```

O script usa o instance profile do nó, exige o namespace `linx` e não imprime
valores. Variáveis opcionais: `LINX_APP_SECRETS_PARAMETER` (default
`/linx/app-secrets`), `AWS_REGION` (default `us-east-2`) e `LINX_NAMESPACE`
(default `linx`). Depois de atualizar o parâmetro, reinicie os workloads que
consomem o Secret (`kubectl -n linx rollout restart deployment/...`). O caminho
manual acima continua válido para clusters locais/k3d.

`JWT_PRIVATE_KEY` **não** pertence ao `linx-secrets`: ele é injetado em todos
os workloads que usam esse Secret. A chave de assinatura fica em um Secret
dedicado, referenciado apenas pelo container principal do `identity-api`.

`infra/kubernetes/linx-secrets.env` está no `.gitignore` — nunca versionar.

### Chave JWT (`linx-jwt-secret`)

O `identity_api` assina JWT RS256 e não sobe sem uma chave privada RSA válida
(mín. 2048 bits). Gere um par por ambiente e mantenha a privada apenas no
Secret dedicado:

```bash
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 \
  -out jwt_private.pem
openssl pkey -in jwt_private.pem -pubout -out jwt_public.pem

cp infra/kubernetes/linx-jwt-secret.example.env \
  infra/kubernetes/linx-jwt-secret.env
# editar JWT_PRIVATE_KEY (uma linha, com \n literal)

kubectl create secret generic linx-jwt-secret -n linx \
  --from-env-file=infra/kubernetes/linx-jwt-secret.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

Para o `--from-env-file`, o valor precisa estar em uma linha; converta as
quebras para `\n`:

```bash
python -c 'from pathlib import Path; print(Path("jwt_private.pem").read_text().replace("\n", "\\n"))'
```

O `identity-api.yaml` referencia `linx-jwt-secret` apenas no container
principal; `wait-for-db` e `migrate` não recebem a chave. A pública
(`jwt_public.pem`) vai em `JWT_PUBLIC_KEY` no ambiente do `telemetry_consumer`,
também em uma linha. O par precisa ser o mesmo nos dois serviços. Ao trocar o
par, faça rollout coordenado: tokens emitidos com a chave antiga deixam de ser
aceitos quando o serviço passa a usar a nova.

`infra/kubernetes/linx-jwt-secret.env` está no `.gitignore` — nunca versionar.

### Chave de criptografia do `app_key` (`linx-app-key-secret`)

O `identity_api` criptografa `devices.app_key` em repouso com AES-256-GCM
(issue #85) e não sobe sem uma chave mestra de 32 bytes. O initContainer de
migration também recebe a chave para fazer o backfill dos dispositivos
existentes:

```bash
openssl rand -base64 32

cp infra/kubernetes/linx-app-key-secret.example.env \
  infra/kubernetes/linx-app-key-secret.env
# editar APP_KEY_ENCRYPTION_KEY com a chave gerada

kubectl create secret generic linx-app-key-secret -n linx \
  --from-env-file=infra/kubernetes/linx-app-key-secret.env \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n linx rollout restart deployment/identity-api
kubectl -n linx rollout status deployment/identity-api
```

O Secret fica separado de `linx-secrets` e de `linx-jwt-secret`; só o
`identity-api` (migration e container principal) o referencia. Perder esta
chave torna os `app_key` já gravados irrecuperáveis: inclua-a no backup de
segredos. `infra/kubernetes/linx-app-key-secret.env` está no `.gitignore` —
nunca versionar.

### Control API (`linx-control-secrets`)

O `control-api` valida os mesmos JWT do `identity-api`, mas recebe apenas a
chave **pública**:

```bash
kubectl -n linx get secret linx-jwt-secret \
  -o jsonpath='{.data.JWT_PRIVATE_KEY}' | base64 -d > /tmp/jwt-private.pem
openssl pkey -in /tmp/jwt-private.pem -pubout -out /tmp/jwt-public.pem

cp infra/kubernetes/linx-control-secrets.example.env \
  infra/kubernetes/linx-control-secrets.env
# preencha JWT_PUBLIC_KEY (uma linha com \n) e AGENT_REPORT_TOKEN

kubectl create secret generic linx-control-secrets -n linx \
  --from-env-file=infra/kubernetes/linx-control-secrets.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

### ChirpStack (`chirpstack-secrets` + `chirpstack-tls`)

O `base/chirpstack.yaml` exige dois Secrets:

```bash
cp infra/kubernetes/chirpstack-secrets.example.env \
  infra/kubernetes/chirpstack-secrets.env
# preencha CHIRPSTACK_POSTGRES_DSN (endpoint RDS) e CHIRPSTACK_API_SECRET

kubectl create secret generic chirpstack-secrets -n linx \
  --from-env-file=infra/kubernetes/chirpstack-secrets.env \
  --dry-run=client -o yaml | kubectl apply -f -

# CA + certificado do servidor para chirpstack.linx.svc.cluster.local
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

Depois do primeiro rollout, crie a API key global e atualize
`CHIRPSTACK_API_TOKEN` em `linx-secrets`:

```bash
kubectl -n linx exec deploy/chirpstack -c chirpstack -- \
  chirpstack --config /etc/chirpstack create-api-key --name linx-core
```

### Cutover do `PROVISIONER_SERVICE_TOKEN`

O `docker_provisioner` não roda neste cluster; o provisioner externo e os
clientes (`identity-api`, `jobs-worker`) precisam do mesmo token novo. Um
Secret existente não ganha a chave nova sozinho: recrie-o antes do rollout.

Durante a janela de troca, clientes antigos/novos contra provisioner
antigo/novo falham com `UNAUTHENTICATED` — o `jobs-worker` trata como falha
permanente e o `DELETE` de aplicação responde `502`. Procedimento:

1. dê scale down no `jobs-worker` para drenar jobs em voo:

   ```bash
   kubectl -n linx scale deployment/jobs-worker --replicas=0
   ```

2. atualize o provisioner externo com o `PROVISIONER_SERVICE_TOKEN` novo
   (mín. 32 caracteres, diferente de `SERVICE_TOKEN`);
3. recrie o Secret com a chave nova e reinicie o `identity-api`:

   ```bash
   kubectl create secret generic linx-secrets -n linx \
     --from-env-file=infra/kubernetes/linx-secrets.env \
     --dry-run=client -o yaml | kubectl apply -f -
   kubectl -n linx rollout restart deployment/identity-api
   kubectl -n linx rollout status deployment/identity-api
   ```

4. restaure o `jobs-worker` (ele sobe já com o Secret novo) e reprocesse os
   jobs de provisionamento que falharam na janela:

   ```bash
   kubectl -n linx scale deployment/jobs-worker --replicas=3
   kubectl -n linx rollout status deployment/jobs-worker
   ```

### Banco externo (RDS, Cloud SQL etc.)

Para apontar para um banco gerenciado, altere **somente** `DATABASE_URL` em
`infra/kubernetes/linx-secrets.env` (usuário, senha, host, porta e database) e recrie o
Secret com o comando acima. Nenhum manifest precisa mudar. Exemplo de formato:

```dotenv
DATABASE_URL=postgresql+psycopg://<user>:<pass>@<host>:5432/<database>
```

O StatefulSet `postgres`/`postgres-0` foi removido em #454; os serviços usam
sempre o host definido no Secret (`DATABASE_URL`/`CHIRPSTACK_POSTGRES_DSN`).

## Migrations e probes

O `identity-api` aplica migrations antes de subir a aplicação:

1. InitContainer `wait-for-db` executa `python -m linx_shared.db.wait`, que tenta
   um `SELECT 1` a cada 2s por até 300s por padrão. URL inválida falha rápido
   com mensagem clara; se o timeout expirar, o initContainer falha e o pod
   reinicia. O default de 300s cobre o primeiro `pull`/`initdb` frio do
   `postgres:15-alpine`; para reduzir ou aumentar esse teto, defina a variável
   `WAIT_DB_TIMEOUT_SECONDS` (em segundos) no env do initContainer. O default
   programático de `wait_for_db()` (quando chamado em código, não via
   `python -m`) continua sendo 60s.
2. InitContainer `migrate` executa `alembic upgrade head` uma única vez.
3. O container principal `identity-api` só inicia o `uvicorn` depois que os dois
   initContainers terminam. O `docker-entrypoint.sh` continua sendo o caminho do
   Compose.

O `migrations/env.py` adquire um advisory lock do PostgreSQL
(`pg_advisory_lock`, chave `927351`) em uma conexão dedicada antes de aplicar as
migrations e o libera no `finally`. Com `replicas: 2`, a segunda réplica espera a
primeira terminar em vez de disputar a tabela `alembic_version` — as duas rodam
o initContainer, mas só uma aplica migrations de fato. Se o processo morrer, a
conexão fecha e o Postgres libera o lock.

Probes do `identity-api`:

- **Readiness:** `GET /health` na porta 8000. Retorna 503 quando o banco não
  responde, removendo o pod dos endpoints.
- **Liveness:** `tcpSocket` na porta 8000. Não depende do banco: uma
  indisponibilidade do Postgres não reinicia todos os pods em loop.

`agent-bridge` foi removido (#336). O `control-api` tem manifest próprio em
`base/control-api.yaml`; o `api-gateway` roteia `/api/...` entre `identity-api`
e `control-api`. O `wait-for-db` cobre a disponibilidade inicial do banco; o
`postgres` usa `pg_isready` em readiness e liveness.

## Redis e rate limiting (#79)

O rate limiting do `identity-api` usa um Redis interno, sem exposição externa:

- Redis HA/TLS passou a StatefulSet 3 réplicas + Sentinel 3 réplicas com
  AOF/auth/TLS no overlay opt-in `infra/kubernetes/overlays/ha-redis` (#454,
  ADR 0006); o base mantém o Redis legado (Service `redis`) para os clientes
  atuais até à migração para Sentinel/TLS.
- `linx-config` define `RATE_LIMIT_STORAGE_URI`, `RATE_LIMIT_DEFAULT`,
  `RATE_LIMIT_LOGIN` e `FORWARDED_ALLOW_IPS` (pod network do k3s,
  `10.42.0.0/16`; ajuste para o CIDR real do ingress/proxy e nunca use `*`).
- O init container `wait-for-redis` bloqueia o `identity_api` até o `PING`.
  As tentativas usam `socket_connect_timeout`/`socket_timeout` de 1s e o
  client é fechado no `finally`.
- `REDIS_URL` aponta para o Redis interno no DB 1 e é usado pelos convites
  (`invite:{token}`, TTL 48h).

### Pré-requisito: rebuild da imagem

O init container `wait-for-redis` importa `redis` dentro da imagem do
`identity-api`. Rebuild e push da imagem são obrigatórios **antes** do apply;
sem isso o pod fica em `Init:Error`/`ImportError`.

```bash
# a partir da raiz do repositório
docker build -f linx_core/services/identity_api/Dockerfile \
  -t includeluisferreira/identity-api:dev linx_core
docker run --rm --entrypoint python includeluisferreira/identity-api:dev \
  -c "import redis; print(redis.__version__)"
docker push includeluisferreira/identity-api:dev
```

### Ordem de apply

Aplique o Redis e o ConfigMap antes (ou junto) do Deployment e confirme o
rollout. O base usa o Redis legado (`redis-legacy`, Service `redis`); o
overlay opt-in `overlays/ha-redis` traz o Redis/Sentinel HA (ADR 0006):

```bash
# Cenário base (Redis legado)
kubectl apply -f infra/kubernetes/base/redis-legacy.yaml
kubectl apply -f infra/kubernetes/base/linx-config.yaml
kubectl -n linx rollout status deploy/redis-legacy
kubectl apply -k infra/kubernetes
kubectl -n linx rollout status deploy/identity-api

# Cenário HA/Sentinel (opt-in, substitui o legado pelo StatefulSet HA)
kubectl apply -k infra/kubernetes/overlays/ha-redis
kubectl -n linx rollout status statefulset/redis
kubectl -n linx rollout status statefulset/redis-sentinel
```

Verificação (cenário base):

```bash
kubectl -n linx exec deploy/redis-legacy -- redis-cli ping   # PONG
kubectl -n linx rollout status deploy/identity-api
kubectl -n linx exec deploy/redis-legacy -- redis-cli --scan --pattern '*identity_api*'
# as chaves reais começam com LIMITS:LIMITER/identity_api/...
```

No cenário HA, use `redis-cli --tls --cacert /etc/redis/tls/ca.crt` com
`REDISCLI_AUTH`/`REDIS_PASSWORD` nos pods `redis-*` (ver
`docs/devops/ha-dr-runbook.md`).

## Logs no CloudWatch

O DaemonSet `fluent-bit` (`base/fluent-bit.yaml`) envia os logs de todos os
containers para o Log Group `/linx/<environment>/k3s/containers` no CloudWatch
(mesmo nome de `aws_cloudwatch_log_group.k3s.name` no Terraform).

- **Input:** tail de `/var/log/containers/*.log` (hostPath `/var/log` somente
  leitura), parser CRI e tag `kube.*`.
- **Parser JSON:** o filtro `parser` lê o campo `log` com o parser `json`, então
  o `level` dos logs estruturados fica no topo do evento. Os serviços usam
  `LOG_FORMAT=json`/`LOG_LEVEL=INFO` do ConfigMap `linx-config`.
- **Output:** plugin `cloudwatch_logs`, região `us-east-2`, stream
  `<nome-do-nó>-...`, `auto_create_group false` (o Log Group é criado pelo
  Terraform).
- **Credenciais:** instance profile `linx-k3s-node` via IMDSv2. O pod não monta
  token de ServiceAccount (`automountServiceAccountToken: false`) e não acessa
  a API do Kubernetes.
- **Agendamento:** toleration `operator: Exists` faz o agente rodar também no
  control plane. O DB local fica em `/var/lib/fluent-bit` (hostPath
  `DirectoryOrCreate`).

O Terraform cria o Log Group, os filtros de métrica, o SNS, os alarmes, os
dashboards e as consultas salvas. O manifesto do Fluent Bit não cria nenhum
desses recursos.

> `auto_create_group` é `false`. O base usa o default `dev`
> (`/linx/dev/k3s/containers`); cada overlay de deploy carrega o patch de
> ambiente `dev` e os wrappers `overlays/prod/<deploy>` carregam o patch `prod`
> (`/linx/prod/k3s/containers`). O `k8s-ci` valida `LOG_GROUP_NAME` em todos os
> overlays. Ao criar um overlay novo, inclua o patch do ambiente.

Para aplicar somente o agente no ambiente desejado (sem arrastar outras mudanças
do kustomize), use o patch do ambiente no rollout:

```bash
# dev
kubectl apply -f infra/kubernetes/base/fluent-bit.yaml
# prod (ou outro workload de prod)
kubectl kustomize infra/kubernetes/overlays/prod/nodeport | kubectl apply -f -
kubectl -n linx rollout status ds/fluent-bit
```

Comandos de verificação, consultas, alarmes, demo e troubleshooting:
[`docs/devops/cloudwatch.md`](../../docs/devops/cloudwatch.md).

## Apply e overlays

Caminho padrão (Docker Hub):

```bash
kubectl apply -k infra/kubernetes
```

> `kubectl apply -f infra/kubernetes/` **não funciona**: o diretório contém um
> `kustomization.yaml`, que o `apply -f` tenta interpretar como recurso e
> falha. Use sempre `kubectl apply -k` para este diretório. (O critério de
> aceite da issue #257 menciona `-f`; interprete-o como `-k`.)

O overlay `dockerhub` apenas referencia a mesma base e serve como comando
explícito para o laboratório:

```bash
kubectl apply -k infra/kubernetes/overlays/dockerhub
```

Os overlays existentes (`dockerhub`, `ecr`, `nodeport`, `network-policies`,
`platform`, `dev-dind-rootless`) aplicam o patch `dev` de `LOG_GROUP_NAME`.
Para produção, use os wrappers `infra/kubernetes/overlays/prod/<overlay>`
(`dockerhub`, `ecr`, `nodeport`, `network-policies`, `platform`), que herdam o
overlay de deploy e trocam o `LOG_GROUP_NAME` para `/linx/prod/k3s/containers`.
`dev-dind-rootless` é exclusivo de dev/laboratório e não tem wrapper de prod:

```bash
kubectl apply -k infra/kubernetes/overlays/prod/platform
```

### Exemplo ECR (AWS/empresa)

`infra/kubernetes/overlays/ecr` é um **exemplo editável**, não um overlay pronto para
aplicar: o Kustomize não interpola variáveis de ambiente. Copie ou edite o
arquivo e substitua `<AWS_ACCOUNT_ID>`, `<AWS_REGION>` e `<SHORT_SHA>`:

```yaml
# infra/kubernetes/overlays/ecr/kustomization.yaml (trecho)
images:
  - name: includeluisferreira/identity-api
    newName: <AWS_ACCOUNT_ID>.dkr.ecr.<AWS_REGION>.amazonaws.com/identity-api
    newTag: sha-<SHORT_SHA>
    newTag: sha-<SHORT_SHA>
```

Valide a sintaxe e aplique depois de editar:

```bash
kubectl kustomize infra/kubernetes/overlays/ecr >/dev/null
kubectl apply -k infra/kubernetes/overlays/ecr
```

Se tiver o binário `kustomize`, também pode usar
`kustomize edit set image` no diretório do overlay. Para registry privado,
descomente o patch de `imagePullSecrets` no `kustomization.yaml` e crie o Secret
`regcred` no namespace `linx`.

### Overlay `nodeport` e ALB do Terraform

O overlay `infra/kubernetes/overlays/nodeport` expõe o `identity-api` na porta
30080 e o `frontend` (SPA) na 30081. Ele é pré-requisito para o ALB opt-in do
Terraform (`enable_alb = true`): o target group do plano de controle aponta
para 30080 e o listener 8080 da plataforma usa o target group da 30081.

```bash
kubectl apply -k infra/kubernetes/overlays/nodeport
```

Sem esse overlay, o ALB sobe mas os targets ficam unhealthy (`/health` no
`identity-api` e `/` no `frontend`). O CloudFront do site usa o listener 80;
a SPA da plataforma usa uma distribuição própria no listener 8080 (issue
#357), ambos criados pelo Terraform.

### Overlay `platform` (release imutável da SPA)

A base usa `includeluisferreira/linx-frontend:dev` + `Always` apenas como canal
de desenvolvimento. Para publicar a SPA use
`infra/kubernetes/overlays/platform`, que fixa a tag imutável `sha-<SHORT_SHA>`
e troca o pull policy para `IfNotPresent`:

```bash
cd infra/kubernetes/overlays/platform
kustomize edit set image \
  includeluisferreira/linx-frontend=includeluisferreira/linx-frontend:sha-<SHORT_SHA>
kubectl apply -k .
```

Não commite a alteração local do overlay. O CI publica `sha-<short-sha>` em
`develop`/`main`; use a tag do commit implantado (ou um digest) para rollback
reproduzível.

## mTLS gRPC opt-in (removido com o `agent_bridge`, #336)

O `agent-bridge` foi deprecado em 2026-12-04 (#336); esta seção fica como
registro do procedimento anterior. Por padrão ele subia **sem TLS** e o
overlay `infra/kubernetes/overlays/mtls` (removido na #336 junto com o
`agent_bridge`) era opt-in: ativá-lo quebrava qualquer cliente que não
apresentasse certificado assinado pela mesma CA.

Pré-requisitos:

```bash
# 1. na raiz do repositório: gera CA + cert do servidor + par do cliente
#    (artefatos em certs/grpc/, ignorados pelo git; a CA key nunca é montada)
bash scripts/gen-grpc-certs.sh

# 2. cria/atualiza o Secret linx-grpc-tls no namespace linx
bash infra/scripts/create-grpc-tls-secret.sh
```

O script falha com mensagem clara se `certs/grpc/ca/ca.crt`,
`certs/grpc/server/server.crt` ou `certs/grpc/server/server.key` estiverem
ausentes, e não imprime chaves. O namespace `linx` precisa existir. O Secret
guarda a chave privada do servidor; no cluster AWS, mantenha o
`--secrets-encryption` habilitado (ver README do Terraform) para criptografá-lo
em repouso no etcd.

Aplique o overlay:

```bash
# kubectl apply -k infra/kubernetes/overlays/mtls  # removido na #336
kubectl -n linx rollout status deployment/identity-api
```

O patch monta o Secret `linx-grpc-tls` em `/certs` (somente leitura) e define:

| Variável | Valor |
| --- | --- |
| `GRPC_CERT_CHAIN_PATH` | `/certs/server.crt` |
| `GRPC_PRIVATE_KEY_PATH` | `/certs/server.key` |
| `GRPC_CA_CERT_PATH` | `/certs/ca.crt` |

O SAN do certificado do servidor inclui `control_api`, `control-api`,
`localhost` e `127.0.0.1`.

**Clientes:** o tenant (`linx-tenant-agent`, #95/#98) precisa receber
`certs/grpc/client/client.crt`, `certs/grpc/client/client.key` e
`certs/grpc/ca/ca.crt` por um canal seguro.

Rollback:

```bash
# remove volume/env do overlay e volta ao canal plaintext do base
kubectl apply -k infra/kubernetes
# (deployments do agent-bridge não existem mais — removidos na #336)
```

Rotação de certificados: regenere com `FORCE=1 bash scripts/gen-grpc-certs.sh`,
rode novamente o script do Secret e reinicie o deployment (o servidor carrega
o certificado no startup):

```bash
kubectl -n linx rollout restart deployment/identity-api
```

Valide a renderização sem aplicar:

```bash
# kubectl kustomize infra/kubernetes/overlays/mtls >/dev/null  # removido na #336
```

## Publicação das imagens (GitHub Actions)

Cinco workflows publicam as imagens a partir de `develop` e `main`, além de
`workflow_dispatch` manual:

| Workflow | Publica |
| --- | --- |
| `.github/workflows/publish-identity-api-image.yml` | `includeluisferreira/identity-api` |
| `.github/workflows/publish-control-api.yml` | `includeluisferreira/control-api` |
| `.github/workflows/publish-jobs-worker-image.yml` | `includeluisferreira/jobs-worker` |
| `.github/workflows/publish-jobs-status-worker-image.yml` | `includeluisferreira/jobs-status-worker` |
| `.github/workflows/publish-docker-provisioner-image.yml` | `includeluisferreira/docker-provisioner` |

Todos chamam o workflow reutilizável
`.github/workflows/publish-linx-core-image.yml`.

### Matriz de paths

| Caminho alterado | `identity-api` | `control-api` | `jobs-worker` | `jobs-status-worker` | `docker-provisioner` |
| --- | --- | --- | --- | --- | --- |
| `linx_core/services/identity_api/**` | sim | não | não | não | não |
| `linx_core/services/control_api/**` | não | sim | não | não | não |
| `linx_core/services/jobs_worker/**` | não | não | sim | não | não |
| `linx_core/services/jobs_status_worker/**` | não | não | não | sim | não |
| `linx_core/services/docker_provisioner/**` | não | não | não | não | sim |
| `linx_core/shared/**` | sim | sim | sim | sim | sim |
| `linx_core/alembic.ini` | sim | não | não | não | não |
| `.github/workflows/publish-identity-api-image.yml` | sim | não | não | não | não |
| `.github/workflows/publish-control-api.yml` | não | sim | não | não | não |
| `.github/workflows/publish-jobs-worker-image.yml` | não | não | sim | não | não |
| `.github/workflows/publish-jobs-status-worker-image.yml` | não | não | não | sim | não |
| `.github/workflows/publish-docker-provisioner-image.yml` | não | não | não | não | sim |
| `.github/workflows/publish-linx-core-image.yml` | sim | sim | sim | sim | sim |
| Demais paths (frontend, docs, routing, middleware etc.) | não | não | não | não | não |

Os filtros `paths` só valem para `push` em branches; pushes de tag não os
avaliam. Por isso os workflows ficam restritos a `develop`/`main` e execução
manual. `workflow_dispatch` ignora os filtros e publica sob demanda.

### Tags

| Origem | Tags |
| --- | --- |
| `develop` | `dev` e `sha-<short-sha>` |
| `main` | `latest` e `sha-<short-sha>` |
| `workflow_dispatch` em `develop` | `dev` e `sha-<short-sha>` |
| `workflow_dispatch` em `main` | `latest` e `sha-<short-sha>` |
| `workflow_dispatch` em outra branch | somente `sha-<short-sha>` |

Um push em `main` não sobrescreve a tag `dev` usada pelo laboratório. As imagens
são construídas para `linux/amd64` e o manifesto publicado é validado com
`docker manifest inspect` ao final do workflow.

### Secrets

Configure em **Settings → Secrets and variables → Actions** do repositório:

- `DOCKERHUB_USERNAME`
- `DOCKERHUB_TOKEN` — token com permissão de escrita nos repositórios do
  Docker Hub (os mesmos secrets já usados pelo workflow do tenant app).

O workflow usa `permissions: contents: read` e `concurrency` por serviço para
evitar duas publicações simultâneas da mesma imagem.

## Rollback

Para uma reversão rápida do Deployment, volte ao ReplicaSet anterior:

```bash
kubectl -n linx rollout undo deployment/identity-api
# removido com o agent-bridge (#336)
kubectl -n linx rollout status deployment/identity-api
kubectl -n linx rollout history deployment/identity-api
```

Prefira, porém, fixar uma tag imutável `sha-*` ou um digest em um overlay e
reaplicá-lo. Isso é reproduzível e não depende da tag mutável `dev`:

```yaml
images:
  - name: includeluisferreira/identity-api
    newTag: sha-<SHORT_SHA>
```

```bash
kubectl apply -k <overlay-de-rollback>
kubectl -n linx rollout status deployment/identity-api
```

Para digest, use o campo `digest` do Kustomize:

```yaml
images:
  - name: includeluisferreira/identity-api
    newName: includeluisferreira/identity-api
    digest: sha256:<DIGEST>
```

## Eleição de líder (issue #273)

Com `replicas: 3`, o `jobs_worker` disputa um `Lease`
(`coordination.k8s.io/v1`) no namespace `linx`. Apenas a réplica que detém o
`Lease` executa os loops singleton `outbox-relay` e `job-reaper`; as demais
ficam em standby e assumem quando o Lease expira (failover em ~10–15s). O
consumo das filas (`run_consumer`) continua em **todas** as réplicas.

- O ServiceAccount `jobs-worker` recebe permissão mínima sobre `leases`
  (`get`, `create`, `update`) via Role/RoleBinding.
- A eleição é configurada pelas variáveis `LEADER_ELECTION_*` no ConfigMap
  `linx-config`. `LEADER_ELECTION_ENABLED=false` preserva o comportamento
  anterior (uma execução por réplica, sem Lease).
- A identidade de cada candidato é o nome do pod (`HOSTNAME`), com fallback
  para UUID.

```bash
kubectl -n linx get lease -w                    # acompanha a troca de titular
kubectl -n linx get lease jobs-worker -o yaml   # holderIdentity atual
kubectl -n linx logs deploy/jobs-worker -c jobs-worker | grep "leader election"
# leader election: acquired / renewed / lost
```

> O `jobs_worker` sobe mesmo sem RabbitMQ no cluster: a eleição é observável
> independentemente do broker (o `wait-for-db` garante o Postgres; a espera por
> RabbitMQ é não-fatal quando a eleição está ativa). O `rabbitmq.yaml` do
> laboratório fornece um broker efêmero para os loops singleton executarem de
> fato.

## Evidências (Entrega 3 — relatório técnico)

```bash
kubectl -n linx get pods -o wide
# 2x identity-api, 3x jobs-worker, 2x jobs-status-worker,
# 3x rabbitmq (quorum), 3x redis + 3x sentinel; Postgres gerido em RDS (#454)
# (initContainers concluídos)

kubectl -n linx get endpoints identity-api
# endpoints não vazios (selector OK)

kubectl -n linx run dns-test --rm -it --image=busybox:1.36 --restart=Never -- \
  nslookup identity-api.linx.svc.cluster.local
# resolve para o ClusterIP do Service

kubectl -n linx port-forward svc/identity-api 8000:8000 &
curl -s http://localhost:8000/health

kubectl -n linx logs deploy/identity-api -c migrate --tail=5
# initContainer migrate aplica "alembic upgrade head"; o advisory lock serializa
# as duas réplicas, então apenas uma execução efetiva aparece
```

### Eleição de líder

```bash
kubectl -n linx get lease -w
# observa o holderIdentity mudar de pod ao derrubar o líder

kubectl -n linx get lease jobs-worker -o yaml
# spec.holderIdentity aponta para o pod líder atual

kubectl -n linx logs deploy/jobs-worker -c jobs-worker | grep "leader election"
# réplica líder: "acquired" + "renewed"; réplicas standby não registram "acquired"

# Sucessão: derruba apenas o pod que detém o Lease e observa outro assumir
kubectl -n linx delete pod \
  "$(kubectl -n linx get lease jobs-worker \
      -o jsonpath='{.spec.holderIdentity}')"
kubectl -n linx logs deploy/jobs-worker -c jobs-worker --tail=50 | grep "leader election"
```

Prova de exclusividade: `spec.holderIdentity` aponta para um único pod; as
réplicas standby não registram `leader election: acquired` e só a líder executa
`outbox-relay`/`job-reaper`.

### Tabela requisito → mecanismo → arquivo → evidência

| Requisito (PRD §5.5) | Mecanismo | Arquivo | Evidência |
| --- | --- | --- | --- |
| RF-040 (Nomeação) | `envelope_id` UUIDv4 | `middleware/services/routing/src/routing/envelope.py` | `test_envelope.py`, `linx_core/shared/tests/test_uuid4.py` |
| RF-041 (Consistência) | `ON CONFLICT (app_id, dev_eui, time, event_type)`; outbox ordenado por `next_attempt_at, created_at` | `client/services/telemetry_consumer/src/telemetry_consumer/db.py`, `linx_core/shared/src/linx_shared/jobs/outbox.py` | `client/services/telemetry_consumer/tests/test_db.py`, `linx_core/services/jobs_worker/tests/test_outbox_relay.py` |
| RF-042 (Resiliência) | retry/backoff (`RETRY_DELAYS_SECONDS`) | `linx_core/shared/src/linx_shared/jobs/constants.py`, `linx_core/services/jobs_worker/src/jobs_worker/processor.py` | `linx_core/services/jobs_worker/tests/test_job_processor.py` |
| Eleição de líder | `Lease` (`coordination.k8s.io/v1`) + `K8sLeaderElector` | `linx_core/shared/src/linx_shared/coordination/leader.py` | `linx_core/shared/tests/test_leader_election.py`; `kubectl get lease -w` |
| Exclusão mútua (documentada) | `pg_try_advisory_lock` / `FOR UPDATE` + lease | `linx_core/shared/src/linx_shared/db/migration_lock.py`, `linx_core/shared/src/linx_shared/jobs/repository.py` | `linx_core/shared/tests/test_migration_lock_integration.py` |

## Limpeza / reset do ambiente local

Remove apenas o que esta issue cria. O Secret local e o cluster são descartáveis;
não execute isto contra um cluster compartilhado ou com dados reais.

```bash
# 1. Remove os recursos do namespace e o namespace em si
#    (kubectl delete -k infra/kubernetes já remove o namespace via namespace.yaml)
kubectl delete -k infra/kubernetes

# 2. Remove o Secret local (nunca foi versionado; está no .gitignore)
rm -f infra/kubernetes/linx-secrets.env

# 3. Opcional: apaga o cluster local e as imagens de desenvolvimento
#    (isto remove o contexto kubectl; para voltar, rode "Criar o cluster local")
k3d cluster delete linx
docker rmi includeluisferreira/identity-api:dev \
  includeluisferreira/identity-api:dev \
  includeluisferreira/jobs-worker:dev \
  includeluisferreira/jobs-status-worker:dev
```

Se o namespace ficar preso em `Terminating` (finalizer não concluído porque o
cluster foi parado antes da limpeza), confirme que ele está vazio e force a
finalização **apenas em cluster local descartável**:

```bash
kubectl get ns linx -o json \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); d["spec"]["finalizers"]=[]; print(json.dumps(d))' \
  | kubectl replace --raw /api/v1/namespaces/linx/finalize -f -
```

Depois é só repetir o README a partir de **Criar o cluster local (k3d)**:
criar cluster → namespace/Secret → aplicar o kustomize (o cluster puxa as
imagens do Docker Hub). Se estiver em ambiente sem registry, use o fallback
offline.

## Limitações conhecidas

- O caminho padrão depende de acesso ao Docker Hub. O fallback offline com
  `docker save | ctr images import` cobre clusters sem registry, mas exige
  `imagePullPolicy: IfNotPresent` temporário e não é o fluxo normal.
- A tag `dev` é mutável e usada pelo laboratório. Para produção, fixe uma tag
  `sha-*` ou um digest em um overlay; `latest` e `dev` não são referências
  imutáveis.
- `infra/kubernetes/overlays/ecr` é um exemplo editável com placeholders; não o aplique sem
  substituir `<AWS_ACCOUNT_ID>`, `<AWS_REGION>` e `<SHORT_SHA>`.
- O load balancing de Service ClusterIP é L4 (por conexão); uma conexão gRPC
  longa fica presa a um único pod. Balanceamento por chamada exigiria headless
  service + client-side LB — fora de escopo desta issue.
- O Postgres deste manifest é efêmero (PVC sem `storageClassName`: usa a
  StorageClass padrão do cluster — `local-path` no k3s, `standard` no kind, o
  default em outros ambientes) e existe apenas para sustentar as evidências.
  Dados de produção não pertencem aqui.
- O RabbitMQ do laboratório sobe pelo `rabbitmq.yaml` (Deployment efêmero, sem
  PVC) e usa `RABBITMQ_ADMIN_USER`/`RABBITMQ_ADMIN_PASSWORD` do Secret. Em
  produção, troque por um broker gerenciado.
- ChirpStack v4 sobe em `base/chirpstack.yaml` (Postgres dedicado, HAProxy TLS
  com ALPN h2 e Service `chirpstack:8443`). Requer os Secrets
  `chirpstack-secrets` e `chirpstack-tls`; sem eles tenant/application/device
  falham no startup da API.
- O `docker-provisioner` não usa DinD/`privileged` no manifest base (#440):
  conecta-se a um Docker daemon em host/VM/nó dedicado via `DOCKER_HOST` TLS
  (Secret `docker-provisioner-docker-tls`), com mTLS gRPC (`linx-grpc-tls`) e
  Secret dedicado `docker-provisioner-secrets`; portas `8100-9100` ficam no
  host dedicado com firewall/allowlist. O overlay
  `overlays/dev-dind-rootless` é opt-in apenas para laboratório. Ver
  `docs/runbooks/docker-provisioner-runtime.md`.

## Ingestão MQTT/TLS no K3s (issue #441)

Topologia no namespace `linx`: gateways compartilhados → `chirpstack-gateway-bridge`
(UDP 1700; Basics Station opcional na 3001) → Mosquitto TLS 8883 →
`routing` → RabbitMQ vhost `/` → exchanges `linx.telemetry.<app_id>`.

### Segredos e certificados (por workload)

Nenhum segredo real é versionado; templates `.example` usam apenas placeholders
e os `.env` reais correspondentes estão no `.gitignore`.

```bash
# TLS do Mosquitto (gerar com MQTT_TLS_HOST=mosquitto.linx.svc.cluster.local)
kubectl -n linx create secret generic mosquitto-tls \
  --from-file=ca.crt=infra/configuration/mosquitto/certs/ca.crt \
  --from-file=server.crt=infra/configuration/mosquitto/certs/server.crt \
  --from-file=server.key=infra/configuration/mosquitto/certs/server.key

cp infra/kubernetes/mosquitto-secrets.example.env infra/kubernetes/mosquitto-secrets.env
cp infra/kubernetes/chirpstack-mqtt-secrets.example.env infra/kubernetes/chirpstack-mqtt-secrets.env
cp infra/kubernetes/gateway-bridge-secrets.example.env infra/kubernetes/gateway-bridge-secrets.env
cp infra/kubernetes/routing-secrets.example.env infra/kubernetes/routing-secrets.env
cp infra/kubernetes/rabbitmq-bootstrap-secrets.example.env infra/kubernetes/rabbitmq-bootstrap-secrets.env
# Preencha os valores (senhas MQTT iguais entre broker e clientes) e crie:
kubectl -n linx create secret generic mosquitto-secrets --from-env-file=infra/kubernetes/mosquitto-secrets.env
kubectl -n linx create secret generic chirpstack-mqtt-secrets --from-env-file=infra/kubernetes/chirpstack-mqtt-secrets.env
kubectl -n linx create secret generic gateway-bridge-secrets --from-env-file=infra/kubernetes/gateway-bridge-secrets.env
kubectl -n linx create secret generic routing-secrets --from-env-file=infra/kubernetes/routing-secrets.env
kubectl -n linx create secret generic rabbitmq-bootstrap-secrets --from-env-file=infra/kubernetes/rabbitmq-bootstrap-secrets.env
```

- Mosquitto: PVC RWO `mosquitto-data` com Deployment `Recreate`; initContainer
  idempotente gera `mosquitto.passwd` e `dynamic-security.json` (dynsec) com
  UID/GID `1883`/`fsGroup: 1883`. TLS key/CA em `mosquitto-tls` (`0440`).
- `control-api` recebe `MOSQUITTO_ADMIN_*` e `MOSQUITTO_TENANT_SECRET` via
  `mosquitto-secrets` (chaves específicas) para gerenciar o plugin dynsec.
- ChirpStack usa `enabled_regions=["au915_0"]` fixo e o ConfigMap
  `chirpstack-region-au915` montado em `/etc/chirpstack/region_au915_0.toml`.
- O usuário RabbitMQ `routing` é criado pelo Job `rabbitmq-routing-bootstrap`
  no vhost `/` (existente) com permissões mínimas:
  `configure/write/read = ^linx\.telemetry.*`, sem tag `management` e sem
  tocar em `amq.*`/`amq.default`. O Job usa apenas `rabbitmq-bootstrap-secrets`
  (admin + credenciais do routing), não `linx-secrets`; `RABBIT_URL` fica em
  `routing-secrets`.
- Exposição externa: Service `chirpstack-gateway-bridge` UDP 1700 `LoadBalancer`
  no base; em k3s sem suporte UDP no servicelb use o overlay `nodeport`
  (`30170/udp`). Basics Station opcional expõe `3001` via `30301/tcp` no
  overlay nodeport.

### Ordem de rollout (obrigatória)

O `base` contém apenas as allowlists (`network-policies-allowlist.yaml`); o
`default-deny` é um overlay opt-in separado para não ser aplicado por acidente
no `kubectl apply -k infra/kubernetes`.

1. Aplicar Secret(s) e `namespace.yaml`.
2. `kubectl apply -k infra/kubernetes` (workloads + allowlists, sem default-deny)
   e validar pods Ready/probes/logs.
3. Aplicar o default-deny opt-in:
   `kubectl apply -k infra/kubernetes/overlays/network-policies`.
4. Rodar `bash scripts/smoke-mqtt-ingest.sh` (TLS 8883, auth/ACL, bridge UDP
   e negação por NetworkPolicy). Confirmar em cluster que o CNI k3s
   (kube-router) aplica egress e que probes/ingress continuam funcionando.

Se o CNI não aplicar egress no seu cluster, documente a lacuna antes de
manter o default-deny; não remova as allowlists sem revisão.

### Rollback

```bash
# 1) Remover default-deny primeiro (volta ao estado permitido pelas allowlists).
kubectl delete -f infra/kubernetes/overlays/network-policies/default-deny.yaml
# 2) Remover allowlists (opcional, se necessário).
kubectl delete -f infra/kubernetes/base/network-policies-allowlist.yaml
# 3) Remover workloads/manifests da issue. Para PRESERVAR o PVC/dynsec, apague
#    os recursos por nome (evita o PVC que está no mesmo arquivo do Mosquitto):
kubectl -n linx delete job/rabbitmq-routing-bootstrap configmap/rabbitmq-routing-bootstrap
kubectl -n linx delete deployment/routing
kubectl -n linx delete deployment/chirpstack-gateway-bridge deployment/chirpstack-gateway-bridge-basicstation service/chirpstack-gateway-bridge service/chirpstack-gateway-bridge-basicstation configmap/chirpstack-gateway-bridge-config
kubectl -n linx delete deployment/mosquitto service/mosquitto configmap/mosquitto-config
kubectl -n linx delete configmap/chirpstack-region-au915
# OU, para reverter só os manifests da issue no kustomize, `git revert`
# do commit e reaplicar `kubectl apply -k infra/kubernetes`.
```

O PVC `mosquitto-data` não está incluído nos `kubectl delete ... por nome`
acima e permanece com o estado dynsec; ele só é apagado se você rodar
`kubectl delete -f infra/kubernetes/base/mosquitto.yaml` (que inclui o PVC) ou
`kubectl -n linx delete pvc/mosquitto-data` explicitamente. Os Secrets também
não são removidos; apague-os manualmente apenas se quiser descartar
credenciais.

### CI e lacunas

- `k8s-ci` valida render kustomize/overlays (allowlists no base e default-deny
  no overlay opt-in), `LOG_GROUP_NAME` por ambiente em todos os overlays e
  wrappers de prod, asserts de `enabled_regions`, vhost `/`, regex de
  permissões RabbitMQ, Secrets referenciados e ausência de `linx-secrets` nos
  novos workloads.
- `ingress-ci` valida topologia compose, K8s MQTT/NetworkPolicies/BasicStation/
  bootstrap (`scripts/check_mqtt_ingress_k8s.py`), `docker compose config`
  com env dummy e executa smoke real do Mosquitto (TLS/auth/ACL/dynsec real
  com tenant) em container.
- `messaging-ci` mantém o teste de broker único e topologia.
- Não coberto automaticamente: cluster K3s real (apply, Servicelb UDP, CNI
  egress, probes entre pods, dynsec via `control-api`). Esses itens estão no
  roteiro manual acima e no `scripts/smoke-mqtt-ingest.sh` (documentado como
  smoke manual; requer `kubectl` no cluster com o overlay de default-deny).
