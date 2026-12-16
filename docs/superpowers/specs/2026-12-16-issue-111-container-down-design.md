# Design — #111 publicar `container_down` após 60s sem `/health`

Data: 2026-12-16
Status: aguardando aprovação
Issue: `feat(backend): publish container_down if tenant unresponsive 60s` (#111)

## 1. Intenção e porquê

Se o container de um tenant não responder ao health check por 60 segundos,
publicar o evento `container_down` no tópico MQTT
`linx/events/container_down` para que o linx core detecte tenants
indisponíveis proativamente (RNF-006, observabilidade).

Hoje o `control_api` concentra o plano de controle, tem acesso ao Postgres,
a um worker assíncrono no lifespan e já possui credenciais TLS do Mosquitto
(`MOSQUITTO_ADMIN_*`). O `ApplicationInstance` registra `app_id`, `host`,
`port` e `status` de cada aplicação. O container mínimo do tenant
(`client/tenant_app`) expõe `GET /health` público na porta 8000, publicada no
host pelo `docker_provisioner`. Não existe monitor de saúde nem evento
`container_down` no código atual.

## 2. Objetivos

- Descobrir tenants monitoráveis pela tabela `application_instances`.
- Consultar `GET /health` de cada tenant em intervalos regulares.
- Manter estado por `app_id` para detectar 60s contínuos de indisponibilidade.
- Publicar `container_down` em `linx/events/container_down` uma vez por queda.
- Tratar o evento no SaaS com log estruturado.
- Cobrir a lógica com testes determinísticos sem esperar 60s reais.

## 3. Não-objetivos / anti-objetivos

- Criar novo serviço ou nova imagem Docker.
- Alterar `ApplicationInstance.status` para um valor `down`. O enum atual
  (`pending`, `provisioning`, `running`, `error`) representa o ciclo de
  provisionamento; criar um novo status exigiria migration, schema e
  frontend, fora do escopo.
- Enviar notificações por Telegram/e-mail ou abrir alertas.
- Criar um consumidor MQTT separado para `linx/events/#`.
- Publicar evento repetido a cada ciclo enquanto o tenant continuar fora.
- Tratar acesso de rede do `control_api` a tenants em Kubernetes/DinD; esta
  issue considera a topologia Docker/Compose/host atual.

## 4. Restrições descobertas

- `ApplicationInstance.host` existe, mas o fluxo atual de provisionamento
  preenche apenas `container_id` e `port`; `host` normalmente fica nulo.
  O monitor precisa de um host configurável como fallback.
- `control_api` já depende de `paho-mqtt` e `httpx2`; não é necessária nova
  dependência.
- O Mosquitto exige autenticação e TLS (`allow_anonymous false`, listener
  8883). O admin do Dynamic Security (`linx-admin`) tem permissão de
  superuser e já está configurado no `control_api` para o provisionamento
  MQTT por tenant.
- O `control_api` no Compose roda em rede bridge e não acessa diretamente
  `localhost:<porta>` do host; para alcançar as portas publicadas dos tenants
  é necessário `host.docker.internal` com `extra_hosts: host-gateway` ou host
  explícito na configuração.
- O `/health` do `client/tenant_app` é público e responde
  `{"status":"ok","app_id":"..."}` com HTTP 200.
- O `lifespan` do `control_api` já cria uma task async (`rule_sync`) e a
  encerra no shutdown; o monitor deve seguir o mesmo padrão.

## 5. Abordagens consideradas

- **A. Monitor no `control_api` com descoberta no Postgres + HTTP `/health` +
  paho (escolhida):** segue o pseudo-código da issue, reutiliza worker async
  e configuração MQTT existente, tem menor superfície e mantém o evento no
  mesmo plano de controle.
- **B. Monitor no `docker_provisioner` via Docker inspect:** detecta container
  parado sem depender de rede, mas exige novo publisher/consumidor de evento
  e outro caminho de status; diverge da issue, que pede consulta ao `/health`.
- **C. Serviço standalone:** adiciona mais infraestrutura e deploy sem ganho
  para o escopo atual.

## 6. Design escolhido

### 6.1 Fluxo

```text
control_api lifespan
  └─ ContainerDownMonitor.run_forever(stop_event)
       ├─ a cada intervalo: consulta application_instances
       │    status == "running" AND port IS NOT NULL
       ├─ resolve endpoint: instance.host ou TENANT_HEALTH_MONITOR_HOST
       ├─ GET http://{host}:{port}/health (timeout configurável)
       ├─ saudável? limpa estado da app
       └─ falhou?
            ├─ grava down_since na primeira falha
            ├─ se now - down_since >= 60s e ainda não publicou:
            │    publica {"app_id": "<uuid>"} em linx/events/container_down
            │    loga container_down app_id=... down_since=...
            └─ se já publicou nesta queda: não republica
```

O monitor mantém estado em memória por `app_id`:

- `down_since`: instante da primeira falha da queda atual;
- `published`: indica se `container_down` já foi publicado nesta queda.

Um probe saudável remove o estado, permitindo que uma nova queda dispare um
novo evento após outros 60s. Entradas de aplicações removidas do banco são
podadas do estado.

### 6.2 Descoberta dos tenants

- Fonte: tabela `application_instances`.
- Elegíveis: `status == "running"` e `port` preenchido.
- Endpoint: `http://{host}:{port}/health`.
- Host: `instance.host` quando preenchido; senão
  `TENANT_HEALTH_MONITOR_HOST`.
- Default de `TENANT_HEALTH_MONITOR_HOST` no código: `127.0.0.1` (modo host).
- No `linx_core/docker-compose.yml`, o `control_api` recebe
  `TENANT_HEALTH_MONITOR_HOST=host.docker.internal` e
  `extra_hosts: ["host.docker.internal:host-gateway"]` para alcançar as portas
  publicadas no host.
- Instâncias `pending`, `provisioning`, `error`, sem porta ou sem host
  resolvível são ignoradas.

### 6.3 Contrato do evento MQTT

- Tópico: `linx/events/container_down`
- Payload JSON: `{"app_id": "<uuid>"}` — somente `app_id`, sem campos extras
  nesta versão.
- QoS: `1` (at-least-once).
- Retain: `false` (evita replay de evento antigo para novos assinantes).
- Conexão: TLS e credenciais reutilizando `MOSQUITTO_ADMIN_HOST`,
  `MOSQUITTO_ADMIN_PORT`, `MOSQUITTO_ADMIN_USERNAME`,
  `MOSQUITTO_ADMIN_PASSWORD`, `MOSQUITTO_ADMIN_USE_TLS`,
  `MOSQUITTO_ADMIN_CA_CERT` e `MOSQUITTO_ADMIN_TIMEOUT_SECONDS`.
- Se o admin MQTT não estiver configurado, o monitor não inicia e registra
  aviso; não publicado evento por um broker ausente.
- Falha de publicação (erro de conexão/retorno paho/timeout de confirmação):
  loga erro, **não** marca `published=True` e tenta novamente no próximo ciclo.

### 6.4 Tratamento no SaaS

- Ao publicar, registrar log estruturado em nível `warning`:
  `container_down app_id=<uuid> down_since=<iso>`.
- Ao voltar a ficar saudável após uma queda registrada, registrar log `info`
  de recuperação: `tenant_healthy app_id=<uuid>`.
- O estado em memória do monitor é a fonte de deduplicação.
- `ApplicationInstance.status` permanece inalterado nesta issue; o monitor
  apenas registra e publica o evento. Atualização persistida de status/alerta
  fica como follow-up caso o produto exija.

### 6.5 Tratamento de falhas / edge cases

- Resposta saudável: somente HTTP `200`; qualquer outro status é falha.
- Timeout, `ConnectionError`, HTTP `4xx/5xx` e resposta malformada são
  tratados como não saudável.
- Queda curta (`< 60s`) seguida de recuperação: não publica; o estado é
  limpo.
- Queda contínua: publica uma única vez por incidente.
- Nova queda após recuperação: publica novamente após novo período de 60s.
- Múltiplos tenants: estado independente por `app_id`.
- Ciclos não se sobrepõem; o loop usa `asyncio.to_thread` para o ciclo
  síncrono e aguarda `stop_event` entre ciclos.
- Shutdown do `control_api`: task do monitor é encerrada/cancelada no lifespan
  sem deixar publisher aberto.

## 7. Configuração

Novas variáveis em `control_api`:

| Variável | Default | Descrição |
| --- | --- | --- |
| `TENANT_HEALTH_MONITOR_ENABLED` | `false` | Opt-in; liga o monitor no lifespan (também exige `MOSQUITTO_ADMIN_HOST`). |
| `TENANT_HEALTH_MONITOR_INTERVAL_SECONDS` | `10.0` | Intervalo entre ciclos de checagem. |
| `TENANT_HEALTH_MONITOR_TIMEOUT_SECONDS` | `5.0` | Timeout HTTP do `GET /health`. |
| `TENANT_HEALTH_MONITOR_DOWN_THRESHOLD_SECONDS` | `60.0` | Tempo contínuo de falha para publicar `container_down`. |
| `TENANT_HEALTH_MONITOR_HOST` | `127.0.0.1` | Host fallback quando `application_instances.host` está vazio (Compose sobrescreve para `host.docker.internal`). |

Reutilizadas: `MOSQUITTO_ADMIN_*` conforme §6.3.

## 8. Critérios de aceite

- Evento `linx/events/container_down` publicado após `>= 60s` sem resposta
  saudável em `/health`.
- Payload contém `app_id` no formato `{"app_id": "<uuid>"}`.
- Evento não é repetido enquanto o tenant continuar fora; é reemitido em nova
  queda após recuperação.
- SaaS registra o evento em log estruturado (`container_down app_id=...`).
- Testes automatizados cobrem timeout de 60s, reset de `down_since`,
  deduplicação e publicação MQTT sem espera real.
- Verificação manual possível derrubando um tenant, aguardando 60s e vendo
  `container_down` no MQTT.

## 9. O que fica para o builder decidir/ajustar

- Nomes finais de classes/módulo dentro de `control_api` e formato exato dos
  logs estruturados.
- Detalhes de implementação do publisher paho (conexão por evento ou cliente
  persistente), mantendo TLS, QoS 1, retain `false` e confirmação de publish.
- Estratégia de injeção de dependências nos testes (relógio, probe HTTP,
  publisher e sessão do banco) para manter a suíte rápida e determinística.
- Ajuste do host no Compose e documentação das variáveis em
  `control_api.env.example`/README do serviço.
