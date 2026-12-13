# Scripts de repositório

Ferramentas operacionais e guardas de CI do monorepo LINX. Nenhum script aqui
faz parte do runtime dos serviços: eles automatizam bootstrap local, geração de
stubs/certificados, backup/restore e verificações estáticas executadas em CI.

> Scripts de infraestrutura (certificados do Mosquitto, segredos do k3s) ficam
> em [`infra/scripts/`](../infra/scripts/) e não neste diretório.

## Visão geral

| Script | O que faz |
| --- | --- |
| `bootstrap-network.sh` | Cria (idempotente) a rede Docker compartilhada `linx-network` usada por todos os stacks. Aceita um nome alternativo como argumento ou via `LINX_NETWORK`. |
| `gen_proto.sh` | Gera os stubs Python gRPC de `proto/linx_agent.proto` e `proto/linx_docker_provisioner.proto` em `linx_core/shared/src/linx_shared/grpc`, corrigindo os imports para relativos. Requer `grpcio-tools` (Poetry em `linx_core/shared`). |
| `gen-grpc-certs.sh` | Gera CA, certificado do servidor (`control_api`) e par de cliente para mTLS gRPC em `certs/grpc/` (ignorado pelo git). `FORCE=1` regenera; variáveis `GRPC_CERT_DIR`, `GRPC_SERVER_HOST`, `GRPC_CLIENT_NAME`. |
| `dev-stack.sh` | Sobe a stack local ponta-a-ponta do produto em um comando: login local, cadastro de tenant/aplicação/dispositivo, telemetria e credenciais de integração. Subcomandos `up`, `down`, `status`, `logs`, `seed`, `bind-app`, `simulate`, `smoke`. |
| `backup.sh` | Dump diário do PostgreSQL do plano de controle para S3 (`s3://<bucket>/<prefix>/linx-<UTC>.dump`, formato custom). Usado pelo CronJob `postgres-backup`. Retenção via lifecycle do bucket (Terraform). |
| `restore-test.sh` | Restore-test do dump: cria um banco temporário, restaura, valida tabelas/revisão Alembic e dropa o banco. Nunca escreve no banco de origem. |
| `publish_tenant_app_image.sh` | Build/publicação da imagem `linx-tenant-app` (Docker Hub ou ECR), com smoke test e `--build-only`. |
| `docker_install.sh` | Instala Docker Engine + Compose plugin em Ubuntu via repositório oficial (bootstrap de host). |
| `update_progress.py` | Regenera `PROGRESS.md` a partir das issues do GitHub (`gh` autenticado), agrupadas por sprint. |
| `check_messaging_topology.py` | Guarda estática da topologia de mensageria: um único broker RabbitMQ, definido em `infra/docker-compose.base.yml`, rede `linx-network` externa e sem `RABBITMQ_DEFAULT_*` fora da base. |
| `check_mocks_disabled.py` | Guarda de CI que rejeita `VITE_ENABLE_MOCKS` truthy em `.env`, Dockerfile, compose, nginx e workflows. |
| `check_security_headers.py` | Guarda de CI dos headers dos nginx de borda (CSP, Permissions-Policy e HSTS apenas em TLS). |
| `check_mocks_disabled.sh` | Wrapper shell do checker Python (usado pelo CI). |
| `check-security-headers.sh` | Wrapper shell do checker Python de headers. |

## Uso

Todos os scripts assumem a raiz do repositório como diretório de trabalho
(ou calculam a raiz a partir de `BASH_SOURCE`).

```bash
# rede compartilhada antes de subir qualquer stack
bash scripts/bootstrap-network.sh

# stubs gRPC (após mudar proto/)
bash scripts/gen_proto.sh

# stack local completa
scripts/dev-stack.sh up
scripts/dev-stack.sh status
scripts/dev-stack.sh down

# guardas de CI (rodam sobre o repositório inteiro)
python3 scripts/check_messaging_topology.py
scripts/check_mocks_disabled.sh
scripts/check-security-headers.sh

# backup e restore-test
DATABASE_URL=postgresql://... BACKUP_S3_BUCKET=linx-backups-xxxx \
  scripts/backup.sh
RESTORE_DATABASE_URL=postgresql://... \
  scripts/restore-test.sh s3://linx-backups-xxxx/postgres/linx-....dump
```

### `dev-stack.sh`

O caminho mais rápido para usar o produto localmente:

```bash
scripts/dev-stack.sh up        # valida .env, sobe os stacks e seeda o admin
scripts/dev-stack.sh smoke     # health + login + uplink simulado
scripts/dev-stack.sh logs      # segue os logs (serviço opcional)
scripts/dev-stack.sh simulate <dev_eui> <app_id>
scripts/dev-stack.sh down      # volumes só com --volumes
```

Variáveis principais: `LINX_NETWORK`, `LINX_FRONTEND_PORT` (8088),
`LINX_DEV_STATE_DIR`, `DEV_ADMIN_EMAIL`, `DEV_ADMIN_PASSWORD`,
`VITE_DEV_LOGIN`.

Limitações conhecidas do stack local: `integration_edge` e `telemetry_edge`
dependem de `timescaledb-central`, que ainda não existe em nenhum compose;
criar credenciais de integração pela UI funciona, mas `/api/v1/ext/v1/*` não é
atendido localmente.

## Testes das ferramentas

Os testes das ferramentas usam **`unittest` da stdlib** (sem Poetry, Docker ou
rede) e ficam em [`scripts/tests/`](tests/):

```bash
python3 -m unittest discover -s scripts/tests -t . -v
```

Cobrem o backup (`test_backup_script.py`), o restore-test
(`test_restore_test_script.py`) e a topologia de mensageria
(`test_check_messaging_topology.py`).

## Dependências

| Arquivo | Uso |
| --- | --- |
| `requirements-tools.txt` | Checkers de CI (`PyYAML` para o checker de topologia). |
| `requirements-e2e.txt` | `test_isolation.py` em modo real (`httpx`, `paho-mqtt`, `pika`). |

## Scripts de teste de isolamento (E2E)

`test_isolation.py` e `test_isolation_smoke.py` validam o isolamento
multi-tenant em três camadas (leitura por app, broker RabbitMQ/MQTT e rotas do
`identity_api`). O modo real exige a stack no ar e os tokens de serviço; o modo
`--dry-run` roda sem infraestrutura. `test_isolation_smoke.py` exercita apenas
as funções puras e pode ser executado com `python3` puro.
