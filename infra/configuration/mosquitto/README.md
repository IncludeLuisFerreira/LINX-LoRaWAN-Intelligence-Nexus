# Mosquitto — autenticação e isolamento por tenant

Broker MQTT (TLS na 8883) do stack de infra. Este diretório contém a
configuração de autenticação/autorização.

## Modelo de identidades

Convive dois backends (issue #255):

1. **`password_file` + `acl_file`** — identidades por papel do stack:
   - `chirpstack`: publica eventos e assina comandos (`application/#`).
   - `routing`: apenas assina (`application/#`).
   - `healthcheck`: lê `$SYS/broker/uptime`.
   Gerados por `infra/scripts/gen-mosquitto-passwd.sh` (ou pelo serviço
   `mosquitto-init`). Os hashes (`config/mosquitto.passwd`) não são versionados.

2. **Plugin Dynamic Security (`mosquitto_dynamic_security.so`)** — um client
   por **aplicação/tenant** (`linx_tenant.<app_id>`), com um role
   `tenant-<app_id>` cujas ACLs cobrem apenas:
   - `subscribePattern application/<app_id>/#`
   - `publishClientSend application/<app_id>/device/#`

   Assim, credencial do tenant A não publica/assina `application/<appB>/...`
   (retorna `Not authorized` / `ACCESS_REFUSED`).

## Ciclo de vida do usuario MQTT por tenant

1. `dynamic-security.json` é inicializado no volume
   `configuration/mosquitto/data/` pelo serviço `mosquitto-dynsec-init`
   (ou `infra/scripts/gen-mosquitto-dynsec.sh`), criando o usuário
   administrativo do dynsec (`MQTT_ADMIN_USER`, senha `MQTT_ADMIN_PASSWORD`).
2. Ao criar uma application, o `control_api` (`routes/application.py`) chama
   `_provision_mqtt_tenant`, que via `MqttAdminClient` envia comandos ao
   tópico de controle `$CONTROL/dynamic-security/v1`:
   `createRole` + `addRoleACL` (sub/pub) + `createClient`.
   - A senha do tenant é derivada: `derive_mqtt_tenant_password(app_id,
     MOSQUITTO_TENANT_SECRET)` (HMAC-SHA256, sem segredo no banco).
3. Ao deletar a application, o `control_api` envia `deleteClient` e
   `deleteRole` (best-effort; falhas só logam).
4. O plugin aplica as mudanças em memória (hot) e persiste o JSON — **não é
   preciso reiniciar o broker**.

## Variáveis de ambiente (control_api)

| Env | Descrição |
| --- | --- |
| `MOSQUITTO_ADMIN_HOST` | host do broker; vazio desabilita o provisionamento MQTT |
| `MOSQUITTO_ADMIN_PORT` | porta TLS do broker (default 8883) |
| `MOSQUITTO_ADMIN_USERNAME` | usuário admin do dynsec (default `linx-admin`) |
| `MOSQUITTO_ADMIN_PASSWORD` | senha do admin (obrigatória se host definido) |
| `MOSQUITTO_ADMIN_USE_TLS` | usa TLS (default true) |
| `MOSQUITTO_ADMIN_CA_CERT` | CA para validar o broker |
| `MOSQUITTO_TENANT_SECRET` | segredo p/ derivar senha dos tenants |

## Verificação

```bash
# 2 apps provisionadas; credencial de A tentando publicar em B deve falhar
mosquitto_pub -h localhost -p 8883 --cafile certs/ca.crt \
  -u linx_tenant.<appA> -P '<senha derivada>' \
  -t 'application/<appB>/device/X/event/up' -m '{}'   # code 5 NOT_AUTHORIZED

python scripts/test_isolation.py --broker mqtt ...
```
