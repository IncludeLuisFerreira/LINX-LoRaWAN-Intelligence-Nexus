# docker_provisioner

Serviço gRPC interno que cria, reaproveita e remove os containers Docker de
cada aplicação do LINX. É o **único** componente do plano de controle com
acesso a `/var/run/docker.sock`.

## Transporte e porta

| Item | Valor |
| ---- | ----- |
| Protocolo | gRPC (`DockerProvisioner`) |
| Porta | `50052` (somente `expose`; não publicada no host) |
| Autenticação | metadado `authorization: Bearer <PROVISIONER_SERVICE_TOKEN>` |
| Contrato | `proto/linx_docker_provisioner.proto` |

## Responsabilidades

- Provisionar (ou reaproveitar) o container de uma aplicação por `app_id`.
- Alocar porta livre no range configurado e publicá-la no host.
- Criar/reutilizar a rede bridge dedicada `linx-app-<app_id>`.
- Injetar no container apenas as variáveis da aplicação.
- Deprovisionar containers e rede da aplicação de forma idempotente.

## RPCs

| RPC | Direção | Descrição |
| --- | ------- | --------- |
| `ProvisionApplication` | `jobs_worker` → provisioner | Cria/reaproveita o container e devolve `container_id`, `port`, `network`, `image`, `status`, `created`, `mqtt_topic`. |
| `DeprovisionApplication` | `control_api` → provisioner | Remove containers com label da aplicação e a rede dedicada; devolve `network`, `removed`, `containers_removed`. |

Erros são mapeados para status gRPC: `INVALID_ARGUMENT` (`app_id` inválido),
`FAILED_PRECONDITION` (imagem ausente/container homônimo), `UNAVAILABLE`
(daemon Docker indisponível), `RESOURCE_EXHAUSTED` (sem porta livre),
`ABORTED` (múltiplos containers para o mesmo app) e `UNAUTHENTICATED`.

## Comportamento de provisionamento

1. Serializa por `app_id` (lock em processo) e procura container com a label
   `linx.application.id=<app_id>`.
2. Se existir, inicia (se preciso) e devolve os mesmos dados (idempotente).
3. Rejeita containers não gerenciados com o mesmo nome (`FAILED_PRECONDITION`).
4. Cria/reutiliza a rede bridge com labels `linx.managed-by=linx-core` e
   `linx.application.id`.
5. Sorteia uma porta no range `PROVISION_PORT_MIN`–`PROVISION_PORT_MAX`,
   consultando portas publicadas e tentando novamente em colisão.
6. Sobe `PROVISION_IMAGE` com `restart=unless-stopped`,
   `no-new-privileges:true`, `cap_drop=ALL`, rootfs `read_only`, tmpfs em
   `/tmp`, limites de CPU/RAM/PIDs, porta `PROVISION_CONTAINER_PORT` publicada
   em `PROVISION_BIND_HOST:<porta>`.
7. Containers legados sem esse perfil de isolamento são recusados com
   `FAILED_PRECONDITION`; recrie explicitamente via deprovision + reprovision.
   Detalhes de runtime/produção em `docs/runbooks/docker-provisioner-runtime.md`.

Variáveis injetadas no container do tenant:

| Variável | Origem |
| -------- | ------ |
| `APP_ID` | UUID da aplicação. |
| `APP_SERVICE_TOKEN` | Derivado de `APP_ID` + `APP_SERVICE_TOKEN_PEPPER` (HMAC). |
| `DB_PASSWORD` | Gerado por provisionamento (`secrets.token_urlsafe`); nunca retornado. |
| `MQTT_TOPIC` | `application/<app_id>/device/+/event/up` (uplink do tenant). |

O `SERVICE_TOKEN` do plano de controle **nunca** é injetado.

## Deprovisionamento

- Remove containers com `linx.managed-by=linx-core` e
  `linx.application.id=<app_id>`.
- Remove a rede `linx-app-<app_id>` somente se as labels conferem e não há
  endpoints conectados.
- Recursos ausentes não são erro (idempotente).

## Dependências

