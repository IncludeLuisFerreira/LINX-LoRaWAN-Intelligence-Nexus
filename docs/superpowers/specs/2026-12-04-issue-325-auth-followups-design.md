# Issue #325 — follow-ups de JWT (`iss`/`aud`) e rehash do argon2id

## Intenção

Fechar os follow-ups restantes da issue #325 que ainda não estão no
`develop`: adicionar `iss`/`aud` aos JWTs emitidos pelo `identity_api`,
validar essas claims nos consumidores ativos e reexecutar o hash da senha no
login quando os parâmetros do argon2id mudarem (`check_needs_rehash`).

O `agent_bridge` está depreciado e será removido. O `client_agent`, seu
cliente gRPC e único consumidor de access token fora do `identity_api`, fica
**fora** desta issue. Nenhum arquivo de `middleware/services/client_agent` ou
`linx_core/services/agent_bridge` será alterado.

## Contexto verificado

- `identity_api/security.py` emite access, refresh e ticket WS com RS256 e
  `type`, mas sem `iss`/`aud`. `decode_access_token` não exige `exp`; um token
  assinado sem expiração e com `sub` de usuário ativo seria aceito.
- `decode_refresh_token` já exige `exp`, `sub` e `type`, mas não valida
  emissor nem audiência.
- `telemetry_consumer/routers/telemetry.py` valida ticket WS com RS256,
  `type=ws`, `app_id`, `sub` e expiração opcional; não exige `exp` nem valida
  `iss`/`aud`.
- `client_agent` valida access token com `python-jose`, mas será removido e
  não faz parte desta issue. `python-jose` rejeita qualquer token com `aud`
  quando o `audience` não é informado; como ele não recebe o novo parâmetro,
  access tokens novos passam a retornar `401` em `/api/v1/agent/me` até o
  serviço ser removido/desativado.
- `/auth/login` e `/auth/token` passam por `_authenticate`; `/auth/refresh`
  não recebe senha.

## Objetivos

- Emitir `iss` e `aud` em access, refresh e ticket WS.
- Validar assinatura, expiração, tipo, emissor e audiência exatos em cada
  consumidor ativo.
- Exigir as claims essenciais (`exp`, `sub`, `type`, `iss`, `aud`; no ticket
  WS também `app_id`).
- Rehashar a senha no login quando `password_hasher.check_needs_rehash`
  indicar parâmetros antigos.
- Cobrir emissão, validação, rejeição e rehash com testes.
- Documentar o novo contrato de claims e o impacto no rollout.

## Não-objetivos

