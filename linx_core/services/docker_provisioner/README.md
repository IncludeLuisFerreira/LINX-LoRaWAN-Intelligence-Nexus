# docker_provisioner

Serviço gRPC interno que **cria e remove containers Docker por aplicação**. É o
**único** serviço do linx_core que monta `/var/run/docker.sock` (poder
equivalente a root no host — use apenas em ambiente controlado). Também é usado
no delete de aplicações para desprovisionar container e rede.

- Pacote: `docker_provisioner`
- Porta gRPC: `50052` (`expose`, nunca `ports`)
- Contrato: `proto/linx_docker_provisioner.proto` (stubs em `linx_shared.grpc`)

## Estrutura

```
docker_provisioner/
├── Dockerfile
├── pyproject.toml
├── src/docker_provisioner/
│   ├── server.py           # servidor gRPC + autenticação Bearer
│   ├── docker_service.py   # provision/deprovision, portas, redes
│   └── config.py           # DockerProvisionerSettings
└── tests/
```

## RPCs

| RPC | Direção | Uso |
| --- | ------- | --- |
| `ProvisionApplication` | jobs_worker → provisioner | Cria/reaproveita o container e devolve `container_id`/`port`/rede. |
| `DeprovisionApplication` | control_api → provisioner | Remove container e rede dedicada no delete da aplicação. |

Toda chamada exige metadado `authorization: Bearer <PROVISIONER_SERVICE_TOKEN>`.
O startup rejeita tokens placeholder, <32 chars e exige que o
`APP_SERVICE_TOKEN_PEPPER` difira de `PROVISIONER_SERVICE_TOKEN` e do
`SERVICE_TOKEN` do plano de controle.

## Comportamento do provisionamento

- Reaproveita o container existente com label `linx.application.id`.
- Cria/reaproveita a rede bridge `linx-app-<app_id>` (prefixo configurável).
- Sorteia porta no range `8100–9100` (`secrets.SystemRandom`), consulta portas
  publicadas e re-tenta em colisão.
- Sobe `PROVISION_IMAGE` em `<bind>:<porta>`.
- Injeta `APP_ID`, `APP_SERVICE_TOKEN` (derivado do `app_id`), `DB_PASSWORD` e
  `MQTT_TOPIC` — nunca o `SERVICE_TOKEN` do plano de controle.

## Configuração

| Variável | Default | Uso |
| -------- | ------- | --- |
| `GRPC_HOST` / `GRPC_PORT` | `0.0.0.0` / `50052` | Bind do servidor gRPC. |
| `PROVISIONER_SERVICE_TOKEN` | — | Token que autentica o gRPC (obrigatório). |
| `APP_SERVICE_TOKEN_PEPPER` | — | Pepper que deriva o `APP_SERVICE_TOKEN` por app. |
| `PROVISION_IMAGE` | `linx-tenant-app:latest` | Imagem provisionada por aplicação. |
| `PROVISION_PORT_MIN` / `PROVISION_PORT_MAX` | `8100` / `9100` | Range de portas no host. |
| `PROVISION_BIND_HOST` | `0.0.0.0` | Interface de bind da porta publicada. |
| `PROVISION_NETWORK_PREFIX` | `linx-app` | Prefixo da rede por aplicação. |
| `PROVISION_CONTAINER_PORT` | `8000` | Porta interna do container. |

No Compose, `group_add: ${DOCKER_GID}` deve casar com o GID do socket
(`stat -c '%g' /var/run/docker.sock`).

## Execução

```bash
poetry install
poetry run python -m docker_provisioner.server      # host: :50052
```

## Testes

```bash
poetry run pytest    # não exige Docker real (cliente Docker é mockado)
```
