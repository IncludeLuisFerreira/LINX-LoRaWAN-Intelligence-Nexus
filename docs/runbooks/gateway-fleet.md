# Runbook — frota e cobertura de gateways compartilhados (#459)

Operação da rede de gateways LoRaWAN compartilhada da LINX. O console do
cliente **não** expõe estas rotas: apenas operação (`X-Service-Token`),
admin global ou usuário com `TenantUser.is_gateway_admin` num tenant
autorizado da allowlist ops podem consultar ou alterar a frota.

## Arquitetura e fonte de verdade

- **Inventário local** (`gateway_inventory` no PostgreSQL do `control_api`,
  migração `0011`): guarda `gateway_id`, nome/descrição/localização,
  região/frequência LoRaWAN e o plano de capacidade (`max_clients`,
  `max_devices`). Não há FK para o banco do ChirpStack.
- **ChirpStack 4.19** é lido somente via gRPC (`GatewayService.List`), usando
  `gateway_id` e `properties` do `GatewayListItem` (o contrato 4.19 não tem
  `id`/`tags` nesse item). O `control_api` nunca acessa o banco do ChirpStack.
- O `gateway_id` é validado como **16 caracteres hexadecimais minúsculos**
  (`^[0-9a-f]{16}$`), o formato LoRaWAN canônico. IDs inválidos são rejeitados
  na escrita (422) e o adapter recusa snapshots fora do formato.
- A **frequência** e a **região** exibidas vêm do inventário local (fontes de
  verdade operacionais), não de `properties` do ChirpStack.
- A **associação de dispositivos/clientes a cada gateway está deferida**;
  cobertura e capacidade agregam apenas os limites declarados no inventário
  (`max_clients`/`max_devices`), sem contagem de vínculos dispositivo→gateway.

## Autenticação e isolamento (allowlist ops)

Configurar a allowlist CSV de tenants operacionais no `control_api`:

```env
GATEWAY_FLEET_TENANT_IDS=<uuid-tenant-ops-1>,<uuid-tenant-ops-2>
```

Regras de falha:

- Espaços nas pontas são aparados; itens vazios são ignorados.
- **UUID malformado => erro de startup** (fail fast, não sobe com allowlist
  ambígua).
- Lista vazia **não libera** JWT não-admin (fail-closed), mas token de
  serviço e admin global continuam funcionando.
- `X-Service-Token` válido e JWT com `is_admin=true` não exigem membership.
- JWT não-admin exige `TenantUser.is_gateway_admin=true` num tenant da
  allowlist, com o tenant presente nas claims do token (`permissions` /
  `tenant_ver`); a versão `tenant_ver` é validada no Redis de auth.
  - usuário comum (sem `is_gateway_admin`), membership removida, versão de
    vínculo revogada/desatualizada ou tenant divergente => **403**;
  - sem credencial ou credencial inválida => **401**;
  - o `control_api` não consulta a tabela `User` nesta decisão;
  - **404** só é devolvido quando o gateway realmente não existe no
    inventário (depois da autorização).

O gateway HTTP (Compose `linx_core/gateway/nginx.conf` e Kubernetes
`api-gateway.yaml`) encaminha `/api/v1/ops` e `/api/v1/ops/*` para o
`control_api` com `limit_req` (`control_plane`), mantendo `/api/v1/ext/` no
`integration_edge` e as rotas de tenant no `control_api`/`identity_api`.

## Rotas (`/api/v1/ops/gateways`)

| Método | Rota | Uso |
| --- | --- | --- |
| `GET` | `/api/v1/ops/gateways` | Lista inventário com status/last_seen; filtros `region`, `frequency`, `status`. |
| `POST` | `/api/v1/ops/gateways` | Cadastra gateway no inventário local (201; duplicado 409). |
| `GET` | `/api/v1/ops/gateways/{gateway_id}` | Detalhe (404 somente se ausente). |
| `PATCH` | `/api/v1/ops/gateways/{gateway_id}` | Atualiza metadados/capacidade/frequência. |
| `DELETE` | `/api/v1/ops/gateways/{gateway_id}` | Remove do inventário local (204). |
| `GET` | `/api/v1/ops/gateways/status` | Contadores por estado (`online`, `degraded`, `offline`, `never_seen`). |
| `GET` | `/api/v1/ops/gateways/coverage` | Cobertura por região/frequência, contagem por estado e capacidade agregada. |
| `GET` | `/api/v1/ops/gateways/alerts` | Alertas derivados de degradação/offline. |

Toda escrita (`create`, `update`, `delete`) gera evento em `audit_log` com
`tenant_id=null`, `resource_type="gateway"`, `resource_id=<gateway_id>` e
`delta` sanitizado. As consultas não auditam.

Exemplo de cadastro:

```bash
curl -X POST http://localhost:8000/api/v1/ops/gateways \
  -H "X-Service-Token: $SERVICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "gateway_id": "0123456789abcdef",
    "name": "GW Centro",
    "location": "São Paulo - Centro",
    "region": "AU915",
    "frequency": "915MHz",
    "max_clients": 10,
    "max_devices": 100
  }'
```

## Status e alertas (heurística)

O estado é derivado do `last_seen_at` devolvido pelo ChirpStack no momento da
leitura (não há worker de alerta persistente para esta issue):

| Condição | Status | Alerta |
| --- | --- | --- |
| sem `last_seen_at` (timestamp zero/ausente) | `never_seen` | — |
| idade <= 15 min | `online` | — |
| 15 min < idade <= 60 min | `degraded` | `gateway_degraded` (`warning`) |
| idade > 60 min | `offline` | `gateway_offline` (`critical`) |

`/alerts` devolve apenas `degraded` e `offline`, ordenado por `gateway_id`.
`online` e `never_seen` aparecem nos contadores de `/status` e na cobertura.

## Plano de capacidade

Cada gateway declara `max_clients` (clientes/organizações atendidos) e
`max_devices` (dispositivos finais estimados). `/coverage` soma esses limites
no total e por região, além de distribuir gateways por região/frequência e
estado. A associação real dispositivo/cliente↔gateway e o cálculo de
capacidade ocupada ficam deferidos; até lá, use o total planejado como
orçamento de cobertura e acompanhe `/alerts` para disponibilidade.

Boas práticas operacionais:

1. Cadastrar o gateway no inventário local logo após o provisionamento no
   ChirpStack (o ID LoRaWAN deve estar em minúsculas).
2. Revisar `max_clients`/`max_devices` por região antes de onboarding de novos
   clientes; manter margem para redundância (um gateway fora não deve derrubar
   toda a cobertura).
3. Monitorar `/status` e `/alerts`: `degraded` indica conectividade instável
   (15–60 min sem tráfego); `offline` (>60 min) exige verificação de energia,
   link IP e backhaul.
4. Se o ChirpStack estiver indisponível, as leituras que dependem de
   `last_seen_at` respondem 502; o CRUD local e a auditoria continuam
   disponíveis. Revalidar status após a recuperação.

## Validação

```bash
poetry -C linx_core/services/control_api run pytest \
  tests/test_gateway_fleet.py \
  tests/test_gateway_chirpstack.py \
  tests/test_gateway_fleet_nginx.py \
  tests/test_migration_gateway_inventory.py
```
