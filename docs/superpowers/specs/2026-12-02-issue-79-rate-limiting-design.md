# Issue #79 — Rate limiting com slowapi e Redis

## Intenção

Fechar o RNF de proteção contra abuso da API: toda requisição HTTP do
`identity_api` passa a ter limite global de **100 req/min por IP**, e as duas
portas de login (`POST /api/v1/auth/login` e `POST /api/v1/auth/token`) passam a
compartilhar um limite de **10 req/min por IP**. O contador fica no Redis para
valer entre réplicas; a 11ª tentativa de login em menos de um minuto retorna
`429`.

A motivação é mitigar brute-force de credenciais e abuso genérico da API sem
derrubar o serviço quando o Redis falhar.

## Objetivos

- Limite global de `100/minute` por IP em todas as rotas HTTP, exceto `/health`.
- Limite compartilhado de `10/minute` por IP entre `/auth/login` e `/auth/token`.
- Resposta `429` com `Retry-After` e headers `X-RateLimit-*`.
- Contadores compartilhados entre réplicas via Redis.
- IP real do cliente atrás dos dois nginx (borda TLS + nginx interno).
- `/health` isento para não quebrar readiness/liveness.
- Em produção, o startup recusa storage em memória.
- Redis indisponível: falha aberta com log, sem transformar a API em 500.

## Não-objetivos

- Limite por e-mail, usuário, tenant ou API key.
- Proteção contra ataque distribuído (muitos IPs) ou WAF.
- Redis com senha/TLS ou persistência dos contadores.
- Rate limiting em gRPC, MQTT, WebSocket ou telemetry_consumer.
- Alterar o frontend ou a borda TLS.
- Substituir autenticação/RBAC.

## Restrições

- `slowapi` `==0.1.10` (pin exato: o middleware de compatibilidade usa
  helpers privados desta versão).
- `redis` `>=5.0,<6.0`; **não** instalar `slowapi[redis]`, cujo extra pina
  `redis<4`.
- `identity_api` roda Python 3.12, FastAPI síncrono nos endpoints de auth.
- O stack `linx_core` ainda não tem Redis; o Redis do `infra/` pertence ao
  ChirpStack e não está na rede `linx-network`.
- Kubernetes roda 2 réplicas de `identity_api`; storage em memória seria
  por pod e não atende.
- Nenhum segredo/porta pública nova: Redis acessível só pela rede interna.

## Abordagens consideradas

1. **slowapi com limite global, middleware de compatibilidade e limite
   compartilhado (escolhida).** Usa `default_limits` + middleware para todas as
   rotas, e `shared_limit` para unir login/token. Menos código, cobre rotas
   futuras e mantém o 429 padrão da biblioteca.
2. **Decorators manuais em cada rota.** Rejeitada: qualquer rota nova fica sem
   limite por esquecimento e o limite global deixa de ser garantido.
3. **Middleware próprio com Redis (`INCR`/`EXPIRE`).** Rejeitada: reimplementa
   janela, headers, fallback e tratamento de erro que o slowapi já entrega;
   aumenta a superfície de bugs.

## Desenho

### Componentes e arquivos

| Arquivo | Ação | Responsabilidade |
| --- | --- | --- |
| `linx_core/services/identity_api/pyproject.toml` | editar | Adicionar `slowapi` e `redis`. |
| `linx_core/services/identity_api/src/identity_api/config.py` | editar | Configuração `RATE_LIMIT_*` e validação de produção. |
| `linx_core/services/identity_api/src/identity_api/rate_limit.py` | criar | Instância única do `Limiter`. |
| `linx_core/services/identity_api/src/identity_api/main.py` | editar | `app.state.limiter`, handler 429, middleware e `/health` isento. |
| `linx_core/services/identity_api/src/identity_api/routes/auth.py` | editar | `Request` e `shared_limit` em `/login` e `/token`. |
| `linx_core/services/identity_api/tests/conftest.py` | editar | Storage em memória e limiter desabilitado por padrão nos testes. |
| `linx_core/services/identity_api/tests/test_rate_limit.py` | criar | Limite global, health isento, falha aberta e proxy. |
| `linx_core/services/identity_api/tests/test_auth.py` | editar | 11º login/token retorna 429; contador compartilhado. |
| `linx_core/services/identity_api/tests/test_startup_config.py` | editar | Validação de storage em produção. |
| `linx_core/docker-compose.yml` | editar | Serviço `redis`, env e dependência saudável. |
| `linx_core/.env.example` | editar | Variáveis de rate limit documentadas. |
| `infra/kubernetes/base/redis.yaml` | criar | Deployment + Service Redis interno. |
| `infra/kubernetes/base/linx-config.yaml` | editar | `RATE_LIMIT_STORAGE_URI` e `FORWARDED_ALLOW_IPS`. |
| `infra/kubernetes/base/identity-api.yaml` | editar | Init container aguardando Redis. |
| `infra/kubernetes/base/kustomization.yaml` | editar | Incluir `redis.yaml`. |
| `infra/kubernetes/README.md` | editar | Runbook e verificação. |
| `linx_core/README.md` | editar | Documentar limites e verificação. |