| Dependência | Uso |
| ----------- | --- |
| Docker daemon | Socket `/var/run/docker.sock` e grupo `DOCKER_GID`. |
| Imagem `PROVISION_IMAGE` | Imagem do container por aplicação. |
| `linx_shared` | Stubs gRPC e derivação de token. |

Não usa Postgres, RabbitMQ nem Redis.

## Configuração principal

| Variável | Descrição | Default |
| -------- | --------- | ------- |
| `ENVIRONMENT` | `development`/`staging`/`production`; produção exige mTLS. | `development` |
| `GRPC_HOST` / `GRPC_PORT` | Bind do servidor gRPC. | `0.0.0.0` / `50052` |
| `GRPC_TLS_CA_CERT_PATH` / `GRPC_TLS_CERT_CHAIN_PATH` / `GRPC_TLS_PRIVATE_KEY_PATH` | Certificados mTLS do servidor; obrigatórios em produção. | vazio |
| `GRPC_ALLOW_INSECURE` | Permite texto claro apenas em dev/testes (rejeitado em produção). | `false` |
| `GRPC_INSECURE_PORT` | Porta legada opcional da fase 1 do rollout (dev/staging). | `0` |
| `DOCKER_HOST` / `DOCKER_TLS_VERIFY` / `DOCKER_CERT_PATH` | Daemon Docker dedicado via TLS mútuo (`tcp://host:2376`). | — |
| `PROVISION_MEM_LIMIT` / `PROVISION_CPU_LIMIT` / `PROVISION_PIDS_LIMIT` | Limites por container tenant. | `256m` / `0.25` / `128` |
| `PROVISION_READ_ONLY_ROOTFS` / `PROVISION_TMPFS_SIZE` | Rootfs read-only e tmpfs `/tmp` (`noexec,nosuid,nodev`) do container tenant. | `true` / `16m` |
| `PROVISION_USER` | Usuário não-root explícito do container tenant. | `1000:1000` |
| `PROVISION_NETWORK_INTERNAL` / `PROVISION_EGRESS_NETWORK` | Rede da app `internal` (sem egress) e rede de egress administrativa opcional allowlisted. | `true` / vazio |
| `PROVISIONER_SERVICE_TOKEN` | Token que autentica chamadas gRPC (≥ 32 chars). | obrigatório |
| `APP_SERVICE_TOKEN_PEPPER` | Pepper HMAC do token da aplicação (≥ 32 chars, distinto dos demais). | obrigatório |
| `PROVISION_IMAGE` | Imagem do tenant. | `linx-tenant-app:latest` |
| `PROVISION_PORT_MIN` / `PROVISION_PORT_MAX` | Range de portas publicadas. | `8100` / `9100` |
| `PROVISION_BIND_HOST` | Interface de bind da porta. | `0.0.0.0` |
| `PROVISION_NETWORK_PREFIX` | Prefixo da rede por aplicação. | `linx-app` |
| `PROVISION_CONTAINER_PORT` | Porta interna do container. | `8000` |
| `DOCKER_GID` | GID dono do socket no host (Compose). | obrigatório no Compose |

`APP_SERVICE_TOKEN_PEPPER`, `PROVISIONER_SERVICE_TOKEN` e o `SERVICE_TOKEN`
do plano de controle precisam ser diferentes; o startup falha caso contrário.

## Como rodar e testar

```bash
poetry -C services/docker_provisioner install
poetry -C services/docker_provisioner run python -m docker_provisioner.server

# testes (não exigem Docker real; usam fakes)
poetry -C services/docker_provisioner run pytest
```

Healthcheck do Compose: valida o token e faz `docker.from_env().ping()`.

## Relações com outros serviços

- **jobs_worker**: chama `ProvisionApplication` durante o job.
- **control_api**: chama `DeprovisionApplication` no delete de aplicação.
- **container do tenant**: recebe `APP_ID`, `APP_SERVICE_TOKEN`, `DB_PASSWORD`
  e `MQTT_TOPIC`.

> Segurança: montar o socket Docker dá poder equivalente a root no host. Use
> apenas em ambiente controlado e mantenha a porta `50052` fora do host.
