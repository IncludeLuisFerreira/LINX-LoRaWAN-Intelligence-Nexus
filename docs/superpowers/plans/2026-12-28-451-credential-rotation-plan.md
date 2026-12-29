# Plano final — #451 rotação gradual de credenciais derivadas

## Objetivo
Rotacionar por tenant/app RabbitMQ, MQTT e `APP_SERVICE_TOKEN` com dual
versionado, rollback seguro e purge explícito, sem invalidar outros tenants
nem deixar containers consumidores com credenciais antigas.

## 1. Vetores determinísticos — v1 congelado por tipo
- **v1 imutável e byte-a-byte** (sem prefixo de domínio):
  - RabbitMQ: `base64url_nopad(HMAC-SHA256(secret, app_id))[:40]`
    (`derive_tenant_password` atual).
  - MQTT: `base64url_nopad(HMAC-SHA256(secret, "mqtt:" + app_id))[:40]`
    (`derive_mqtt_tenant_password` atual).
  - `APP_SERVICE_TOKEN`: `base64url_nopad(HMAC-SHA256(pepper, app_id))`
    (`derive_app_service_token` atual, sem corte).
- **v>=2**: `HMAC(secret, "v{N}:<rabbitmq|mqtt|app_service_token>:" + app_id)`
  com as mesmas codificações/limites por tipo.
- Testes de vetores fixos (secret/app conhecidos, bytes literais) v1 e v2
  para os 3 tipos; v1 congelado por tipo.

## 2. Anel de segredos/peppers versionado
- `*_SECRETS` (keyring versionado) configurado no config do control_api e
  provisioner; suporta versões nomeadas N com fallback ao segredo global
  inicial para v0/v1 (compatibilidade legada).
- Credencial vN deriva com segredo/pepper da versão N (RabbitMQ, MQTT,
  `APP_SERVICE_TOKEN`).
- `APP_SERVICE_TOKEN`: verificação aceita current pepper e previous pepper
  durante a janela de grace; rejeita previous após `grace_until` (tempo
  constante). v0/v1 usam segredo global inicial.
- Tabela guarda apenas números de versão e timestamps, nunca segredos.

## 3. Esquema `credential_rotation_states` (control/identity DB)
- Campos: `id`, `app_id` FK `applications.id ON DELETE CASCADE`,
  `credential_type` (`rabbitmq|mqtt|app_service_token`), `current_version`,
  `previous_version`, `status`, `started_at`, `grace_until`, `purged_at`,
  `created_by`, `updated_at`.
- Status:
  - `active`: 1 linha por `(app_id, credential_type)` via índice único
    parcial `WHERE status='active'`; versão vigente e previous_version
    presente durante a janela.
  - `grace`: versão anterior ainda válida em janela (até `grace_until`);
    aceita rollback/purge; expiração promove/purge conforme política.
  - `retired`: estado terminal da versão anterior após purge.
- `rolled_back`: estado terminal até purge; novo `start` só após purge
  (409 se existir `grace`/`previous` ativo ou rollback pendente de purge).
- Transições:
  - `start`: `none/retired` → `active` com `previous_version=current` (ou
    `vPrev` legado), `current_version=vN+1`, `grace_until` definido; cria
    recurso novo e mantém anterior ativo.
  - `promote`: `active|grace` → `grace`/`retired` conforme política,
    confirmando consumidor na versão nova; anterior mantido até purge.
  - `rollback`: `active|grace` (antes de purge) → `rolled_back`; restaura
    recurso anterior e remove/desativa o novo; terminal até purge.
  - `purge`: `grace|rolled_back|retired` → `retired`, remove recurso/versão
    anterior e liberta estado; após purge rollback responde 410 Gone.
  - Expiração de janela: job/verificação faz promote/purge automático;
    estados expirados recusam rollback (409/410 conforme documentado).
- Endpoint admin auditado `/api/v1/admin/credential-rotations`:
  `POST start`, `POST promote`, `POST rollback`, `POST purge`, `GET status`;
  autenticação admin + `audit_service` por mutação (ator, app, ação,
  de/para versão, resultado). OpenAPI documenta 409/410.

## 4. RabbitMQ dual versionado incluindo legado
- Usernames versionados `tenant.{app_id}.vN`, nunca `PUT` para trocar senha
  no mesmo username; cada versão tem `PUT /api/users/...` e permissões no
  mesmo namespace regex `application/{app_id}/...`.
