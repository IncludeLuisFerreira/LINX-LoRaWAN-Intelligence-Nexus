# Integração ThingsBoard pela UI do LINX

## Para o usuário (passo a passo)

1. No ThingsBoard, abra **Devices** e crie um device com nome **igual ao
   `dev_eui`** do sensor (ex.: `aabbccddeeff0011`).
2. Abra o device em **Manage credentials** e copie o **access token**.
3. No LINX, abra a aplicação → aba **Integrações** → card
   **Integração ThingsBoard** → **Conectar ThingsBoard**.
4. Informe a **URL do ThingsBoard** que o LINX consegue alcançar. Em Docker
   local use `http://tb-demo:9090`; em produção use a URL pública HTTPS.
5. Cole o token no device correspondente e clique em **Salvar integração**.
6. Publique telemetria do sensor. O card mostra os devices com token e o botão
   **Entregas** exibe `success`, tentativas e erros.

## Edição

- Para trocar o token de um device, clique em **Editar integração**, preencha
  **Novo token para ...** e salve. Os demais tokens são preservados.
- Para parar o envio de um device, use **Remover token** e salve.
- **Desabilitar** interrompe novas entregas em até 30s (cache do worker).
- **Excluir** remove a integração e o histórico de entregas.

## Diagnóstico

| Status | Significado | Ação |
|---|---|---|
| `success` | entrega aceita pelo ThingsBoard | conferir Latest telemetry |
| `failed` + `next_attempt_at` | falha transitória | aguardar retry (5s, 25s, 2min…) |
| `dead` | token/dispositivo inválido (401/403/404) | corrigir token no card |
| sem entregas | device sem token, payload sem números, integração desabilitada ou worker parado | revisar card e logs do `telemetry_edge` |

A URL precisa ser alcançável **de dentro do container `telemetry_edge`**.
`localhost` na URL aponta para o próprio container, não para o host.
