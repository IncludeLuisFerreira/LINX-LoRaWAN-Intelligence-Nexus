# Integração ThingsBoard pela UI do LINX — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Um admin de tenant configura a saída para o ThingsBoard pela página da aplicação, colando URL e access tokens por `dev_eui`, e acompanha as entregas.

**Architecture:** Card React no padrão de `WebhooksCard`/`NetworkConnectionsCard`, consumindo as rotas JWT de `board-integrations` já existentes. Único ajuste de backend: PATCH mescla credenciais e aceita `remove_device_euis` para edição segura sem expor tokens.

**Tech Stack:** React 19 + TypeScript, Vitest + Testing Library, Axios (`services/api`), FastAPI/SQLAlchemy (PATCH).

**Spec:** `docs/superpowers/specs/2026-12-14-board-integration-ui-design.md`

## Global Constraints

- Não tocar em `client/frontend/src/components/layout/*`, `routes.tsx`,
  `pages/profile/*`, `services/profile*`, `mocks/handlers.ts` (trabalho de outro
  agente no working tree).
- Tokens nunca renderizados após salvar; inputs `type="password"`.
- Uma integração `thingsboard` por aplicação (unique no banco).
- Backend não expõe token: usar `has_credentials`/`device_euis`.
- Textos/commits em português; `git add` explícito.
- Testes: `npm run test -- --run <arquivo>` e `npm run lint` em
  `client/frontend`; backend `poetry -C linx_core/services/control_api run
  pytest tests/test_board_integrations.py -q`.

## Review Focus

1. Editar token de um device sem apagar os demais (merge no PATCH).
2. Remover token de um device mantendo o restante.
3. Device sem token não é enviado e a UI deixa claro que está “sem envio”.
4. Listagem/reabertura do modal nunca mostra token salvo.
5. URL inválida ou vazia bloqueia submit (http/https).

---

