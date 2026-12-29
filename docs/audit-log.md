# Auditoria de mutações do plano de controlo (#450)

O `control_api` mantém a trilha `audit_log` no seu próprio banco (migração
`control_api` `0008`, revisão `b8c9d0e1f2a3`, sucessora de
`a7b8c9d0e1f2`). Cada mutação administrativa/interna bem-sucedida (2xx) gera
um evento com:

- `tenant_id` (sem FK: preservado após o teardown do tenant);
- ator canónico `actor_type` + `actor_id`: `user` (sub do JWT), `service`
  (token de serviço/credencial de API), `edge` (dev_eui/app/gateway) ou
  `system` (jobs/teardown);
- `action`, `resource_type`, `resource_id`;
- `request_id` propagado pelo middleware de logging (`X-Request-Id`);
- `delta` mínimo em JSONB, sanitizado por whitelist e denylist recursiva
  case-insensitive (`secret`, `token`, `password`, `key`, `authorization`,
  `cookie`, `credential`; inclui `client_secret`, `set-cookie`,
  `x-service-token`). Nunca guarda payloads brutos nem segredos.

O onboarding self-service registra `action=onboard`, `resource_type=tenant`
com `delta` contendo apenas modalidade, plano, `application_id`, `job_id`,
`api_ids`, `scopes`, `network_connection_id` e `network_provider_type` — nunca
`api_key`, token de ingestão, segredo de webhook ou configuração de provedor.

A escrita é best-effort numa sessão própria, após o commit da mutação. Falhas
de auditoria são registadas como críticas (`audit.write_failed`) e não
revertem a operação.

## Fora de escopo

- Requisições que falham (4xx/5xx) não geram evento de mutação.
- Mutações internas do `identity_api` não escrevem nesta tabela; o
  provisionamento chamado pelo signup passa por
  `POST /api/v1/tenant/provision` e é auditado no `control_api`.

## Consulta e exportação

- `GET /api/v1/tenant/{tenant_id}/audit` — admin do tenant ou admin global;
- `GET /api/v1/tenant/{tenant_id}/audit/export` — idem;
- `GET /api/v1/admin/audit` — admin global ou service token;
- `GET /api/v1/admin/audit/export` — idem.

A listagem usa paginação estável por cursor `(created_at, id)` DESC
(`cursor` opaco devolvido em `next_cursor`). A exportação suporta `format`
(`jsonl`/`csv`), exige `since`, `until` e `limit` (máx. 10000), tem janela
máxima de 366 dias, faz streaming server-side com `Content-Disposition` e
regista o próprio evento `export` após o stream terminar.

## Retenção

`AUDIT_LOG_RETENTION_DAYS` tem default **365** dias. O purge remove em lotes
sob `pg_advisory_xact_lock` e pode ser agendado por cron/Kubernetes:

```bash
python -m control_api.audit_purge
```
