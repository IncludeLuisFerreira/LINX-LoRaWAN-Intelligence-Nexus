# Issue #78 — TLS 1.3 na borda e prova no gRPC

## Intenção

Fechar o RNF-004 no protocolo: a borda HTTPS do dashboard passa a aceitar
somente TLS 1.3 e o handshake gRPC SaaS↔agente é provado em TLS 1.3. Emissão
de certificado (Let's Encrypt/Certbot) e mTLS já existem e não mudam.

## Objetivos

- `client/frontend/nginx-tls.conf`: `ssl_protocols TLSv1.3;` (sem TLS 1.2).
- Teste dinâmico da borda: `openssl s_client -tls1_3` conclui; `-tls1_2` falha.
- Teste do gRPC: handshake mTLS real negocia TLS 1.3.
- Documentar a limitação do `grpcio` Python e o comportamento esperado.

## Não-objetivos

- Forçar TLS 1.2 off no gRPC: o `grpcio` 1.84 não expõe mínimo/máximo de TLS
  nas credenciais de servidor; as PRs upstream `grpc/grpc#43074` (core server
  credentials) e `grpc/grpc#43080` (migração Python) seguem abertas. A
  `grpc/grpc#43045` cobre apenas canais client. O default negocia 1.3 e o
  teste prova isso, mas um cliente que só ofereça 1.2 ainda seria aceito.
- Mosquitto/MQTT (issue #81) e ChirpStack client.
- Emissão/renovação de certificado, Let's Encrypt na AWS, fechar a porta 8000.
- Alterar mTLS ou tokens de serviço.

## Restrições

- `nginx:1.27-alpine` e `openssl` 3.x no CI/local.
- `grpcio >=1.84,<2.0`; API pública sem versão TLS.
- Nenhuma chave/certificado versionado.
- AGENTS.md: branch `feat/78-tls13` a partir de `origin/develop`, commits
  explícitos, sem merge automático.

## Abordagens

1. **Nginx 1.3-only + prova gRPC (escolhida).** Mudança pequena na borda,
   testes dinâmicos com `openssl`/`ssl` e documentação da limitação do gRPC.
2. Nginx + Mosquitto `tls_version tlsv1.3`. Cobre MQTT, mas amplia escopo além
   do texto da issue e arrisca clientes antigos.
3. Forçar 1.2 off no gRPC via fork/API nativa. Custo alto, manutenção de fork
   e API ainda não estável; descartada.

## Desenho

- `client/frontend/nginx-tls.conf`:
  - trocar `ssl_protocols TLSv1.2 TLSv1.3;` por `ssl_protocols TLSv1.3;`;
  - manter a lista Mozilla de `ssl_ciphers` (só afeta 1.2, inócua em 1.3);
  - comentário explicando que 1.2 foi desabilitado.
- `client/frontend/scripts/check-nginx-tls.sh`:
  - asserts estáticos: contém `ssl_protocols TLSv1.3;` e não contém
    `TLSv1.2`;
  - após o `nginx -t`, sobe um container nginx efêmero com os certs
    descartáveis, descobre a porta publicada, aguarda o handshake e verifica:
    - `openssl s_client -tls1_3 -brief` → sucesso e `Protocol version: TLSv1.3`;
    - `openssl s_client -tls1_2` → falha de handshake;
  - cleanup via trap (container e diretório temporário).
- `linx_core/services/agent_bridge/tests/test_mtls.py`:
  - novo teste `test_tls13_is_negotiated` usando `ssl` com CA, cert/key de
    cliente do fixture, `minimum_version=maximum_version=TLSv1_3` e ALPN `h2`;
  - assert `SSLSocket.version() == "TLSv1.3"`;
  - comentário sobre a limitação do `grpcio` e a PR upstream.
- Documentação:
  - `client/frontend/README.md`: handshake `TLSv1.2/1.3` → `TLSv1.3` e nota de
    que 1.2 é rejeitado;
  - `docs/comunicacao_entre_servicos.md` (seção mTLS): registrar que o gRPC
    negocia 1.3 por default e que desligar 1.2 depende da API futura do
    `grpcio`.

## Validação

```bash
# nginx estático + nginx -t + openssl 1.3/1.2
client/frontend/scripts/check-nginx-tls.sh

# gRPC mTLS + TLS 1.3
cd linx_core/services/agent_bridge && poetry run pytest -q tests/test_mtls.py
```

Manual:

```bash
openssl s_client -connect <host>:443 -tls1_3 -brief </dev/null
openssl s_client -connect <host>:443 -tls1_2 -brief </dev/null   # deve falhar
```

## Rollout e riscos

- Reload da borda após deploy; navegadores/clientes precisam suportar 1.3
  (suporte universal em browsers modernos desde 2018).
- O teste dinâmico depende de Docker e `openssl` com 1.3; o CI do frontend já
  roda o script.
- gRPC continua tecnicamente aceitando 1.2; isso fica documentado como
  pendência de dependência externa, não como configuração deste repositório.
