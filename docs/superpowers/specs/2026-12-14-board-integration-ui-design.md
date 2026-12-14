# Integração ThingsBoard pela UI do LINX — Design (modelo A)

## Intenção

Permitir que um usuário comum (admin do tenant) configure a saída para o
ThingsBoard **sem curl/script**: na página da aplicação, um card informa a URL
do ThingsBoard e cola o access token de cada device. O LINX continua sendo a
fonte da verdade; o backend/worker já existentes fazem a entrega.

## Escopo

- Card “Integração ThingsBoard” em `ApplicationDetailPage`, ao lado de
  Conexões de rede e Webhooks.
- Criar/editar/desabilitar/excluir a integração (uma por app/kind).
- Mapear tokens por `dev_eui` a partir da lista de devices da app.
- Ver as últimas entregas (status/tentativas/erro) e recarregar.
- Backend: PATCH de credenciais passa a **mesclar** tokens e aceitar
  `remove_device_euis` (hoje substitui o blob inteiro).

## Não-escopo

- Criar device/token/dashboard automaticamente no ThingsBoard (exigiria
  guardar credenciais do TB; modelo B descartado).
- Editar `events`/`send_radio` na UI (mantém defaults do backend).
- Tela global de boards ou suporte a outro board além de ThingsBoard.
- Alterar o pipeline/adapters existentes.

## Decisões de UX

1. Sem integração: estado vazio com passo a passo “no ThingsBoard, crie um
   device com o mesmo nome do `dev_eui` e copie o access token”.
2. Formulário: `base_url` obrigatória (`http(s)`), lista de devices da app com
   campo de token (password) por device. Só tokens preenchidos são enviados.
3. Integração existente: URL + badge habilitada + contagem de devices mapeados.
   Tokens nunca são exibidos; cada device mapeado tem ação “Remover token” e
   campo para substituir.
4. Ações: Editar, Desabilitar/Habilitar, Excluir (confirmação), Entregas.
5. Entregas: modal com 20 mais recentes (`status`, `attempts`,
   `last_status_code`, `last_error`, `created_at`), botão Atualizar.
6. Texto de ajuda: a URL deve ser alcançável **de dentro do telemetry-edge**
   (em Docker local, `http://tb-demo:9090`, não `localhost`).

## Backend (pequeno ajuste)

`BoardIntegrationUpdate` ganha `remove_device_euis: list[str] | None`.
No PATCH:
- `credentials.device_tokens` é mesclado ao mapa existente (nunca apaga os
  demais);
- `remove_device_euis` remove chaves específicas;
- token vazio não é enviado pela UI (campo em branco = manter).
Sem migration; respostas continuam sem token (`has_credentials`,
`device_euis`).

## Contrato consumido pela UI

```
GET    /api/v1/tenant/{t}/applications/{a}/board-integrations
POST   .../board-integrations
PATCH  .../board-integrations/{id}
DELETE .../board-integrations/{id}
GET    .../board-integrations/{id}/deliveries?limit=20
GET    /api/v1/devices?app_id={a}
```

## Segurança

- Tokens apenas em campos `type=password`; nunca renderizados após salvar.
- Nenhum token em logs/estado global; PATCH envia só o que mudou.
- Exclusão/desabilitação com confirmação; efeito em até 30s (cache).

## Critérios de aceite

1. Usuário cria integração só pela UI, com URL e tokens por device.
2. Telemetria do sensor aparece no ThingsBoard e `deliveries` mostra
   `success`.
3. Editar/substituir/remover o token de um device não apaga os demais.
4. Listagem nunca expõe token; desabilitar para novas entregas em ≤30s.
5. Testes de componente, serviço e PATCH passando; nenhum arquivo de outro
   agente tocado.
