# Service Discovery no k3s (issue #257)

Manifestos Kubernetes para expor `agent_bridge` e `identity_api` internamente via
CoreDNS do k3s. Namespace `linx`, aplicação via `kubectl apply -k`.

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
| `agent-bridge` | `includeluisferreira/agent-bridge:dev` |
| `jobs-worker` | `includeluisferreira/jobs-worker:dev` |
| `jobs-status-worker` | `includeluisferreira/jobs-status-worker:dev` |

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
  -t includeluisferreira/agent-bridge:dev \
  -f linx_core/services/agent_bridge/Dockerfile linx_core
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
  docker save includeluisferreira/identity-api:dev includeluisferreira/agent-bridge:dev \
    includeluisferreira/jobs-worker:dev includeluisferreira/jobs-status-worker:dev \
    | docker exec -i "$node" ctr -n k8s.io images import -
done
```

```bash
# sandbox AWS (sem registry)
docker save includeluisferreira/identity-api:dev includeluisferreira/agent-bridge:dev \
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

kubectl -n linx patch deployment agent-bridge --type=strategic -p '{
  "spec":{"template":{"spec":{
    "initContainers":[
      {"name":"wait-for-db","imagePullPolicy":"IfNotPresent"}
    ],
    "containers":[
      {"name":"agent-bridge","imagePullPolicy":"IfNotPresent"}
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
# editar linx-secrets.env; no laboratório DATABASE_URL aponta para
# postgres-0.postgres.linx.svc.cluster.local:5432 (primary)

# idempotente: pode rodar de novo sem "AlreadyExists"
kubectl create secret generic linx-secrets -n linx \
  --from-env-file=infra/kubernetes/linx-secrets.env \
  --dry-run=client -o yaml | kubectl apply -f -
```

O `--dry-run=client -o yaml` gera o Secret e o `kubectl apply` o cria ou
atualiza, sem falhar em execuções repetidas. As chaves mínimas são as do
template: `DATABASE_URL`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`,
`POSTGRES_REPLICATION_PASSWORD`, `SERVICE_TOKEN`, `PROVISIONER_SERVICE_TOKEN`,
`AGENT_SERVICE_TOKEN`, `CHIRPSTACK_API_TOKEN`,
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
(`jwt_public.pem`) vai em `JWT_PUBLIC_KEY` no ambiente do `client_agent`,
também em uma linha. O par precisa ser o mesmo nos dois serviços. Ao trocar o
par, faça rollout coordenado: tokens emitidos com a chave antiga deixam de ser
aceitos quando o agente passa a usar a nova.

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

O `postgres` do laboratório (`postgres-0.postgres.linx.svc.cluster.local`) continua no
manifest, mas os serviços usam o host definido no Secret.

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

O `agent-bridge` usa `tcpSocket` na porta 50051 para readiness e liveness, pois
não expõe HTTP. O `wait-for-db` cobre a disponibilidade inicial do banco. O
`postgres` usa `pg_isready` em readiness e liveness.

## Redis e rate limiting (#79)

O rate limiting do `identity-api` usa um Redis interno, sem exposição externa:

- Redis é Deployment/Service interno (`redis.linx.svc.cluster.local:6379`),
  sem persistência e sem NodePort.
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
rollout:

```bash
kubectl apply -f infra/kubernetes/base/redis.yaml
kubectl apply -f infra/kubernetes/base/linx-config.yaml
kubectl -n linx rollout status deploy/redis
kubectl apply -k infra/kubernetes
kubectl -n linx rollout status deploy/identity-api
```

Verificação:

```bash
kubectl -n linx exec deploy/redis -- redis-cli ping   # PONG
kubectl -n linx rollout status deploy/identity-api
kubectl -n linx exec deploy/redis -- redis-cli --scan --pattern '*identity_api*'
# as chaves reais começam com LIMITS:LIMITER/identity_api/...
```

## Logs no CloudWatch

O DaemonSet `fluent-bit` (`base/fluent-bit.yaml`) envia os logs de todos os
containers para o Log Group `/linx/k3s/containers` no CloudWatch. Ele entra no
`kubectl apply -k infra/kubernetes` junto com os demais workloads.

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
  master. O DB local fica em `/var/lib/fluent-bit` (hostPath
  `DirectoryOrCreate`).

O Terraform (Fase 2) cria o Log Group com retenção de 7 dias, o filtro de
métrica `{ $.level = "ERROR" || $.level = "CRITICAL" }`, a métrica
`LINX/Logs/ErrorCount`, o SNS e os alarmes. O manifesto do Fluent Bit não cria
nenhum desses recursos.

Verificação:

```bash
kubectl -n linx get ds fluent-bit
kubectl -n linx get pods -l app.kubernetes.io/name=fluent-bit -o wide
kubectl -n linx logs ds/fluent-bit --tail=50

aws logs describe-log-streams --region us-east-2 \
  --log-group-name /linx/k3s/containers \
  --order-by LastEventTime --descending --max-items 5

aws logs tail /linx/k3s/containers --follow --region us-east-2
```

Teste rápido: rode um pod que emite um JSON `ERROR` e procure o `service` no
Log Group (o alarme só dispara com 5 erros em 5 minutos):

```bash
kubectl -n linx run cloudwatch-log-test --rm -it --restart=Never \
  --image=busybox:1.36 -- \
  sh -c 'echo "{\"level\":\"ERROR\",\"service\":\"log-test\",\"message\":\"teste\"}"'

aws logs filter-log-events --region us-east-2 \
  --log-group-name /linx/k3s/containers \
  --filter-pattern '{ $.service = "log-test" }' \
  --query 'events[].message' --output text
```

Troubleshooting:

| Sintoma | Causa provável |
| --- | --- |
| Log Group inexistente | `terraform apply` não rodou ou o nome não é `/linx/k3s/containers`. |
| Sem streams | DaemonSet sem pods prontos, imagem não puxou ou ConfigMap não montou. |
| `AccessDenied` no log do Fluent Bit | Instance profile/IMDSv2 ausente no nó; valide a role `linx-k3s-node`. |
| `level` não aparece | App sem `LOG_FORMAT=json` ou parser `json` com problema; veja `parsers.conf`. |
| `CrashLoopBackOff` | Erro de sintaxe no `fluent-bit.conf`/`parsers.conf` ou hostPath inacessível. |

Detalhes de comandos, filtros, alarmes e SNS em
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
  - name: includeluisferreira/agent-bridge
    newName: <AWS_ACCOUNT_ID>.dkr.ecr.<AWS_REGION>.amazonaws.com/agent-bridge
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
30080. Ele é pré-requisito para o ALB opt-in do Terraform (`enable_alb = true`),
cujo target group aponta para essa porta:

```bash
kubectl apply -k infra/kubernetes/overlays/nodeport
```

Sem esse overlay, o ALB sobe mas os targets ficam unhealthy no health check
`/health`.

## mTLS gRPC opt-in (`agent-bridge`)

Por padrão o `agent-bridge` sobe **sem TLS** (canal gRPC em texto claro). O
overlay `infra/kubernetes/overlays/mtls` habilita mTLS no servidor e **não** é
o default: ativá-lo quebra qualquer cliente que não apresente certificado
assinado pela mesma CA.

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
kubectl apply -k infra/kubernetes/overlays/mtls
kubectl -n linx rollout status deployment/agent-bridge
```

O patch monta o Secret `linx-grpc-tls` em `/certs` (somente leitura) e define:

| Variável | Valor |
| --- | --- |
| `GRPC_CERT_CHAIN_PATH` | `/certs/server.crt` |
| `GRPC_PRIVATE_KEY_PATH` | `/certs/server.key` |
| `GRPC_CA_CERT_PATH` | `/certs/ca.crt` |

O SAN do certificado do servidor inclui `agent_bridge`, `agent-bridge`,
`localhost` e `127.0.0.1`, então clientes dentro do cluster podem conectar em
`agent-bridge.linx.svc.cluster.local:50051`.

**Clientes:** cada `client_agent` precisa receber `certs/grpc/client/client.crt`,
`certs/grpc/client/client.key` e `certs/grpc/ca/ca.crt` por um canal seguro e
configurar `GRPC_CLIENT_CERT_PATH`, `GRPC_CLIENT_KEY_PATH` e
`GRPC_CA_CERT_PATH`. Clientes sem certificado passam a falhar no handshake TLS.

Rollback:

```bash
# remove volume/env do overlay e volta ao canal plaintext do base
kubectl apply -k infra/kubernetes
# alternativa: kubectl -n linx rollout undo deployment/agent-bridge
```

Rotação de certificados: regenere com `FORCE=1 bash scripts/gen-grpc-certs.sh`,
rode novamente o script do Secret e reinicie o deployment (o servidor carrega
o certificado no startup):

```bash
kubectl -n linx rollout restart deployment/agent-bridge
```

Valide a renderização sem aplicar:

```bash
kubectl kustomize infra/kubernetes/overlays/mtls >/dev/null
```

## Publicação das imagens (GitHub Actions)

Quatro workflows publicam as imagens a partir de `develop` e `main`, além de
`workflow_dispatch` manual:

| Workflow | Publica |
| --- | --- |
| `.github/workflows/publish-identity-api-image.yml` | `includeluisferreira/identity-api` |
| `.github/workflows/publish-agent-bridge-image.yml` | `includeluisferreira/agent-bridge` |
| `.github/workflows/publish-jobs-worker-image.yml` | `includeluisferreira/jobs-worker` |
| `.github/workflows/publish-jobs-status-worker-image.yml` | `includeluisferreira/jobs-status-worker` |

Todos chamam o workflow reutilizável
`.github/workflows/publish-linx-core-image.yml`.

### Matriz de paths

| Caminho alterado | `identity-api` | `agent-bridge` | `jobs-worker` | `jobs-status-worker` |
| --- | --- | --- | --- | --- |
| `linx_core/services/identity_api/**` | sim | não | não | não |
| `linx_core/services/agent_bridge/**` | não | sim | não | não |
| `linx_core/services/jobs_worker/**` | não | não | sim | não |
| `linx_core/services/jobs_status_worker/**` | não | não | não | sim |
| `linx_core/shared/**` | sim | sim | sim | sim |
| `linx_core/alembic.ini` | sim | não | não | não |
| `.github/workflows/publish-identity-api-image.yml` | sim | não | não | não |
| `.github/workflows/publish-agent-bridge-image.yml` | não | sim | não | não |
| `.github/workflows/publish-jobs-worker-image.yml` | não | não | sim | não |
| `.github/workflows/publish-jobs-status-worker-image.yml` | não | não | não | sim |
| `.github/workflows/publish-linx-core-image.yml` | sim | sim | sim | sim |
| Demais paths (frontend, docs, routing, middleware etc.) | não | não | não | não |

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
kubectl -n linx rollout undo deployment/agent-bridge
kubectl -n linx rollout status deployment/identity-api
kubectl -n linx rollout history deployment/identity-api
```

Prefira, porém, fixar uma tag imutável `sha-*` ou um digest em um overlay e
reaplicá-lo. Isso é reproduzível e não depende da tag mutável `dev`:

```yaml
images:
  - name: includeluisferreira/identity-api
    newTag: sha-<SHORT_SHA>
  - name: includeluisferreira/agent-bridge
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
# 2x agent-bridge, 2x identity-api, 3x jobs-worker, 2x jobs-status-worker,
# 1x rabbitmq, 1x redis, postgres-0 + postgres-1, todos Running
# (initContainers concluídos)

kubectl -n linx get endpoints agent-bridge identity-api
# endpoints não vazios (selector OK)

kubectl -n linx run dns-test --rm -it --image=busybox:1.36 --restart=Never -- \
  nslookup agent-bridge.linx.svc.cluster.local
# resolve para o ClusterIP do Service

kubectl -n linx run dns-test --rm -it --image=busybox:1.36 --restart=Never -- \
  nslookup identity-api.linx.svc.cluster.local

kubectl -n linx port-forward svc/agent-bridge 50051:50051 &
# o servidor não habilita reflection; informe o proto local ao grpcurl:
grpcurl -plaintext -import-path proto -proto linx_agent.proto localhost:50051 list
# lista o serviço linx.AgentBridge do proto/linx_agent.proto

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
  includeluisferreira/agent-bridge:dev \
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
- ChirpStack não existe neste cluster; `CHIRPSTACK_HOST: localhost:8080` aponta
  para o próprio pod. Operações de tenant/application/device que chamam o
  ChirpStack vão falhar até que `CHIRPSTACK_HOST` aponte para um host real.
