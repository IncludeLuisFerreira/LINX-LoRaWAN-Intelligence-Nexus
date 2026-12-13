# Testes de integração

Testes ponta-a-ponta que exercitam os **serviços reais** em containers. O
objetivo é validar os contratos entre camadas (MQTT → roteamento → RabbitMQ →
consumidor → TimescaleDB → REST/WebSocket), não substituir os testes unitários
de cada serviço.

```
tests/
└── integration/
    ├── pyproject.toml       # dependências compartilhadas (pytest, pika, pyjwt, ...)
    ├── poetry.lock
    ├── run.sh               # instala deps e roda o pytest (sobe/derruba a stack)
    ├── README.md
    └── telemetry/           # suíte de telemetria ponta-a-ponta
        ├── README.md
        ├── conftest.py      # fixtures: sobe a stack, publica e valida
        ├── docker-compose.stack.yml
        ├── test.env         # credenciais determinísticas (somente teste)
        ├── test_telemetry_pipeline.py
        └── test_mqtt_tls.py
```

## Como rodar

Requisitos: Docker em execução e Poetry no PATH.

```bash
make integration            # atalho na raiz do repositório
# ou
tests/integration/run.sh
# ou
poetry -C tests/integration run pytest
```

O `run.sh`:

1. valida que `poetry` e o daemon Docker estão disponíveis;
2. instala as dependências (`poetry install`);
3. executa `pytest` a partir de `tests/integration`.

Flags extras são repassadas ao pytest:

```bash
tests/integration/run.sh -k mqtt      # apenas os testes de TLS
tests/integration/run.sh telemetry    # apenas a suíte de telemetria
```

## Montagem da stack

Cada suíte vive em sua subpasta com o `conftest.py` que sobe a stack do tipo.
A suíte de telemetria usa a seguinte composição:

| Serviço | Origem |
| --- | --- |
| Mosquitto (TLS) | `infra/docker-compose.yml` |
| RabbitMQ | `infra/docker-compose.base.yml` |
| `routing` | build de `middleware/services/routing/Dockerfile` |
| `telemetry_consumer` | build de `client/services/telemetry_consumer/Dockerfile` |
| TimescaleDB | imagem pública + `client/db/schema.sql` |

Princípios:

- **Serviços reais:** as imagens vêm dos Dockerfiles de produção; o compose de
  teste (`docker-compose.stack.yml`) apenas declara a montagem, sem alterar os
  composes da aplicação.
- **Isolamento:** rede (`lynx-it-network`, parametrizada por `LINX_NETWORK`),
  projeto Compose, portas e volumes próprios. O ambiente de desenvolvimento não
  é tocado.
- **Certificados:** a CA/certificado do Mosquitto é gerada automaticamente por
  `infra/scripts/gen-mosquitto-certs.sh` se ainda não existir.
- **Portas canônicas:** `test.env` repete o mapa de portas de dev/produção
  (`RABBITMQ_AMQP_PORT=5672`, `RABBITMQ_MGMT_PORT=15672`,
  `MQTT_HOST_PORT=8883`). Por isso a suíte **não roda ao mesmo tempo** que uma
  stack de dev usando os mesmos serviços.
- **Diagnóstico:** se um container não subir, o `conftest` aborta listando o
  serviço fora do ar e como inspecionar os logs.

## O que é coberto

| Suíte | Caminho feliz | Casos negativos |
| --- | --- | --- |
| `telemetry` | Uplink MQTT → `routing` → RabbitMQ → `telemetry_consumer` → TimescaleDB, REST `/telemetry` e WebSocket `/ws/telemetry/{app_id}`; envelope AMQP; deduplicação e DLQ. | MQTT plaintext na 1883 recusado; CA não confiável; hostname fora do SAN; payload inválido não persiste. |

O WebSocket usa ticket JWT RS256 `type=ws`; a suíte gera um par RSA efêmero em
memória e injeta a chave pública no `telemetry_consumer` via compose (nada é
escrito em disco). O REST é autenticado por `X-Service-Token`.

## Relação com outros testes

| Tipo | Onde | Framework |
| --- | --- | --- |
| Aplicação (unidade/integração de serviço) | `linx_core/**/tests`, `client/**/tests`, `middleware/**/tests` | `pytest` |
| Integração ponta-a-ponta | `tests/integration/` | `pytest` |
| Ferramentas de repositório | `scripts/tests/` | `unittest` (stdlib) |

Mais detalhes da suíte de telemetria:
[`tests/integration/telemetry/README.md`](integration/telemetry/README.md).
