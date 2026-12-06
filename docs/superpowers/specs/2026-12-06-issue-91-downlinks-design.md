# Design: `POST /api/v1/downlinks` (ChirpStack Enqueue) — issue #91

**Data:** 2026-12-06
**Issue:** [#91](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/91)
**Sprint:** 6 · Aluno 2 (Linx Core)
**Escopo:** endpoint REST que valida permissão e enfileira um downlink no
ChirpStack via gRPC (`DeviceQueueService.Enqueue`), caminho de saída de
comandos do UC07.

## Contexto

A issue aponta `saas_backend/src/linx/routers/downlinks.py` e um
`require_permission` genérico, caminhos que não existem no monorepo. O
serviço REST do plano de controle é `linx_core/services/control_api`
(FastAPI), com routers em `control_api/routes/` e autorização por tenant em
`control_api/authorization.py` (`ensure_tenant_access` sobre as claims do JWT:
`tenant:<id>:admin`, `device:<id>:create`, com bypass para
`X-Service-Token`).

O `ChirpStackClient` já existe em `control_api/chirpstack.py`
(`create_device`, `delete_device`, `list_device_profiles`) e ainda não tem
`enqueue`. O `identity_api` é a fonte das claims `permissions`; nenhuma
permissão `downlink:create` é emitida hoje.

## Objetivo

- `POST /api/v1/downlinks` com HTTP `202` e corpo `{"status": "queued"}`.
- Autenticar o chamador (JWT ou token de serviço), validar
  `downlink:create`, garantir que o device pertence a um tenant acessível e
  só então chamar o ChirpStack.
- Enfileirar via `api.DeviceQueueServiceStub.Enqueue` com data em `bytes`.
- Traduzir falhas de gRPC em `502` e device inexistente em `404`.

## Não-objetivos

- Tabela `downlink_queue` e worker de reprocessamento (issue separada do
  backlog).
- FUOTA/multicast, retry/circuit breaker.
- Alterar o contrato do frontend (não existe stub para downlink).

## Abordagens consideradas

1. **Permissão literal `downlink:create` + escopo de tenant (escolhida).**
   Cria `require_permission("downlink:create")` no `control_api`, emite a
   claim no `identity_api` para admin global, tenant admin e device admin, e
   valida o tenant dono do device via `ensure_tenant_access`. Cumpre o
   critério literal da issue e mantém isolamento multi-tenant.
2. **Reutilizar `device:<tenant>:create` (`ensure_tenant_access`).** Não
   mexe no `identity_api`, mas não valida a permissão `downlink:create`
   exigida pela issue.
3. **Confiar apenas na permissão global (`downlink:create`) sem checar o
   tenant do device.** Simples, porém permite que um usuário de um tenant
   acione devices de outro. Rejeitada por segurança.

## Contrato

```http
POST /api/v1/downlinks
Authorization: Bearer <access JWT>
Content-Type: application/json

{
  "dev_eui": "1122334455667788",
  "payload": "AQID",        # base64 (bytes do frame LoRaWAN)
  "f_port": 10,              # opcional, 1..223, default 1
  "confirmed": false         # opcional, default false
}
```

- `202 Accepted` → `{"status": "queued"}`
- `401` sem credencial válida
- `403` sem `downlink:create` ou device de outro tenant
- `404` device não cadastrado
- `422` base64 inválido, `dev_eui` fora de 16 hex ou `f_port` fora de 1..223
- `502` falha do ChirpStack/gRPC

## Componentes

- `control_api/schemas.py`: `DownlinkCreate` (normaliza `dev_eui` para
  minúsculo, decodifica base64 estrito, limita 242 bytes) e
  `DownlinkResponse`.
- `control_api/chirpstack.py`: `enqueue(dev_eui, data, f_port, confirmed)`
  usando `api.DeviceQueueServiceStub`, metadata Bearer e
  `ExternalServiceError` em `grpc.RpcError`.
- `control_api/authorization.py`: `require_permission(permission)` como
  dependency factory; `principal is None` e `is_admin` têm bypass, demais
  precisam da claim literal.
- `control_api/routes/downlinks.py`: rota, lookup do `Device`, tenant do
  `Application`, checagem de permissão + tenant e chamada ao client.
- `control_api/main.py`: registra o router sob `/api/v1`.
- `identity_api/security.py`: emite `downlink:create` para admin global,
  tenant admin e device admin.

## Testes

- Cliente: request montado (dev_eui/data/f_port/confirmed + metadata) e
  `RpcError` embrulhado em `ExternalServiceError`.
- Rota: `202` com sucesso (token de serviço e JWT com `downlink:create`),
  `403` sem permissão e cross-tenant sem chamar o client, `404`, `422`
  (base64/f_port) e `502`.
- `identity_api`: claim `downlink:create` presente para admin global, tenant
  admin e device admin; ausente para membro comum.

## Riscos

- A permissão `downlink:create` é nova; tokens emitidos antes do deploy só
  passam a tê-la após o próximo login/refresh (TTL de 15 min do access
  token).
- O payload máximo de 242 bytes é o teto LoRaWAN; payloads maiores retornam
  `422` em vez de falhar no rádio.