### Configuração

Novos campos em `IdentitySettings`:

```python
rate_limit_storage_uri: str = "memory://"
rate_limit_default: str = "100/minute"
rate_limit_login: str = "10/minute"
```

Regras:

- `RATE_LIMIT_STORAGE_URI` aceita `memory://`, `redis://` e `rediss://`.
- Em `ENVIRONMENT=production`, `memory://` é rejeitado no startup.
- `RATE_LIMIT_DEFAULT` e `RATE_LIMIT_LOGIN` são strings do formato do `limits`.
- Em desenvolvimento/teste, o default é memória; Compose e K8s sobrescrevem
  para Redis.

### Limiter

`identity_api/rate_limit.py` cria uma única instância:

```python
limiter = Limiter(
    key_func=get_remote_address,
    default_limits=[settings.rate_limit_default],
    storage_uri=settings.rate_limit_storage_uri,
    headers_enabled=True,
    swallow_errors=True,
    key_prefix="identity_api",
)
```

- `swallow_errors=True`: Redis fora do ar gera log e a requisição segue sem
  limite; a API não cai. Isso é uma decisão consciente de disponibilidade.
- `headers_enabled=True`: respostas limitadas e `429` trazem
  `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` e
  `Retry-After`.
- `key_prefix="identity_api"` isola as chaves no Redis.

### Aplicação

Em `create_app()`:

1. `application.state.limiter = limiter`.
2. `application.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)`.
3. `application.add_middleware(IdentityRateLimitMiddleware)`.
4. `/health` recebe `@limiter.exempt` (GET e HEAD), para probes de Docker/K8s.

O `IdentityRateLimitMiddleware` aplica o limite global a qualquer rota sem
decorator. Rotas com `@limiter.*` são avaliadas pelo decorator, não pelo
middleware, evitando contagem dupla.

Motivo do middleware próprio: no FastAPI 0.141, routers incluídos via
`include_router` aparecem como `_IncludedRouter` sem `endpoint`; o
`SlowAPIMiddleware` do slowapi 0.1.10 não os resolve e pula o limite
silenciosamente. O middleware do projeto resolve o handler com
`fastapi.routing.iter_route_contexts`, inicializa
`request.state.view_rate_limit = None` (para a falha aberta do Redis não virar
500) e reutiliza os helpers do slowapi 0.1.10. Por depender de helpers
privados, a versão do slowapi é fixada em `0.1.10`; subir a versão exige revisar
o shim.

### Login e token

Ambos os endpoints recebem `request: Request` e o mesmo decorator:

```python
@limiter.shared_limit(settings.rate_limit_login, scope="auth_login")
```

- `/api/v1/auth/login` (JSON) e `/api/v1/auth/token` (form OAuth2) compartilham
  o contador `auth_login`.
- O limite de 10/min substitui o global para essas rotas (é mais restritivo).
- A checagem ocorre antes de consultar o banco, então tentativas de brute-force
  não geram carga de autenticação.

### IP real atrás de proxies

`get_remote_address` lê `request.client.host`. O uvicorn já implementa
`ProxyHeadersMiddleware` e reescreve `scope["client"]` a partir do
`X-Forwarded-For` quando o peer TCP está em uma rede confiável; ele percorre o
header da direita para a esquerda e ignora valores forjados à esquerda.

Configuração:

- Compose: `FORWARDED_ALLOW_IPS=172.16.0.0/12,10.0.0.0/8,192.168.0.0/16`
  (redes privadas usadas pelos containers nginx).
- K8s: `FORWARDED_ALLOW_IPS=10.0.0.0/8` (pod network do k3s).
- Nunca usar `*`: a porta 8000 do Compose continua publicada e um cliente
  direto poderia forjar `X-Forwarded-For`.

Se o peer não estiver na lista confiável, o header é ignorado e o limite usa o
IP TCP real.

### Redis

Compose (`linx_core/docker-compose.yml`):

