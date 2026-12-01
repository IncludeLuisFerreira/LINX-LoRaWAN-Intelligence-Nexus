# Issue #325 — ticket de WebSocket na suíte de integração

## Intenção

Fechar o único check vermelho da PR #326: os testes ponta-a-ponta ainda abrem o
`/ws/telemetry/{app_id}` com `X-Service-Token`, mas o `telemetry_consumer`
passou a exigir um ticket JWT `type=ws` emitido pelo `identity_api` e fecha com
`4401` sem ticket válido.

Objetivo: a suíte de integração exercitar o contrato real de autenticação do
WebSocket, sem enfraquecer o código de produção nem commitar chave privada.

## Não-objetivos

- Rate limiting do login (#79), refresh/revogação (#76), RBAC granular (#77),
  convite (#80), `iss`/`aud` e `check_needs_rehash`.
- Alterar a autenticação do REST `/telemetry` (continua com
  `TELEMETRY_SERVICE_TOKEN`).
- Subir o `identity_api` completo na stack de integração.

## Abordagens consideradas

1. **Ticket real no fixture (escolhida).** A suíte gera um par RSA de teste em
   memória, injeta a chave pública no `telemetry_consumer` via ambiente do
   compose e assina um ticket `type=ws` com a chave privada efêmera. Testa o
   mesmo contrato de produção sem tocar no código dos serviços.
2. Subir `identity_api` na stack e chamar `POST /api/v1/auth/ws-ticket`.
   Mais ponta-a-ponta, mas exige Postgres, seed de usuário e mais um serviço.
3. Desligar a validação do ticket na stack de teste. Rápido, porém cria um modo
   que não existe em produção. Descartada.

## Desenho

- `tests/integration/pyproject.toml`: adicionar `PyJWT` e `cryptography` como
  dependências da suíte; regenerar `tests/integration/poetry.lock`.
- `tests/integration/telemetry/conftest.py`:
  - gerar par RSA 2048 em memória no import do módulo (chave efêmera, nada
    commitado);
  - exportar `JWT_PUBLIC_KEY` em `os.environ` com o PEM escapado (`\n`), formato
    que o `ConsumerSettings` já normaliza;
  - `_ws_ticket(app_id)` assina JWT RS256 com `sub`, `type=ws`, `app_id`, `iat`
    e `exp` de 60 s;
  - `ws_open` monta `?ticket=<urlencoded>` e deixa de enviar `X-Service-Token`.
- `tests/integration/telemetry/docker-compose.stack.yml`: passar
  `JWT_PUBLIC_KEY=${JWT_PUBLIC_KEY:-}` ao `telemetry_consumer`; sem chave o
  WebSocket falha fechado, e os comandos manuais do README continuam subindo a
  stack.
- `tests/integration/telemetry/README.md`: documentar o fluxo do ticket e a
  chave efêmera.
- Código de produção intocado.

## Riscos e mitigação

- PEM multilinha na interpolação do compose: exportar com `\n` literal; o
  validador do consumer converte para quebras de linha.
- Ticket de 60 s expirando antes do connect: assinatura feita imediatamente
  antes de cada `ws_connect`.
- Chave privada em log/artefato: gerada em memória, nunca escrita em disco.

## Validação

- `tests/integration/run.sh` verde (inclui os 2 testes que falhavam).
- `pytest` do `telemetry_consumer`, `identity_api`, `client_agent`,
  `docker_provisioner` e `shared`.
- Linters já usados pela PR nos serviços alterados.
