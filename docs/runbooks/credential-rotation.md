# Runbook — rotação gradual de credenciais derivadas (#451)

Rotaciona, por `(application_id, credential_type)`, as credenciais derivadas
`rabbitmq`, `mqtt` e `app_service_token` sem invalidar outros tenants nem
deixar containers consumidores apontando para credenciais removidas.

## Pré-requisitos

1. Aplicar a migração do control_api (`0009_create_credential_rotation_states`):
   ```bash
   poetry -C linx_core/services/control_api run alembic upgrade head
   ```
   A tabela `credential_rotation_states` guarda somente versões/timestamps
   (nunca segredos) e tem índice único parcial em
   `(app_id, credential_type) WHERE status IN ('active','grace','rolled_back')`.
2. Configurar os keyrings versionados no `control_api` e `docker_provisioner`
   (JSON ou `N=segredo,...`; chaves `RABBITMQ_TENANT_SECRETS`,
   `MOSQUITTO_TENANT_SECRETS`/`MQTT_TENANT_SECRETS`,
   `APP_SERVICE_TOKEN_SECRETS`/`APP_SERVICE_TOKEN_PEPPERS`). As versões `v0/v1`
   continuam usando os segredos legados (`*_SECRET`/`APP_SERVICE_TOKEN_PEPPER`);
   cada versão `vN (N>=2)` exige um segredo nomeado próprio.
3. **Ordem de deploy:** subir primeiro o `docker_provisioner` com o contrato
   gRPC novo (`credential_version`, `app_service_token`, `rabbit_url`,
   `mqtt_username`, `mqtt_password`, resposta `applied_credential_version` e
   `applied_token_fingerprint`) e só depois o `control_api`. Um provisioner
   antigo devolve versão aplicada `0`; o `control_api` responde `502`, faz
   rollback da transação e **não** apaga a credencial anterior.

## Contrato de execução

- `POST /api/v1/admin/credential-rotations/start`
- `POST /api/v1/admin/credential-rotations/promote`
- `POST /api/v1/admin/credential-rotations/rollback`
- `POST /api/v1/admin/credential-rotations/purge`
- `POST /api/v1/admin/credential-rotations/batch`
- `GET  /api/v1/admin/credential-rotations/{app_id}` (ou `/status?app_id=`)

Autenticação: admin global (`require_admin`) ou token de serviço interno.
Toda mutação gera evento em `audit_log` (`credential_rotation.<ação>`) com
ator, app, tipo, versão de/para e resultado. Corpo típico:
`{"app_id":"<uuid>","credential_type":"rabbitmq"}`
(`credential_types` aceita lista; omitir ambos executa os três tipos).

`batch` aceita `action` (`start|promote|rollback|purge`), `app_ids` e/ou
`tenant_id`, e devolve resultado por app/tipo (`ok`, `status_code`, `detail`).

## Ciclo seguro

1. **start** (`none/retired -> active`): cria a versão nova (`vN+1`) mantendo
   a anterior/legada ativa (overlap), grava `previous_version`, define
   `grace_until` e reconcilia o container com o env novo. O legado
   `tenant.{app_id}`/`linx_tenant.{app_id}` é a versão `v1`. No MQTT o start é
   aditivo e faz lazy purge das versões mais antigas (mantém current+previous).
   Um `start` concorrente ou durante `active`/`grace`/`rolled_back` sem purge
   responde `409`.
2. **promote** (`active -> grace`): confirma no provisioner
   `applied_credential_version == current_version`; a versão anterior continua
   válida para rollback até o purge (janela `grace_until`).
3. **rollback** (`active|grace -> rolled_back`, somente antes do purge):
   restaura o consumidor/container na versão anterior, remove o recurso novo e
   mantém o estado `rolled_back` até purge. Nova tentativa de `start` nesse
   estado responde `409`.
4. **purge** (`grace|rolled_back -> retired`): remove a versão anterior (ou
   garante ausência da nova revertida), reconcilia o container sem token/env
   anterior e liberta o estado. `retired` só é alcançado via purge; repetir
   `purge` responde `409`. `rollback` após purge (ou após expiração da janela)
   responde `410 Gone`.

Expiração: quando `grace_until` vence, a próxima ação/consulta (`status`) faz
promote/purge automático da janela (remove a versão anterior e mantém a atual).

## RabbitMQ

- Usernames versionados `tenant.{app_id}.vN`; `v1` é o username legado
  `tenant.{app_id}`. Nunca há `PUT` para trocar a senha do mesmo username.
- `start` cria o usuário/permissões da nova versão e atualiza `RABBIT_URL` do
  container; a versão anterior continua ativa no broker.
- `rollback` restaura `RABBIT_URL` anterior no container e remove o usuário
  novo. `purge` remove a versão anterior do broker. O legado continua operando
  sem bootstrap destrutivo.

## MQTT

- Clients `linx_tenant.{app_id}.vN` e roles `tenant-{app_id}.vN`, ACLs sempre
  `application/{app_id}/...`; `v1` usa `linx_tenant.{app_id}` /
  `tenant-{app_id}`.
- `start` adiciona a nova versão sem remover a anterior. Falha/expiração de
  MQTT não bloqueia rotação de RabbitMQ.

## `APP_SERVICE_TOKEN`

- `start` injeta `APP_SERVICE_TOKEN` novo e, durante a grace,
  `APP_SERVICE_TOKEN_PREVIOUS` + `APP_SERVICE_TOKEN_GRACE_UNTIL`.
- O control_api aceita token atual e anterior até `grace_until` (comparação em
  tempo constante); após a janela/purge somente o atual é aceito.

## Teardown / delete de aplicação

`delete_application` e o teardown do tenant removem todas as versões
registadas (legado + `tenant.{app_id}.vN` + `linx_tenant.{app_id}.vN` + roles)
e os estados caem por `ON DELETE CASCADE` da aplicação. Falha externa no
teardown continua abortando com rollback transacional.

## Troubleshooting

| Sintoma | Causa provável | Ação |
| --- | --- | --- |
| `409` em `start` | existe rotação `active`/`grace`/`rolled_back` | `promote`/`rollback` e depois `purge` |
| `409` em `purge` | estado `active`/`retired` | faça `promote`/`rollback` antes; `retired` já foi purgado |
| `410` em `rollback` | purge concluído ou `grace_until` vencido | iniciar nova rotação a partir da versão atual |
| `502` "did not confirm" | provisioner antigo no deploy misto | subir provisioner novo antes do control_api; credencial antiga preservada |
| `502` keyring sem versão | falta `vN` em `*_SECRETS` | adicionar o segredo nomeado e repetir |