### Task 1: PATCH mescla credenciais e remove por device

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/routes/board_integrations.py`
- Test: `linx_core/services/control_api/tests/test_board_integrations.py`

**Interfaces:**
- Produces: `BoardIntegrationUpdate.remove_device_euis: list[str] | None`;
  PATCH com `credentials` mescla `device_tokens`; `remove_device_euis` remove
  chaves; sem credenciais/remoções o blob é preservado.

- [ ] **Step 1: Write the failing test**

```python
def test_patch_merges_and_removes_device_tokens(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    created = client.post(
        _path(tenant, application), headers=headers,
        json={"kind": "thingsboard", "config": {"base_url": "https://tb"},
              "credentials": {"device_tokens": {"a": "t1", "b": "t2"}}},
    ).json()
    url = f"{_path(tenant, application)}/{created['id']}"

    merged = client.patch(url, headers=headers, json={
        "credentials": {"device_tokens": {"b": "t2b", "c": "t3"}},
    })
    assert merged.status_code == 200
    assert merged.json()["device_euis"] == ["a", "b", "c"]

    removed = client.patch(url, headers=headers, json={
        "remove_device_euis": ["a"],
    })
    assert removed.status_code == 200
    assert removed.json()["device_euis"] == ["b", "c"]
    assert "t2b" not in removed.text and "t3" not in removed.text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_board_integrations.py::test_patch_merges_and_removes_device_tokens -q`
Expected: FAIL (PATCH substitui: `device_euis == ["b","c"]` após merge).

- [ ] **Step 3: Implement merge/remove**

- Em `BoardIntegrationUpdate`, adicionar `remove_device_euis: list[str] | None`.
- No PATCH: se `credentials is not None`, descriptografar o atual
  (`_decrypt_credentials`), aplicar `{**atual, **novos}`; se
  `remove_device_euis`, remover essas chaves; cifrar o mapa final (mapa vazio →
  `credentials_encrypted=None`).
- Manter `_encrypt_credentials` como está.

- [ ] **Step 4: Run tests to verify they pass**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_board_integrations.py -q`
Expected: PASS (7 testes).

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/routes/board_integrations.py \
  linx_core/services/control_api/tests/test_board_integrations.py
git commit -m "feat(boards): PATCH de credenciais mescla e remove tokens por device"
```

---

### Task 2: Serviço TypeScript da integração

**Files:**
- Create: `client/frontend/src/services/boardIntegration.ts`
- Test: `client/frontend/src/services/boardIntegration.test.ts`

**Interfaces:**
- Produces: `BoardIntegration`, `BoardDelivery`,
  `CreateBoardIntegrationInput`, `UpdateBoardIntegrationInput`,
  `boardIntegrationService.list/create/patch/remove/listDeliveries` com path
  `/tenant/{tenantId}/applications/{appId}/board-integrations`.

- [ ] **Step 1: Write the failing test**

```typescript
it('creates integration with tokens and lists deliveries', async () => {
  const created = { id: 'bi-1', kind: 'thingsboard' };
  const get = vi.spyOn(api, 'get').mockResolvedValue({ data: [created] });
  const post = vi.spyOn(api, 'post').mockResolvedValue({ data: created });

  await expect(
    boardIntegrationService.create('t1', 'a1', {
      kind: 'thingsboard',
      config: { base_url: 'https://tb', mode: 'device_token' },
      credentials: { device_tokens: { aabb: 'tok' } },
    }),
  ).resolves.toEqual(created);
  expect(post).toHaveBeenCalledWith(
    '/tenant/t1/applications/a1/board-integrations',
    expect.objectContaining({ kind: 'thingsboard' }),
  );

  await boardIntegrationService.list('t1', 'a1');
  expect(get).toHaveBeenCalledWith(
    '/tenant/t1/applications/a1/board-integrations',
    { params: { skip: 0, limit: 100 } },
  );
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd client/frontend && npm run test -- --run src/services/boardIntegration.test.ts`
Expected: FAIL (`Cannot find module`).

- [ ] **Step 3: Implement service**

Tipos espelhando a API: `has_credentials`, `device_euis`, `config`; delivery com
`event_id` **string** (pode ser uuid4/uuid5). `list` paginado com
`{ params: { skip: 0, limit: 100 } }` como em `webhook.ts`;
`listDeliveries(..., limit = 20)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd client/frontend && npm run test -- --run src/services/boardIntegration.test.ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/frontend/src/services/boardIntegration.ts \
  client/frontend/src/services/boardIntegration.test.ts
git commit -m "feat(frontend): serviço de integração ThingsBoard"
```

---

### Task 3: Card — estado vazio, criação e mapeamento de tokens

**Files:**
- Create: `client/frontend/src/pages/applications/BoardIntegrationCard.tsx`
- Test: `client/frontend/src/pages/applications/BoardIntegrationCard.test.tsx`

**Interfaces:**
- Consumes: `boardIntegrationService`, `deviceService.listByApp`,
  `useAsyncData`, `Card/Modal/Input/Button/Alert/Table/Badge/Spinner`.
- Produces: `BoardIntegrationCard({ tenantId, appId })`; modal de conexão;
  submit cria `{kind:"thingsboard", config:{base_url, mode:"device_token"},
  credentials:{device_tokens}}` apenas com tokens preenchidos.

- [ ] **Step 1: Write the failing test**

```typescript
it('creates integration with URL and per-device tokens', async () => {
  serviceMock.list.mockResolvedValue([]);
  deviceMock.listByApp.mockResolvedValue([
    { id: 'd1', dev_eui: 'aabb', nickname: 'Sensor', app_id: 'a1' },
  ]);
  serviceMock.create.mockResolvedValue({ id: 'bi-1' });
  renderCard();

  expect(await screen.findByText('Nenhuma integração')).toBeTruthy();
  await userEvent.click(screen.getByRole('button', { name: 'Conectar ThingsBoard' }));
  await userEvent.type(screen.getByLabelText('URL do ThingsBoard'), 'https://tb.test');
  await userEvent.type(screen.getByLabelText('Token do device aabb'), 'tok-device');
  await userEvent.click(screen.getByRole('button', { name: 'Salvar integração' }));

  await waitFor(() => expect(serviceMock.create).toHaveBeenCalledWith(
    't1', 'a1', expect.objectContaining({
      config: { base_url: 'https://tb.test', mode: 'device_token' },
      credentials: { device_tokens: { aabb: 'tok-device' } },
    }),
  ));
});

it('rejects non-http URL', async () => { /* submit "ftp://x" → alerta, sem create */ });
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd client/frontend && npm run test -- --run src/pages/applications/BoardIntegrationCard.test.tsx`
Expected: FAIL (componente não existe).

- [ ] **Step 3: Implement card (criação)**

- `useAsyncData` para integrações e devices em paralelo (`Promise.all`).
- Estado vazio com título “Nenhuma integração” e os 3 passos do ThingsBoard.
- Modal: input URL (`label="URL do ThingsBoard"`, placeholder
  `https://thingsboard.exemplo.com`), lista de devices com
  `label="Token do device {dev_eui}"` (`type=password`), contagem de tokens.
- Validação: URL `^https?://`; ao menos um token; mensagens via `Alert`.
- Após criar: fechar modal, `reload()`, alerta de sucesso.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd client/frontend && npm run test -- --run src/pages/applications/BoardIntegrationCard.test.tsx`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/frontend/src/pages/applications/BoardIntegrationCard.tsx \
  client/frontend/src/pages/applications/BoardIntegrationCard.test.tsx
git commit -m "feat(frontend): card de integração ThingsBoard com mapeamento por device"
```

---

### Task 4: Edição segura de tokens, habilitar/desabilitar e excluir

**Files:**
- Modify: `client/frontend/src/pages/applications/BoardIntegrationCard.tsx`
- Test: `client/frontend/src/pages/applications/BoardIntegrationCard.test.tsx`

**Interfaces:**
- Consumes: `boardIntegrationService.patch` com `{config?, credentials?,
  remove_device_euis?, enabled?}`.
- Produces: ações “Substituir token”, “Remover token”, “Desabilitar/Habilitar”,
  “Excluir integração”.

- [ ] **Step 1: Write the failing test**

```typescript
it('replaces one token without sending others', async () => {
  serviceMock.list.mockResolvedValue([{
    id: 'bi-1', kind: 'thingsboard', enabled: true,
    config: { base_url: 'https://tb', mode: 'device_token' },
    has_credentials: true, device_euis: ['aabb', 'ccdd'],
  }]);
  deviceMock.listByApp.mockResolvedValue([
    { id: 'd1', dev_eui: 'aabb' }, { id: 'd2', dev_eui: 'ccdd' },
  ]);
  renderCard();

  await userEvent.click(await screen.findByRole('button', { name: 'Editar integração' }));
  await userEvent.type(screen.getByLabelText('Novo token para aabb'), 'novo');
  await userEvent.click(screen.getByRole('button', { name: 'Salvar integração' }));

  await waitFor(() => expect(serviceMock.patch).toHaveBeenCalledWith(
    't1', 'a1', 'bi-1', expect.objectContaining({
      credentials: { device_tokens: { aabb: 'novo' } },
    }),
  ));
  expect(serviceMock.patch.mock.calls[0][3].credentials.device_tokens)
    .not.toHaveProperty('ccdd');
});

it('removes a token via remove_device_euis', async () => { /* ... */ });
it('toggles enabled with confirmation', async () => { /* ... */ });
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd client/frontend && npm run test -- --run src/pages/applications/BoardIntegrationCard.test.tsx`
Expected: FAIL (ações ausentes).

- [ ] **Step 3: Implement edit/toggle/delete**

- Modal de edição: URL preenchida; devices mapeados mostram
  `Badge “token configurado”` + “Remover token” (`remove_device_euis`) e input
  “Novo token para {dev_eui}” para substituir; não mapeados mostram input
  normal.
- Enviar apenas campos alterados; nunca reenviar tokens existentes.
- Excluir com `ConfirmDialog`; toggle via `PATCH {enabled}` com confirmação ao
  desabilitar.
- Estado da UI após ação: `reload()` e `Alert` de sucesso/erro.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd client/frontend && npm run test -- --run src/pages/applications/BoardIntegrationCard.test.tsx`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/frontend/src/pages/applications/BoardIntegrationCard.tsx \
  client/frontend/src/pages/applications/BoardIntegrationCard.test.tsx
git commit -m "feat(frontend): edição de tokens e gestão da integração ThingsBoard"
```

---

### Task 5: Modal de entregas

**Files:**
- Modify: `client/frontend/src/pages/applications/BoardIntegrationCard.tsx`
- Test: `client/frontend/src/pages/applications/BoardIntegrationCard.test.tsx`

**Interfaces:**
- Consumes: `boardIntegrationService.listDeliveries`.
- Produces: modal “Entregas” com 20 últimas, colunas status/tentativas/HTTP/
  erro/quando, botão “Atualizar”.

- [ ] **Step 1: Write the failing test**

```typescript
it('shows recent deliveries with status and error', async () => {
  serviceMock.list.mockResolvedValue([{ id: 'bi-1', kind: 'thingsboard' }]);
  serviceMock.listDeliveries.mockResolvedValue([{
    id: 1, event_id: 'e1', event_type: 'up', status: 'failed',
    attempts: 2, last_status_code: 500, last_error: 'HTTP 500',
    created_at: '2026-12-14T10:00:00Z',
  }]);
  renderCard();
  await userEvent.click(await screen.findByRole('button', { name: 'Entregas' }));
  expect(await screen.findByText('failed')).toBeTruthy();
  expect(screen.getByText('HTTP 500')).toBeTruthy();
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd client/frontend && npm run test -- --run src/pages/applications/BoardIntegrationCard.test.tsx`
Expected: FAIL (botão/modal ausentes).

- [ ] **Step 3: Implement deliveries modal**

`Table` com badges (`success` verde, `failed` amarelo, `dead` vermelho,
`pending` cinza), `formatDate`, estado vazio e botão Atualizar chamando
`listDeliveries(..., 20)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd client/frontend && npm run test -- --run src/pages/applications/BoardIntegrationCard.test.tsx`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/frontend/src/pages/applications/BoardIntegrationCard.tsx \
  client/frontend/src/pages/applications/BoardIntegrationCard.test.tsx
git commit -m "feat(frontend): acompanhamento de entregas do ThingsBoard"
```

---

### Task 6: Inserir o card na página da aplicação

**Files:**
- Modify: `client/frontend/src/pages/applications/ApplicationDetailPage.tsx:37-39,351-354`
- Test: `client/frontend/src/pages/applications/ApplicationDetailPage.test.tsx`

**Interfaces:**
- Consumes: `BoardIntegrationCard`.
- Produces: card renderizado entre `NetworkConnectionsCard` e
  `NotificationContactsCard`.

- [ ] **Step 1: Write the failing test**

```typescript
it('renders the ThingsBoard integration card', async () => {
  renderPage();
  expect(await screen.findByText('Integração ThingsBoard')).toBeTruthy();
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd client/frontend && npm run test -- --run src/pages/applications/ApplicationDetailPage.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement wiring**

Importar e renderizar `<BoardIntegrationCard tenantId={tenantId} appId={appId} />`
após `NetworkConnectionsCard`. Mockar os novos serviços no teste da página se
necessário.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd client/frontend && npm run test -- --run src/pages/applications/ApplicationDetailPage.test.tsx`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add client/frontend/src/pages/applications/ApplicationDetailPage.tsx \
  client/frontend/src/pages/applications/ApplicationDetailPage.test.tsx
git commit -m "feat(frontend): integração ThingsBoard na página da aplicação"
```

---

### Task 7: Validação final e runbook

**Files:**
- Create: `docs/runbooks/thingsboard-ui.md`
- Verify: suítes

**Interfaces:**
- Produces: passo a passo para usuário comum + evidências de validação.

- [ ] **Step 1: Rodar testes e lint**

```bash
cd client/frontend && npm run test -- --run && npm run lint
poetry -C linx_core/services/control_api run pytest tests/test_board_integrations.py -q
```

- [ ] **Step 2: Validar no navegador**

Subir stack, abrir aplicação, criar integração com URL
`http://tb-demo:9090` e token do device; publicar uplink; abrir “Entregas” e
confirmar `success`; conferir Latest telemetry no ThingsBoard.

- [ ] **Step 3: Escrever runbook**

Passos: criar device no TB com nome = `dev_eui`, copiar token, abrir card no
LINX, preencher URL/token, salvar, acompanhar entregas; troubleshooting
(`dead`/`failed`/sem entrega) e aviso sobre URL interna.

- [ ] **Step 4: Commit**

```bash
git add docs/runbooks/thingsboard-ui.md
git commit -m "docs(boards): runbook da integração ThingsBoard pela UI"
```