- RBAC granular (#77), revogação/rotação de refresh (#76 já entregue),
  rate limiting (#79 já entregue) e convite (#80 já entregue).
- Alterar `client_agent`, `agent_bridge` ou o ticket WS do browser.
- Tornar emissor/audiências configuráveis por ambiente.
- Mudar TTLs, fluxo de refresh ou formato do cookie.
- Adicionar `permissions` ao access token.

## Decisões e alternativas

### 1. Audiências fixas por tipo de token (escolhida)

Constantes no código dos serviços:

| Claim | Access | Refresh | Ticket WS |
| --- | --- | --- | --- |
| `iss` | `linx-identity-api` | `linx-identity-api` | `linx-identity-api` |
| `aud` | `linx-platform` | `linx-identity-api` | `linx-telemetry` |

`identity_api` valida access com `aud=linx-platform` e refresh com
`aud=linx-identity-api`. `telemetry_consumer` valida ticket WS com
`aud=linx-telemetry`.

**Alternativas consideradas:**

1. **Configurável por env** (`JWT_ISSUER`, `JWT_AUDIENCE_*` nos três
   serviços). Rejeitada: adiciona superfície de configuração em Compose,
   Kubernetes e `.env.example`, com risco de dessincronização entre emissor e
   consumidores sem ganho real nesta fase.
2. **Transição tolerante** (aceitar tokens sem `iss`/`aud` por flag
   temporária). Rejeitada: mantém a validação enfraquecida por tempo
   indeterminado e exige uma segunda mudança para remover a tolerância.
3. **Escolhida:** constantes fixas, validação estrita. O custo é a
   invalidação dos tokens antigos no deploy.

### 2. Sem mudança no `client_agent`

O `agent_bridge` e o fluxo do `client_agent` estão depreciados. Não alterar
esse consumidor evita trabalho em código que será removido. O efeito colateral
é que `python-jose` rejeita tokens com `aud` sem `audience`, então os novos
access tokens retornam `401` no `client_agent` até ele ser removido. A
documentação e o rollout registram essa exceção consciente; o serviço deve ser
desativado antes do deploy do `identity_api` ou o endpoint aceita o `401`.

### 3. Rehash no `_authenticate`

Após senha válida e usuário ativo, `_authenticate` chama
`password_hasher.check_needs_rehash`. Se verdadeiro, calcula o novo hash e o
grava com um `UPDATE ... WHERE id = :id AND password_hash = :hash_anterior`
(compare-and-swap), antes de emitir a sessão. Se a senha tiver mudado entre a
verificação e o rehash, o update afeta zero linhas e o hash novo não
sobrescreve o da troca concorrente. A checagem fica no caminho compartilhado
por `/auth/login` e `/auth/token`; `/refresh` não tem senha e não participa.

**Alternativa rejeitada:** rehash em background. Introduz concorrência e
estado extra sem benefício para uma operação rara e barata.

## Contrato de claims

| Token | Claims |
| --- | --- |
| Access | `iss`, `aud`, `sub`, `email`, `is_admin`, `type=access`, `iat`, `exp` |
| Refresh | `iss`, `aud`, `sub`, `type=refresh`, `jti`, `iat`, `exp` |
| Ticket WS | `iss`, `aud`, `sub`, `type=ws`, `app_id`, `jti`, `iat`, `exp` |

Regras de validação:

- Access: `aud=linx-platform`, `type=access`, `exp`/`sub`/`iss`/`aud`
  obrigatórios; usuário precisa existir e estar ativo no banco.
- Refresh: `aud=linx-identity-api`, `type=refresh`, `exp`/`sub`/`iss`/`aud`
  obrigatórios; `sub` precisa ser UUID.
- Ticket WS: `aud=linx-telemetry`, `type=ws`, `app_id` obrigatório e igual ao
  path, `sub` não vazio, `exp` obrigatório.

## Rollout

- A imagem do `identity_api` e o `telemetry_consumer` devem subir juntos.
- Access tokens antigos deixam de ser aceitos no `identity_api`; expiram em
  até 15 min.
- Refresh tokens antigos (cookie de 7 dias) deixam de ser aceitos; o usuário
  precisa fazer login novamente.
- Tickets WS antigos têm TTL de 60 s; impacto desprezível.
- O `client_agent` depreciado não é alterado e passa a retornar `401` para os
  novos access tokens (`python-jose` rejeita `aud` sem `audience`). Desative-o
  antes do deploy do `identity_api` ou aceite o `401` em `/api/v1/agent/me`
  até a remoção.

## Arquivos previstos

- `linx_core/services/identity_api/src/identity_api/security.py`
  - constantes de emissor/audiência;
  - `iss`/`aud` na emissão;
  - validação estrita de access e refresh;
  - helper de `check_needs_rehash`.
- `linx_core/services/identity_api/src/identity_api/routes/auth.py`
  - rehash após autenticação válida.
- `linx_core/services/identity_api/tests/test_security.py`
- `linx_core/services/identity_api/tests/test_auth.py`
- `linx_core/services/identity_api/tests/test_control_plane_auth.py`
- `linx_core/services/identity_api/tests/test_rehash_concurrency.py`
- `client/services/telemetry_consumer/src/telemetry_consumer/routers/telemetry.py`
- `client/services/telemetry_consumer/tests/jwt_helpers.py`
- `client/services/telemetry_consumer/tests/test_routers.py`
- `tests/integration/telemetry/conftest.py` (ticket WS de teste)
- `docs/comunicacao_entre_servicos.md`
- esta spec

## Critérios de aceite

- Access, refresh e ticket WS emitidos contêm `iss` e `aud` corretos.
- Access token sem `exp`, sem `iss`, sem `aud`, com `iss` errado ou `aud`
  errada retorna `401` no `identity_api`.
- Refresh token com audiência de access, `iss` errado ou `aud` errada retorna
  `401`.
- Ticket WS sem `exp`, sem `iss`, sem `aud`, `aud` errada ou `app_id` ausente
  fecha com `4401`.
- `/auth/login` e `/auth/token` regravam hash argon2id antigo; hash atual não
  é regravado.
- `client_agent` e `agent_bridge` permanecem intocados; o impacto do `401`
  nos access tokens novos está documentado no rollout.
- `pytest`, `black --check`, `isort --check`, `flake8` e `mypy` passam no
  `identity_api` e no `telemetry_consumer`.

## Verificação

```bash
cd linx_core/services/identity_api
poetry run pytest -q
poetry run black --check --diff .
poetry run isort --check --diff .
poetry run flake8 src/ tests/
poetry run mypy src/ tests/

cd client/services/telemetry_consumer
poetry run pytest -q
poetry run black --check --diff .
poetry run isort --check --diff .
poetry run flake8 src/ tests/
poetry run mypy src/ tests/
```

Teste manual após subir o stack:

```bash
# login devolve access com iss/aud
curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@example.com","password":"..."}' | jq -r .access_token \
  | cut -d. -f2 | base64 -d 2>/dev/null | jq '{iss,aud,type,exp}'

# token sem aud: 401
# token com aud de refresh: 401
```

## O que fica para o builder

- Nomes exatos dos helpers de teste e organização dos casos negativos.
- Detalhes de formatação (black/isort) e mensagens de log.
- Texto final da seção de documentação.