```yaml
redis:
  image: redis:7-alpine
  restart: unless-stopped
  command: ["redis-server", "--save", "", "--appendonly", "no"]
  expose:
    - "6379"
  healthcheck:
    test: ["CMD", "redis-cli", "ping"]
    interval: 10s
    timeout: 3s
    retries: 5
    start_period: 5s
```

- Sem `ports`: não exposto no host.
- Sem volume: contadores são efêmeros; reinício zera limites.
- `identity_api` recebe `RATE_LIMIT_STORAGE_URI=redis://redis:6379/0` e
  `depends_on: redis: condition: service_healthy`.

K8s (`infra/kubernetes/base/redis.yaml`):

- Deployment `redis` com a mesma imagem/comando, `containerPort: 6379`,
  readiness/liveness `redis-cli ping`.
- Service `redis` ClusterIP na porta 6379.
- `linx-config` aponta `RATE_LIMIT_STORAGE_URI` para
  `redis://redis.linx.svc.cluster.local:6379/0`.
- `identity-api.yaml` ganha init container `wait-for-redis` que tenta
  `redis.from_url(os.environ["RATE_LIMIT_STORAGE_URI"]).ping()` por até 30s.
- `kustomization.yaml` inclui `redis.yaml`.

### Falha do Redis

Com `swallow_errors=True`, erros de storage são logados e a requisição segue.
O limite fica temporariamente inativo; um alerta de logs
`Failed to rate limit` deve ser monitorado. Não há fallback em memória porque
ele seria por réplica e daria uma falsa sensação de proteção distribuída.

## Critérios de aceite

- [ ] 101 requisições do mesmo IP em menos de 1 min: a 101ª retorna `429`.
- [ ] 11ª tentativa de login em `/auth/login` retorna `429` com `Retry-After`.
- [ ] 11ª tentativa de login em `/auth/token` retorna `429`.
- [ ] Cinco tentativas em cada endpoint somam 10 e a 11ª retorna `429`
      (contador compartilhado).
- [ ] `/health` não retorna `429` em 101 requisições.
- [ ] Redis é o storage no Compose e no K8s; produção recusa `memory://`.
- [ ] Redis fora do ar não gera 500; a requisição segue e o erro é logado.
- [ ] IP atrás de proxy confiável é o IP do cliente, não o do nginx.

## Testes e verificação

Unitários/integração (pytest, storage em memória):

```bash
cd linx_core/services/identity_api
poetry run pytest -q
```

Verificação estática:

```bash
poetry run black --check src tests
poetry run isort --check-only src tests
poetry run flake8 src tests
poetry run mypy src tests
```

Compose:

```bash
docker compose -f linx_core/docker-compose.yml config -q
docker compose -f linx_core/docker-compose.yml up -d redis
docker compose -f linx_core/docker-compose.yml exec redis redis-cli ping
```

Manual com a API no ar (substituir host/credenciais):

```bash
for i in $(seq 1 11); do
  curl -s -o /dev/null -w '%{http_code}\n' \
    -X POST "http://localhost:8000/api/v1/auth/login" \
    -H 'Content-Type: application/json' \
    -d '{"email":"naoexiste@example.com","password":"errada"}'
done
# esperado: dez 401 e o 11º 429
```

K8s:

```bash
kubectl kustomize infra/kubernetes/base >/dev/null
```

## Riscos e mitigação

- **NAT compartilhado:** vários usuários atrás do mesmo IP dividem o limite.
  É o comportamento pedido pela issue; limite por usuário/e-mail fica como
  evolução.
- **XFF forjado:** só confiar em proxies nas redes listadas; nunca `*`.
- **Redis fora do ar:** falha aberta consciente; monitorar logs.
- **Testes flaky:** limiter desabilitado por autouse e storage `memory://`;
  testes de limite habilitam/resetam explicitamente.
- **slowapi alpha:** versão fixada em `0.1.10`; testes cobrem o contrato 429 e
  o shim precisa ser revisto a cada upgrade.
- **Probes K8s:** `/health` isento evita que kubelet compartilhe bucket com
  tráfego de usuários.

## Rollout

1. Subir Redis e validar saúde.
2. Aplicar ConfigMap/Secret e o novo `identity_api`.
3. Em K8s, aplicar `redis.yaml` e o init container antes do Deployment.
4. Verificar 11º login = 429 e `/health` sem 429.
5. Se o Redis falhar, confirmar que a API segue respondendo e que o log de
   falha aberta aparece.

## Fora de escopo

- Redis autenticado, TLS ou persistente.
- Limitação por e-mail/tenant e proteção distribuída.
- Rate limit no gRPC/MQTT/WebSocket.
- Mudanças na borda TLS ou no frontend.
