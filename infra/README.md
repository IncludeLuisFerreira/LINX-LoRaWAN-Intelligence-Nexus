# Infraestrutura (`infra/`)

Infraestrutura base do LINX: stack LoRaWAN do [ChirpStack](https://www.chirpstack.io)
v4 em Docker Compose, broker compartilhado (RabbitMQ), configuração do Mosquitto
com TLS e autenticação, manifestos Kubernetes (kustomize) e o cluster K3s
provisionado em Terraform.

```
infra/
├── docker-compose.yml        # stack ChirpStack v4 (Network Server + Gateways + MQTT + Postgres/Redis)
├── docker-compose.base.yml   # base de dev: PostgreSQL 15 + Redis + Mosquitto + RabbitMQ
├── .env.example              # credenciais/portas de dev (copiar para .env)
├── configuration/
│   ├── chirpstack/           # chirpstack.toml + region_*.toml (todas as regiões)
│   ├── chirpstack-gateway-bridge/  # bridge UDP + bridges Basics Station por região
│   ├── mosquitto/            # mosquitto.conf, ACL, passwd (gerado) e certs (gerado)
│   └── postgresql/initdb/    # extensões do Postgres do ChirpStack
├── scripts/                  # certificados MQTT/gRPC e sync de segredos
├── kubernetes/               # manifestos kustomize + overlays (ver README próprio)
├── terraform/                # VPC, EC2/K3s, IAM, CloudWatch, ALB, Cognito (ver README próprio)
├── backup/Dockerfile         # imagem do CronJob de backup do PostgreSQL
└── Makefile                  # import-device-profiles
```

Documentação relacionada:

- [`kubernetes/README.md`](kubernetes/README.md) — namespace, Secrets, overlays,
  mTLS, logs no CloudWatch e deploy dos manifests.
- [`terraform/README.md`](terraform/README.md) — variáveis, backend S3, SSM,
  ALB, site estático e Cognito.
- [`docs/devops/deploy-passo-a-passo.md`](../docs/devops/deploy-passo-a-passo.md)
  — passo a passo de infra + deploy.

---

## Stacks Docker Compose

O repositório separa a infraestrutura em dois composes. Ambos usam a rede
externa `linx-network`, criada por [`scripts/bootstrap-network.sh`](../scripts/bootstrap-network.sh)
(nome parametrizável por `LINX_NETWORK`).

| Compose | Conteúdo | Portas publicadas |
| --- | --- | --- |
| `infra/docker-compose.yml` | `chirpstack` (v4), `chirpstack-gateway-bridge` (UDP), `chirpstack-gateway-bridge-basicstation`, `chirpstack-rest-api`, `postgres:14-alpine`, `redis:7-alpine`, `mosquitto:2` (TLS) e os one-shots `mosquitto-init`/`mosquitto-dynsec-init`. | `8080` (UI/API), `8090` (REST API), `1700/udp` (Semtech UDP), `3001` (Basics Station), `127.0.0.1:8883` (MQTT TLS). |
| `infra/docker-compose.base.yml` | Base de dev: `postgres:15-alpine`, `redis:7-alpine`, `mosquitto:2` (TLS) + `mosquitto-dynsec-init`, `rabbitmq:3-management-alpine`. | `5432`, `6379`, `127.0.0.1:8883`, `127.0.0.1:5672` (AMQP) e `127.0.0.1:15672` (management). |

Os targets do `Makefile` da raiz encapsulam os composes:
`make up`/`up-infra`, `make up-base`, `make up-core`, `make up-client`.
`make up-core` e `make up-client` assumem o broker e a rede do `make up-base`.

### Variáveis de ambiente

Copie [`infra/.env.example`](.env.example) para `infra/.env` (ignorado pelo
git). O compose falha de forma explícita quando uma credencial obrigatória está
ausente — não há fallback silencioso para placeholder em produção.

| Variável | Obrigatória | Uso |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | sim (stack ChirpStack) | Senha do PostgreSQL do ChirpStack. |
| `MQTT_CHIRPSTACK_USER` / `MQTT_CHIRPSTACK_PASSWORD` | sim | Identidade do ChirpStack/bridges no Mosquitto (ACL `application/#` e `au915_0/#`). |
| `MQTT_ROUTING_USER` / `MQTT_ROUTING_PASSWORD` | sim | Identidade do `routing` (somente subscribe em `application/#`). |
| `MQTT_HEALTHCHECK_USER` / `MQTT_HEALTHCHECK_PASSWORD` | sim | Identidade do healthcheck (`$SYS/broker/uptime`). |
| `MQTT_ADMIN_USER` / `MQTT_ADMIN_PASSWORD` | sim (dynsec) | Admin do plugin Dynamic Security, usado pelo `control_api` para clients por tenant. Senha com >= 16 caracteres. |
| `MOSQUITTO_TENANT_SECRET` | sim | Segredo para derivar a senha MQTT de cada tenant (mesmo valor no `control_api`). |
| `RABBITMQ_ADMIN_USER` / `RABBITMQ_ADMIN_PASSWORD` | sim (base) | Credenciais do RabbitMQ (mesmos valores em `linx_core/.env`). |
| `RABBITMQ_AMQP_PORT`, `RABBITMQ_MGMT_PORT`, `MQTT_HOST_PORT` | não | Mapa canônico de portas do host. |

> `MQTT_ADMIN_PASSWORD` e `MOSQUITTO_TENANT_SECRET` devem ter >= 16 caracteres
> e nunca ser placeholders conhecidos. Gere com `openssl rand -base64 24` (admin)
> e `openssl rand -base64 32` (tenant).

---

## Stack ChirpStack v4

O `docker-compose.yml` é uma stack completa do ChirpStack v4 para
desenvolvimento/homologação. Em produção, revise as credenciais, o volume e a
exposição de portas.

### Regiões e gateways

A configuração habilita várias regiões (`configuration/chirpstack/chirpstack.toml`,
`enabled_regions`) e cada `region_XXX.toml` define o `topic_prefix` usado pelo
Gateway Bridge. O stack sobe duas instâncias do bridge:

- **Semtech UDP Packet Forwarder** — porta `1700/udp`, prefixo MQTT `au915_0`;
- **Basics Station** — porta `3001`, configuração
  `chirpstack-gateway-bridge-basicstation-au915_0.toml`.

Para trocar a região, ajuste os `INTEGRATION__MQTT__*_TOPIC_TEMPLATE` do bridge
UDP no compose e o arquivo `-c` do bridge Basics Station. O prefixo precisa
casar com o `topic_prefix` do `region_XXX.toml` correspondente.

### MQTT com TLS e autenticação

O broker Mosquitto escuta **somente** em `8883` (TLS), publicado em loopback
(`127.0.0.1:${MQTT_HOST_PORT:-8883}`). O listener plaintext `1883` foi removido:
conexões sem TLS são recusadas. ChirpStack, os dois bridges e o `routing`
conectam com `ssl://mosquitto:8883` e validam o servidor contra `ca.crt`.
`allow_anonymous false` + `password_file` + ACL estão em vigor.

Antes do primeiro `docker compose up`, gere a CA e o certificado do servidor:

```bash
infra/scripts/gen-mosquitto-certs.sh
# opcional: MQTT_TLS_HOST=<ip-ou-hostname-publico> infra/scripts/gen-mosquitto-certs.sh
```

O script grava `configuration/mosquitto/certs/{ca.crt,server.crt,server.key}` e
a chave privada da CA em `configuration/mosquitto/private/ca.key` (ambos
ignorados pelo git). Somente `ca.crt` é montado nos clientes; a `ca.key` nunca
entra em container. É idempotente — use `FORCE=1` para regenerar.

Para produção (ou para não gerar o `passwd` no primeiro boot), gere os hashes e
o estado do plugin Dynamic Security:

```bash
MQTT_CHIRPSTACK_PASSWORD=... MQTT_ROUTING_PASSWORD=... \
  MQTT_HEALTHCHECK_PASSWORD=... infra/scripts/gen-mosquitto-passwd.sh
MQTT_ADMIN_PASSWORD=... infra/scripts/gen-mosquitto-dynsec.sh
```

Os serviços one-shot `mosquitto-init` e `mosquitto-dynsec-init` do compose
fazem o equivalente em dev, de forma idempotente (só criam se o arquivo não
existe). Nenhum hash/segredo é versionado.

Smoke test a partir do host:

```bash
# falha: não há listener plaintext na 1883
mosquitto_sub -h 127.0.0.1 -p 1883 -t '#'

# funciona (use uma identidade do mosquitto.passwd)
mosquitto_sub -h localhost -p 8883 \
  --cafile infra/configuration/mosquitto/certs/ca.crt \
  -u chirpstack -P '<senha>' -t '#'
```

### Persistência

PostgreSQL e Redis usam volumes nomeados (`postgresqldata`, `redisdata` no
stack ChirpStack; `*_base` no stack base). O Redis do ChirpStack usa snapshots
(`--save 300 1 --save 60 100`); o Redis do `linx_core` é efêmero.

### Importar device profiles (opcional)

```bash
make -C infra import-device-profiles
# ou, com caminho alternativo:
make -C infra import-device-profiles DEVICE_PROFILES_DIR=/caminho/chirpstack-device-profiles
```

O alvo executa o comando `import-device-profiles` do ChirpStack contra o
diretório local (o repositório de device profiles não é vendorizado).

### Acesso

| Serviço | URL/porta |
| --- | --- |
| ChirpStack UI/API | <http://localhost:8080> |
| ChirpStack REST API | <http://localhost:8090> |
| Gateway Bridge UDP | `localhost:1700/udp` |
| Gateway Bridge Basics Station | `localhost:3001` |
| MQTT TLS | `localhost:8883` |

Troque a senha do admin do ChirpStack no primeiro acesso.

---

## Scripts de infraestrutura

| Script | Uso |
| --- | --- |
| `scripts/gen-mosquitto-certs.sh` | Gera CA e certificado TLS do Mosquitto (`MQTT_TLS_HOST`, `FORCE=1`). |
| `scripts/gen-mosquitto-passwd.sh` | Gera `mosquitto.passwd` com as identidades da ACL. |
| `scripts/gen-mosquitto-dynsec.sh` | Inicializa `configuration/mosquitto/data/dynamic-security.json` (admin do plugin). |
| `scripts/create-grpc-tls-secret.sh` | Cria/atualiza o Secret `linx-grpc-tls` a partir de `certs/grpc/`. |
| `scripts/sync-linx-secrets-from-ssm.sh` | Sincroniza `/linx/app-secrets` do SSM para o Secret `linx-secrets` no namespace `linx`. |

Os dois últimos exigem `kubectl` configurado e o namespace `linx` existente;
`sync-linx-secrets-from-ssm.sh` usa o instance profile do nó no cluster AWS.
Detalhes em [`kubernetes/README.md`](kubernetes/README.md) e
[`terraform/README.md`](terraform/README.md).

---

## Kubernetes e Terraform

- `kubernetes/` — namespace `linx`, ConfigMap `linx-config`, Secrets
  (`linx-secrets`, `linx-jwt-secret`, `linx-app-key-secret`,
  `linx-control-secrets`, `chirpstack-secrets`, `chirpstack-tls`), Deployments
  dos serviços do plano de controle, ChirpStack, Postgres/Redis/RabbitMQ,
  Fluent Bit e overlays (`dockerhub`, `ecr`, `nodeport`, `platform`).
  Aplique com `kubectl apply -k infra/kubernetes`.
- `terraform/` — VPC, master + workers K3s em EC2, IAM de menor privilégio,
  token no SSM, CloudWatch/SNS, ALB opt-in, bucket de backup, site estático no
  CloudFront e Cognito. Estado remoto em S3 com `use_lockfile`.

---

## Limitações

- O compose do ChirpStack é um ponto de partida de desenvolvimento; produção
  exige revisão de credenciais, recursos, backup e exposição de rede.
- As portas do broker (RabbitMQ/Mosquitto) são publicadas em loopback; o acesso
  externo deve passar por proxy/ALB, não por exposição direta.
- O RabbitMQ é único e compartilhado (ver
  [`docs/devops/messaging-runbook.md`](../docs/devops/messaging-runbook.md)).
- O Postgres do laboratório no Kubernetes é efêmero; produção usa banco
  gerenciado.