- **Username legado `tenant.{app_id}` é tratado como versão anterior
  explícita (`vPrev`)**:
  - `start` cria `tenant.{app_id}.v{N+1}` e mantém **dois ativos**
    (legado + novo); atualiza `RABBIT_URL` do container para o novo
    (gRPC explícito), preservando o legado no broker.
  - `rollback` restaura `RABBIT_URL` legado no container e remove o novo,
    enquanto legado não for purgado; estado `rolled_back` até purge.
  - `purge` remove legado após a graça (com confirmação de consumidor no
    novo/rollback concluído).
  - Teste explícito de rotação/rollback sobre tenant legado sem bootstrap
    destrutivo; bootstrap migratório opcional documentado (não executado
    automaticamente em `start`).
- Ordem de segurança: só apagar credencial antiga após consumidor confirmado
  na nova (ou restaurado no rollback), evitando locks/downtime.
- Ciclo `start/promote/rollback/purge` reconcilia broker + consumidor:
  - `start`: cria vNew no broker; mantém vOld/vPrev; recria/reconcilia
    container com `RABBIT_URL` novo.
  - `promote`: confirma consumidor vNew saudável; estado grace/promoted
    mantendo anterior para rollback antes do purge.
  - `rollback` (só antes do purge): recria container com `RABBIT_URL`
    anterior/legado, confirma conexão, remove vNew; estado `rolled_back`.
  - `purge`: remove anterior/legado do broker, liberta estado; rollback
    depois falha 410 Gone (teste + OpenAPI); 409 para estados inválidos.
- Deploy misto: control_api só avança start/promote/rollback se resposta
  confirmar `applied_credential_version == pedido`; provisioner antigo
  falha explícito e não apaga credencial antiga. Ordem: provisioner primeiro,
  control_api depois.

## 5. Contrato gRPC explícito de token/URL e provisioner
- `proto/linx_docker_provisioner.proto` (`ProvisionApplicationRequest`):
  `credential_version` (uint32), `app_service_token` derivado pelo
  control_api, `rabbit_url` (ou equivalente); resposta com
  `applied_credential_version`/`applied_token_fingerprint`.
- Pepper global deixa de ser única fonte; fallback legado apenas em
  provisionamento inicial sem versão (v0/v1).
- Provisioner idempotente compara label/env (`linx.credential_version`,
  token/URL); se diferente **recria** container preservando porta, rede,
  `DB_PASSWORD` e `TENANT_PLAN`, aplicando env novo.
- Parser seguro de credenciais/URL e respostas dynsec preservado
  (validação estrita, sem blur de erros).

## 6. MQTT dual aditivo, lazy purge e teardown
- Clients versionados `linx_tenant.{app_id}.vN` + roles versionados, ACLs
  inalteradas (`application/{app_id}/...`).
- **Lazy purge no `start`**: remove versões expiradas mantendo apenas
  `current` + `previous`; legado `linx_tenant.{app_id}` / role
  `tenant-{app_id}` tratado como previous durante o dual e removido no
  purge/teardown.
- `start` adiciona vNew sem remover vOld/previous; purga de versões
  expiradas é lazy na próxima rotação ou manual via endpoint `purge`;
  falha/expiração de MQTT não bloqueia RabbitMQ.
- `delete_tenant`/teardown/delete de aplicação remove **todas** as versões
  (`tenant.{app_id}.vN`, `linx_tenant.{app_id}.vN`, legado sem sufixo,
  role `tenant-{app_id}`) e estados via FK cascade/purge; varrimento das
  versões registadas; falha externa no teardown continua a abortar/rollback.

## 7. Testes (mínimos)
- Vetores byte-a-byte v1/v2 para RabbitMQ, MQTT, `APP_SERVICE_TOKEN`.
- Anel de segredos: vN deriva com segredo/pepper N, fallback global v0/v1;
  token aceita current+previous na janela, rejeita previous após
  `grace_until`; rejeição em tempo constante.
- RabbitMQ: overlap com dois usuários ativos; sem reutilizar username;
  rotação e rollback sobre **tenant legado** sem bootstrap destrutivo;
  expiração auto-purge; rollback antes do purge; rollback após purge 410;
  estado inválido/novo start com grace ou rolled_back sem purge 409;
  `RABBIT_URL` certo em cada transição.
- Provisioner: contrato gRPC novo; container reutilizado com versão
  diferente é recriado; deploy misto falha sem purgar antigo; preservação
  de porta/DB_PASSWORD/TENANT_PLAN.
- MQTT: dual aditivo, lazy purge mantendo current+previous, legado tratado
  como previous e removido no purge, purge manual, delete/teardown remove
  todas as versões e estados.
- Token: `APP_SERVICE_TOKEN` dual na janela, rejeição após purge, rollback.
- Tabela: índice único parcial `active`, transições e terminais
  `rolled_back` até purge; cascade de aplicação.
- Auditoria do endpoint admin e documentação OpenAPI do 410/409.

## Fora de escopo
Implementação, migração aplicada, runbook final e alterações UI.
