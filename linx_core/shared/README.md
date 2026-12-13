# linx_shared

Biblioteca compartilhada **`linx_shared`** consumida por todos os serviços do
linx_core (por path dependency `../../shared`). Reúne o que era comum: models
SQLAlchemy, engine/sessão, schemas Pydantic, clientes gRPC dos contratos,
utilitários de mensageria/outbox/jobs, criptografia, logging e configuração.

Não é um serviço executável — é um pacote importado.

- Pacote: `linx_shared`
- Instalação: `poetry install` dentro de `shared/` (ou via path pelos serviços)

## Estrutura

```
shared/src/linx_shared/
├── core/
│   ├── config.py          # Settings base + require_secret/require_connection_string
│   ├── exceptions.py
│   ├── mqtt.py
│   ├── rabbitmq.py
│   └── uuid4.py
├── db/                    # engine, SessionLocal, get_db, Base, wait/migration lock
├── models/                # tenant, application(_instance), user, tenant_user,
│                          # device, job, job_outbox, api_credential,
│                          # api_request_log, webhook_endpoint, webhook_delivery
├── schemas/               # schemas Pydantic (user, tenant, device, ...)
├── grpc/                  # stubs AgentBridge e DockerProvisioner
├── jobs/                  # broker, consumer, envelope, outbox, repository,
│                          # handlers, constants
├── messaging/             # connection_manager, pika adapter, topology, policy
├── coordination/leader.py # eleição de líder (lease K8s)
├── clients/docker_provisioner.py
├── security/secrets.py
├── crypto.py              # AES-256-GCM de devices.app_key
├── api_keys.py            # hash/validação de API keys externas
├── app_service_token.py   # deriva o APP_SERVICE_TOKEN por aplicação
├── auth.py
└── logging.py             # configure_logging + request-id middleware
```

## Pontos-chave

- **`Settings` base** (`core/config.py`): carrega o `.env` único da raiz;
  `require_secret`/`require_connection_string` rejeitam placeholders
  (`change-me`, `guest:guest`, `linx:linx`, ...) para os serviços subirem
  fail-closed.
- **Models**: fonte única do schema; as migrations Alembic de cada serviço
  importam de `linx_shared.models`.
- **gRPC**: os stubs dos contratos em `proto/` são gerados **só aqui**
  (`bash scripts/gen_proto.sh`), sem cópia local nos serviços.
- **Jobs**: `linx_shared.jobs` concentra envelope, constantes de fila, outbox,
  repository e registry de handlers usados pelos workers.
- **Criptografia**: `crypto.py` (AES-256-GCM versionado) e `api_keys.py` (hash
  de chaves externas) usados por `control_api`/`identity_api`.

## Testes

```bash
cd shared
poetry run pytest
```
