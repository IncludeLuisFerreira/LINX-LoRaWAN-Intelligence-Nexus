# Integração com o ThingsBoard

O fluxo antigo de publicação outbound do LINX para o ThingsBoard foi removido.
Não há mais worker, adapters, fila de eventos nem histórico de envios: o LINX
não faz `POST` de telemetria para uma URL externa configurada pelo usuário.

## Estado atual

- A tabela `board_integrations` foi preservada como registro da integração de
  cada aplicação com o board (`kind = thingsboard`), com `enabled` e `config`.
- A migration de limpeza mantém as linhas existentes como shells
  desabilitados (`enabled = false`, `config = {}`, sem credenciais antigas) e
  remove a tabela de histórico de envios.
- O card **Integração ThingsBoard** da UI permite apenas criar o shell,
  habilitar/desabilitar e excluir a integração.

## Endpoint de leitura

A substituição pelo endpoint de leitura de telemetria por tenant
(`GET /ext/telemetry`) e pela credencial de leitura dedicada será introduzida
nos commits seguintes. Enquanto isso, não existe endpoint externo ativo nem
instruções de configuração de URL/tokens para o ThingsBoard.
