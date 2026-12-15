# Integração com o ThingsBoard

A integração com o ThingsBoard é de **leitura por tenant**: o LINX expõe um
endpoint `GET https://<FRONTEND_DOMAIN>/ext/telemetry` por aplicação, e o
ThingsBoard consulta a telemetria autenticando com uma credencial dedicada.

O fluxo antigo de publicação outbound (`POST` para a Device HTTP API, worker de
boards, `device_tokens` e histórico de entregas) foi removido. O LINX não
envia telemetria para uma URL configurada pelo usuário nem mantém fila de
entrega para o ThingsBoard.

## Como funciona

- Cada aplicação tem seu próprio `telemetry_edge`, que lê o TimescaleDB local
  do tenant. Não há banco central de telemetria no caminho ativo.
- O endpoint público é servido pela borda TLS do tenant (nginx) em `/ext/` e
  encaminha para o `telemetry_edge` da mesma aplicação:
  `GET https://<FRONTEND_DOMAIN>/ext/telemetry`.
- A rota não recebe `app_id`: o isolamento vem do processo do tenant (`APP_ID`)
  e da credencial dedicada daquela aplicação. O token de uma aplicação não
  acessa telemetria de outra.
- A credencial é gerada pelo LINX no formato `linx_brd_<segredo>` e exibida
  em texto claro **uma única vez**, na criação ou rotação. O LINX guarda apenas
  o hash SHA-256 e o prefixo de identificação.
- O `control_api` é dono do ciclo de vida (gerar, rotacionar, desabilitar e
  excluir). O `telemetry_edge` do tenant sincroniza o hash/estado por endpoint
  interno e valida cada requisição localmente com cache curto (30 s), sem
  chamar o `control_api` a cada leitura.

## Configuração pela UI

1. Abra a aplicação → aba **Integrações**.
2. No card **Integração ThingsBoard**, clique em **Gerar endpoint**.
3. Copie a **URL** exibida (`https://<FRONTEND_DOMAIN>/ext/telemetry`) e o
   **token** apresentado no diálogo. O token não é exibido novamente.
4. Use o botão **Rotacionar** para revogar a credencial atual e gerar outra.
   A anterior deixa de valer imediatamente (no máximo em um ciclo do cache
   local de 30 s no edge do tenant).
5. **Desabilitar** bloqueia as leituras (`403`) sem apagar a credencial;
   **Habilitar** reativa. **Excluir** remove a integração e suas credenciais.

Existe uma integração por aplicação e `kind = thingsboard`. Integrações criadas
antes da limpeza do fluxo outbound permanecem desabilitadas e sem
configuração até receberem uma nova credencial.

## Consumo no ThingsBoard

Configure uma regra/HTTP client do ThingsBoard para fazer `GET` em:

```bash
curl -sS \
  "https://<FRONTEND_DOMAIN>/ext/telemetry?limit=100" \
  -H "Authorization: Bearer linx_brd_<token>"
```

### Query params

| Parâmetro | Descrição |
| --------- | --------- |
| `dev_eui` | Opcional. Filtra um sensor; ausente retorna todos os devices da aplicação. |
| `from` / `to` | Opcionais. Intervalo ISO-8601. |
| `limit` | `1..1000`, padrão `100`. |
| `before` | Cursor opaco `time\|dev_eui\|event_type` retornado em `next_cursor`. |

### Resposta

```json
{
  "items": [
    {
      "app_id": "00000000-0000-0000-0000-000000000000",
      "dev_eui": "0011223344556677",
      "event_type": "up",
      "timestamp": "2026-01-10T12:30:00+00:00",
      "payload": {"temperature": 23.5, "humidity": 61},
      "rssi": -87,
      "snr": 9.5
    }
  ],
  "next_cursor": "2026-01-10T12:30:00+00:00|0011223344556677|up"
}
```

Os itens vêm do mais recente para o mais antigo. `next_cursor` é `null` quando
não há mais dados; para continuar, envie `before=<next_cursor>`.

### Erros

| Status | Quando |
| ------ | ------ |
| `401` | Credencial ausente, inválida, revogada ou excluída. |
| `403` | Integração desabilitada. |
| `422` | Parâmetros ou cursor inválidos. |
| `503` | Banco local do tenant indisponível ou credencial ainda não sincronizada. |

## Segurança

- Guarde o token apenas no ThingsBoard/cofre de segredos; nunca em logs,
  repositório ou URL. O header é `Authorization: Bearer <token>`.
- Use uma integração por aplicação; para revogar o acesso de um board,
  rotacione ou desabilite a integração.
- O endpoint é somente leitura (`GET`); não há escrita de telemetria nem
  comandos a partir do ThingsBoard.
- O endpoint público usa TLS da borda do tenant; não exponha o
  `telemetry_edge` diretamente na internet.
