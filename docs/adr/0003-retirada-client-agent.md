# ADR 0003 — Retirada do `client_agent` (sem papel operacional)

- **Status:** Aceito
- **Data:** 2026-12-16
- **Contexto da issue:** #434 (issue #109 encerrada como obsoleta)
- **Decisores:** equipe LINX

## Contexto

O `middleware/services/client_agent` nasceu como "agente por tenant" com
health local, identidade JWT e cliente gRPC `AgentBridge`. Ao longo das
issues #84, #336 e #376 suas responsabilidades foram esvaziadas ou absorvidas:

- `SyncRule`/`DeleteRule`, motor de regras e `ReportViolation` rodam no
  `telemetry_consumer` de cada aplicação;
- monitoramento de saúde de containers e downlinks ficam no `control_api`
  (incluindo a #111);
- autenticação de usuários e serviço-a-serviço fica no gateway/`identity_api`
  (`X-Service-Token`, JWT, RBAC) e no mTLS gRPC;
- o serviço não é provisionado pelo `docker_provisioner`, não tem manifesto de
  deploy no repositório e `/api/v1/agent/me` não tem consumidor.

Manter imagem, código e documentação sem papel operacional cria manutenção e
dá falsa impressão de uma camada de segurança que não existe.

## Opções consideradas

1. **Redesenhar como gateway de segurança/credential broker M2M.** Só se
   justifica se o `control_api` deixar de aceitar acesso direto do tenant e
   passar a confiar apenas nesse componente, com identidade de workload e
   rotação de credenciais. Exige mudança de rede/política e não resolve uma
   dor atual; o gateway/nginx e o mTLS já cobrem boa parte do caminho.
2. **Redesenhar como middleware de downlinks.** Tem lacuna arquitetural real
   (uplinks passam pelo `routing`, downlinks não), mas conflita com a
   fronteira de adapters de provedor criada no `control_api` pela #376.
3. **Retirar o serviço e registrar a decisão (escolhida).** Remove código sem
   consumidor, simplifica CI/middleware e preserva a opção de recriar o papel
   quando houver necessidade concreta.

## Decisão

Remover `middleware/services/client_agent` do repositório, ajustar
`middleware/pyproject.toml` e `.github/workflows/middleware-ci.yml` para
apenas `services/routing`, e atualizar a documentação ativa e exemplos de
configuração. A issue #109 (HEALTHCHECK) é encerrada como obsoleta. Issues
históricas que citam o cliente agente (`#103`, `#104`) não são alteradas por
esta decisão.

## Consequências

- O middleware passa a conter apenas o `routing` (ingestão de uplinks).
- `JWT_PUBLIC_KEY` e `SERVICE_TOKEN` deixam de ser documentados para o
  `client_agent`; `JWT_PUBLIC_KEY` permanece no `telemetry_consumer`.
- Caso surja necessidade concreta de PEP/credential broker M2M ou de um
  dispatcher de downlinks, o papel deve ser reavaliado em nova issue/ADR,
  preferencialmente reutilizando gateway/identidade existentes.
