# Tenant App — container mínimo provisionado

Imagem Docker mínima provisionada **por aplicação** pelo docker_provisioner do
Linx Core. Serve como alvo de validação do fluxo de provisionamento (issue
#58), sem subir o runtime completo do tenant
([`telemetry_consumer`](../services/telemetry_consumer/README.md) +
[`frontend`](../frontend/README.md)).

Não persiste telemetria e não expõe WebSocket: só prova que o container recebeu
o `APP_ID`, o tópico MQTT, a senha do banco e o token exclusivo da aplicação.

## Transporte e porta

| Item | Valor |
| ---- | ----- |
| Protocolo | HTTP/1.1 (Uvicorn) |
| Porta | `8000` (`EXPOSE 8000`) |
| Healthcheck | `GET /health` a cada 30s (definido no Dockerfile) |

## Endpoints

| Método | Rota | Autenticação | Descrição |
| ------ | ---- | ------------ | --------- |
| `GET` | `/health` | pública | `{"status":"ok","app_id":"<APP_ID>"}`; usado pelo healthcheck. |
| `GET` | `/info` | `X-Service-Token: <APP_SERVICE_TOKEN>` | Devolve `app_id`, `mqtt_topic` e `db_password_configured` (booleano). |

`/info` responde `503` quando `APP_SERVICE_TOKEN` não está configurado e `401`
para token ausente/errado. O token é comparado em tempo constante e é exclusivo
da aplicação (derivado do `APP_ID` pelo provisioner), portanto não abre o plano
de controle. `DB_PASSWORD` nunca é devolvido.

## Configuração

| Variável | Uso |
| -------- | --- |
| `APP_ID` | UUID da aplicação, retornado em `/health` e `/info`. |
| `MQTT_TOPIC` | Tópico de uplink do tenant. |
| `APP_SERVICE_TOKEN` | Token exclusivo da aplicação, validado em `/info`. |
| `DB_PASSWORD` | Senha efêmera gerada pelo provisioner; só o booleano de presença é exposto. |

As variáveis são lidas do ambiente a cada request (`os.getenv`), sem arquivo
`.env`.

## Build e execução

```bash
docker build -t linx-tenant-app:latest client/tenant_app
# ou, na raiz:
make build-tenant-image
```

```bash
docker run --rm -p 8000:8000 \
  -e APP_ID=check-app \
  -e MQTT_TOPIC='application/check-app/device/+/event/up' \
  -e DB_PASSWORD=check-db-password \
  -e APP_SERVICE_TOKEN=check-app-service-token-0123456789abcdef \
  linx-tenant-app:latest
```

O contexto de build é `client/tenant_app/` (sem path dependency); a imagem
multi-stage usa `python:3.12-slim`.

## Testes

```bash
poetry -C client/tenant_app install
poetry -C client/tenant_app run pytest -q
poetry -C client/tenant_app run task lint
```

> Esta imagem é apenas um alvo de validação do provisionamento. O runtime
> completo do tenant continua em `client/services/telemetry_consumer` +
> `client/frontend`.
