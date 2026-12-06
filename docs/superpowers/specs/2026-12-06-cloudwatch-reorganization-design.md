# Design — Reorganização do CloudWatch (dashboards por domínio)

**Data:** 2026-12-06
**Issue:** a definir (branch `feat/melhorias-no-cloudwatch`)
**Status:** aguardando aprovação

## 1. Intenção

O CloudWatch do projeto hoje é um conjunto de recursos soltos: um Log Group, um
filtro de erro global e sete alarmes. Não existe dashboard, as consultas úteis
só vivem na documentação e os nomes misturam `master`, `worker-N`, `alb-target`
e uma métrica chamada `ErrorCount`. Para quem está começando a operar o sistema
— e para uma apresentação ao orientador — isso não conta a história do que está
acontecendo.

O objetivo é transformar o CloudWatch em uma ferramenta de leitura rápida:
**três dashboards por domínio**, nomes previsíveis, consultas prontas e um
roteiro de demonstração. O público principal é o autor do projeto, iniciante em
logs, apresentando para o orientador.

## 2. Objetivos

1. Criar três dashboards no CloudWatch, versionados no Terraform:
   - **Visão Geral** — “o sistema está bem?” em uma tela.
   - **Aplicação e Logs** — “o que os serviços estão registrando?”.
   - **Infraestrutura** — “as máquinas e o ALB estão saudáveis?”.
2. Padronizar nomes de dashboards, alarmes, filtros, métricas e Log Group.
3. Salvar consultas Logs Insights para erros, erros por serviço, mensagens mais
   frequentes e rastreio por `request_id`.
4. Reduzir a documentação duplicada: `docs/devops/cloudwatch.md` passa a ser a
   fonte única.
5. Deixar um roteiro de demonstração reproduzível, com comandos que geram logs
   de erro e mostram o painel reagindo.

## 3. Não-objetivos

- Não vamos instalar Prometheus, Grafana, Loki ou agente de métricas no cluster.
- Não vamos coletar memória, disco ou métricas internas do K3s nesta etapa; o
  CloudWatch hoje só tem métricas de EC2, ALB e as derivadas de log.
- Não vamos criar alarmes novos de negócio (latência, fila, taxa de sucesso por
  endpoint). O foco é organizar o que existe e dar visibilidade.
- Não vamos mover logs para outro backend nem mudar a retenção padrão.
- Não vamos renomear recursos internos do Terraform (`aws_instance.master`
  continua como está); “control plane” será apenas o nome visível em alarmes e
  dashboards.

## 4. Anti-objetivos

O trabalho falha se:

- o dashboard abrir com “No data” em widgets que deveriam funcionar;
- for necessário decorar nomes ou consultas para usar o painel;
- a apresentação depender de clicar em cinco telas diferentes;
- os nomes antigos continuarem aparecendo na documentação e confundirem a
  leitura;
- a mudança exigir intervenção manual no console para ficar pronta.

## 5. Restrições

- Conta no novo AWS experience, região fixa `us-east-2`. Todos os recursos são
  regionais e ficam nessa região.
- Terraform AWS provider `~> 6.0`; recursos serão criados em
  `infra/terraform/observability.tf`.
- CloudWatch dashboards: limite gratuito de 3 dashboards por conta/região (até
  50 métricas cada). O desenho usa exatamente 3.
- Logs Insights é cobrado por volume consultado. O `DashboardBody` **não**
  define refresh nem janela de tempo: `start`/`end` são absolutos e o refresh é
  uma configuração do visualizador. A documentação recomenda janela de 1 h ou
  3 h e refresh manual; isso não é codificável no Terraform.
- O Log Group atual tem retenção de 7 dias (`log_retention_days`).
- `enable_alb` continua opt-in e default `false`; a demo padrão não depende de
  ALB. Os widgets condicionais de ALB são validados por código/plano quando
  desabilitado e, se o ambiente tiver ALB habilitado, por uma verificação
  separada.
- O Fluent Bit envia JSON com `level`, `service`, `request_id`, `message` e
  `exception`; o filtro de métrica depende de `level` no topo do evento.
- O `ENVIRONMENT` do ConfigMap é `production`, enquanto o Terraform usa
  `environment = "dev"`. Os dashboards vão rotular o ambiente de recurso como
  **dev** e não vão prometer que o campo `environment` do log é o mesmo. Essa
  divergência fica registrada como pendência separada.
- A PR #342 **não** é pré-requisito desta entrega. O rollout aplica apenas o
  manifesto do Fluent Bit para não arrastar `control_api`/`agent-bridge`; o
  dashboard descobre o campo `service` em tempo de execução.

## 6. Abordagens consideradas

### A. Dashboard único, didático, via Terraform

Uma tela com alarmes, erros, CPU e logs recentes. Simples de apresentar, mas
não separa investigação de aplicação de investigação de infraestrutura. Foi a
recomendação inicial, descartada porque o usuário prefere domínios organizados.

### B. Três dashboards por domínio (escolhida)

`Visão Geral`, `Aplicação e Logs`, `Infraestrutura`. Cada tela responde a uma
pergunta, todas são versionadas e o conjunto usa o limite gratuito. Custo: mais
JSON no Terraform e troca de aba na apresentação — mitigado pelo dashboard de
Visão Geral, que é a primeira tela.

### C. Só padronizar nomes e documentação; dashboard manual

Mais rápido, mas não é reproduzível: some se alguém apagar, não passa por
review e não é confiável em uma demo. Descartada.

**Decisão:** B, com a Visão Geral como porta de entrada e as outras duas como
aprofundamento.

## 7. Convenção de nomes

Prefixo comum: `linx-dev-` (derivado de `local.name_prefix`). Nomes de recursos
em inglês, títulos visíveis em português. O domínio vem antes do objeto.

| Tipo | Padrão | Exemplos |
| --- | --- | --- |
| Dashboard | `linx-dev-dashboard-<domínio>` | `linx-dev-dashboard-overview`, `-application`, `-infrastructure` |
| Alarme | `linx-dev-<domínio>-<condição>` | `linx-dev-cpu-control-plane-high`, `linx-dev-cpu-worker-0-high`, `linx-dev-status-control-plane-failed`, `linx-dev-logs-errors-total`, `linx-dev-alb-5xx-target`, `linx-dev-alb-identity-api-unhealthy` |
| Filtro de métrica | `linx-dev-logs-<recorte>` | `linx-dev-logs-errors-total`, `linx-dev-logs-errors-by-service` |
| Métrica | `LINX/Application` + nome claro | `LogErrors`, `LogErrorsByService` |
| Log Group | `/linx/<environment>/k3s/containers` | `/linx/dev/k3s/containers` |
| Consulta salva | `linx-dev-query-<intenção>` | `linx-dev-query-errors-last-hour`, `linx-dev-query-errors-by-service`, `linx-dev-query-top-error-messages`, `linx-dev-query-request-trace` |
| Tópico SNS | `linx-dev-alerts` (mantido) | — |

Regras:

- `master` some dos nomes visíveis; usamos `control-plane`. Na documentação,
  uma linha explica que o recurso Terraform ainda se chama `master`.
- `worker-N` continua indexado porque é assim que o Terraform cria as
  instâncias; o dashboard mostra “Worker 0”, “Worker 1”.
- A métrica `ErrorCount` e o namespace `LINX/Logs` são substituídos por
  `LogErrors` em `LINX/Application`. A mudança é intencional e quebra consultas
  antigas; a documentação será atualizada junto.
- O Log Group passa a incluir o ambiente no caminho. O nome antigo
  `/linx/k3s/containers` deixa de ser usado pelo Fluent Bit.
- O campo `service` do log acompanha o rename da PR #342: o valor emitido é
  `control-api` (diretório `control_api`, antes `controle_api`). `agent-bridge`
  está deprecado e não é um serviço ativo; logs antigos desse serviço podem
  aparecer no dashboard até expirarem da retenção de 7 dias.

## 8. Desenho dos dashboards

Todos os widgets usam a região `us-east-2`, período de métrica de 5 minutos e
títulos em português. O corpo é gerado com `jsonencode` no Terraform; widgets
de ALB entram com `concat` somente quando `enable_alb = true`.

O `DashboardBody` não tem propriedade de refresh nem de janela relativa. A
janela de tempo é escolhida no console (recomendação: 1 h para Visão Geral e
3 h para Aplicação/Infraestrutura) e o refresh é uma configuração do
visualizador. Os textos dos dashboards devem lembrar disso; o Terraform não
consegue impor esse controle.

### 8.1 Visão Geral — `linx-dev-dashboard-overview`

Pergunta: **“o sistema está saudável agora?”**

| Bloco | Widget | Conteúdo |
| --- | --- | --- |
| Topo | Texto | Nome do projeto, ambiente, região, retenção de logs e uma frase: “verde = OK; vermelho = alarme; cinza = sem dados”. |
| Linha 1 | Alarm status | Lista explícita de ARNs dos alarmes `linx-dev-*`, ordenados por estado. |
| Linha 1 | Single value | `LogErrors` (soma) na última 1 h, com sparkline. |
| Linha 2 | Time series | CPU média do control plane e de cada worker. |
| Linha 2 | Logs Insights | Últimos 20 erros (`level` ERROR/CRITICAL) com hora, serviço e mensagem. |
| Linha 3 (ALB) | Single value | `HTTPCode_Target_5XX_Count` na última 1 h. |
| Linha 3 (ALB) | Single value | `UnHealthyHostCount` atual. |

Essa é a tela da apresentação: alarmes, erros e CPU em uma única rolagem.

### 8.2 Aplicação e Logs — `linx-dev-dashboard-application`

Pergunta: **“qual serviço está com problema e o que ele registrou?”**

| Bloco | Widget | Conteúdo |
| --- | --- | --- |
| Topo | Texto | Como o log chega ao CloudWatch, campos disponíveis (`level`, `service`, `request_id`), retenção e dica de custo. |
| Linha 1 | Time series | `LogErrorsByService` por serviço (dimensão `Service`). |
| Linha 1 | Logs Insights | Top 10 mensagens de erro por ocorrências. |
| Linha 2 | Time series | `LogErrors` total, para ver tendência. |
| Linha 3 | Logs Insights | Tabela dos 50 erros mais recentes: hora, serviço, logger, `request_id`, mensagem. |

O widget por serviço depende de o log ter o campo `service`. Com o estado
pós-PR #342, os valores controlados são `identity-api`, `control-api` (diretório
`control_api`, antes `controle_api`), `jobs-worker`, `jobs-status-worker`,
`docker-provisioner` e `client-agent`. O `agent-bridge` foi deprecado e não é
mais um serviço ativo; logs antigos dele podem aparecer no gráfico até saírem da
retenção de 7 dias. Enquanto a PR #342 não estiver mergeada, o valor emitido
continua sendo `controle-api`; o dashboard é dinâmico e mostra o que existir,
sem exigir mudança no Terraform. O dashboard não depende de uma lista fixa e
passa a mostrar qualquer serviço novo automaticamente. Se o campo vier vazio, o
erro continua contando no total, mas não aparece no gráfico por serviço —
comportamento documentado.

### 8.3 Infraestrutura — `linx-dev-dashboard-infrastructure`

Pergunta: **“as máquinas e o caminho HTTP estão de pé?”**

| Bloco | Widget | Conteúdo |
| --- | --- | --- |
| Topo | Texto | Quantidade de nós, aviso de que memória/disco não são coletados e que CPU é métrica de EC2. |
| Linha 1 | Time series | `CPUUtilization` do control plane e de cada worker. |
| Linha 1 | Time series | `StatusCheckFailed` por instância. |
| Linha 2 | Alarm status | ARNs explícitos dos alarmes de CPU e status check. |
| Linha 3 (ALB) | Time series | `HTTPCode_Target_5XX_Count` e `UnHealthyHostCount`. |
| Linha 3 (ALB) | Single value | Requisições totais e latência média do target group. |

Memória, disco e saúde interna do K3s ficam fora: não há agente para isso. O
texto do dashboard diz isso explicitamente para não gerar expectativa errada.

**Cobertura do ALB:** o alarme de host não saudável continua focado no único
target group criado hoje, `aws_lb_target_group.identity_api`, e passa a se
chamar `linx-dev-alb-identity-api-unhealthy`. Ele **não** será parametrizado
para múltiplos target groups nesta entrega. O alarme de 5XX continua agregado
por LoadBalancer (`linx-dev-alb-5xx-target`), porque é assim que a métrica
`HTTPCode_Target_5XX_Count` está dimensionada hoje. Quando existir mais de um
target group ativo, o alarme de unhealthy deve migrar para um `for_each` por
target group; isso fica registrado como evolução, não como parte deste escopo.

Com `enable_alb = false` (default), os widgets e alarmes de ALB não entram no
body do dashboard nem no `locals`; a demo padrão não gera tráfego de ALB. Se o
ambiente estiver com ALB habilitado, a validação do caminho `true` é uma
verificação separada, com o overlay nodeport e tráfego real.

## 9. Consultas salvas

Recursos `aws_cloudwatch_query_definition`, todos apontando para o novo Log
Group:

1. `linx-dev-query-errors-last-hour`
   ```sql
   fields @timestamp, level, service, logger, request_id, message
   | filter level = "ERROR" or level = "CRITICAL"
   | sort @timestamp desc
   | limit 50
   ```
2. `linx-dev-query-errors-by-service`
   ```sql
   fields service
   | filter level = "ERROR" or level = "CRITICAL"
   | stats count(*) as erros by service
   | sort erros desc
   ```
3. `linx-dev-query-top-error-messages`
   ```sql
   fields message
   | filter level = "ERROR" or level = "CRITICAL"
   | stats count(*) as ocorrencias by message
   | sort ocorrencias desc
   | limit 10
   ```
4. `linx-dev-query-request-trace`
   ```sql
   fields @timestamp, level, service, logger, request_id, message, exception
   | filter request_id = "SUBSTITUA_PELO_ID"
   | sort @timestamp asc
   ```

As consultas também aparecem copiáveis em `docs/devops/cloudwatch.md`, para
quem não souber navegar até “Saved queries”.

## 10. Mudanças no Terraform

Arquivo principal: `infra/terraform/observability.tf`.

1. **Log Group**
   - `name = "/linx/${var.environment}/k3s/containers"`.
   - `lifecycle { create_before_destroy = true }`.
   - Comportamento exato: no mesmo `terraform apply`, o Terraform **cria o
     grupo novo primeiro e destrói o antigo em seguida**. Isso garante que o
     grupo novo exista antes do antigo sumir, mas **não** redireciona o Fluent
     Bit. O DaemonSet continua apontando para `/linx/k3s/containers` até o
     `kubectl apply`/rollout. Portanto, a janela sem coleta no grupo novo vai
     do fim do `terraform apply` até o rollout concluir; nesse intervalo o
     agente tenta escrever no grupo antigo já destruído e os eventos podem ser
     perdidos ou ficar no buffer local.
   - Para eliminar essa janela, a alternativa é uma migração em duas fases:
     manter o grupo antigo no Terraform, criar o novo, trocar o Fluent Bit,
     validar e só então remover o antigo. O padrão deste plano é a migração
     direta com rollout imediato; a duas fases fica documentada como opção para
     quando não puder haver perda de log.
   - Tag `Name = "${local.name_prefix}-k3s-containers"`.
2. **Filtros de métrica**
   - `linx-dev-logs-errors-total`: mantém o padrão atual, publica
     `LINX/Application/LogErrors`.
   - `linx-dev-logs-errors-by-service`: mesmo padrão, com
     `dimensions = { Service = "$.service" }`, publica
     `LINX/Application/LogErrorsByService`.
3. **Alarmes**
   - Renomear para a convenção da seção 7.
   - `ok_actions` em todos os alarmes (inclusive logs e ALB).
   - `treat_missing_data`: `notBreaching` para logs e ALB; explícito como
     `missing` para CPU/status, para não esconder instância sem métrica.
   - `alarm_description` em português, citando o dashboard correspondente.
   - O alarme de log passa a olhar `LINX/Application/LogErrors`.
   - `alb_unhealthy_hosts` vira `linx-dev-alb-identity-api-unhealthy` e mantém
     as dimensões `LoadBalancer` + `TargetGroup` do target group
     `identity_api`. Não há `for_each` de target groups nesta entrega; o
     alarme de 5XX continua no nível do LoadBalancer.
4. **Dashboards**
   - Três recursos `aws_cloudwatch_dashboard`.
   - Um `locals` com os widgets comuns e `concat` para os widgets de ALB.
   - Títulos e textos em português.
5. **Consultas**
   - Quatro `aws_cloudwatch_query_definition` com `log_group_names =
     [aws_cloudwatch_log_group.k3s.name]`.
6. **Outputs**
   - `cloudwatch_dashboard_urls` (mapa nome → URL do console).
   - `cloudwatch_query_names` (lista das consultas salvas).
7. **Documentação**
   - `infra/terraform/README.md`: remover a lista duplicada de alarmes e apontar
     para `docs/devops/cloudwatch.md`.
   - `infra/kubernetes/README.md`: manter só a parte do DaemonSet e apontar
     para a mesma página.
   - `docs/devops/cloudwatch.md`: reescrever como fonte única, com catálogo de
     dashboards, nomes, consultas, alarmes, demo e troubleshooting.
   - `docs/entrega-4.md`: atualizar nomes antigos e citar os dashboards.
   - `PROGRESS.md`: atualizar a linha de CloudWatch.

## 11. Mudança no Fluent Bit

`infra/kubernetes/base/fluent-bit.yaml`:

```yaml
- name: LOG_GROUP_NAME
  value: /linx/dev/k3s/containers
```

O valor continua hardcoded (como hoje), porque o manifesto não recebe
variáveis do Terraform. A documentação registra que, ao trocar `environment`,
o caminho do manifesto precisa acompanhar. Uma evolução futura pode usar
Kustomize para gerar esse valor, mas fica fora deste escopo.

## 12. Ordem de aplicação e rollback

1. `terraform fmt -check`, `terraform validate`, `terraform plan`.
2. Confirmar no plano que o Log Group será **substituído** (create/destroy),
   não apenas atualizado.
3. `terraform apply`:
   - cria o Log Group novo `/linx/dev/k3s/containers`;
   - destrói o Log Group antigo no mesmo apply, por causa do
     `create_before_destroy`;
   - recria os alarmes com nomes novos;
   - cria dashboards e consultas.
4. **Imediatamente após o apply**, atualizar o manifesto do Fluent Bit e
   aplicar **somente ele**:
   ```bash
   kubectl apply -f infra/kubernetes/base/fluent-bit.yaml
   kubectl -n linx rollout status ds/fluent-bit
   ```
   Evitar `kubectl apply -k infra/kubernetes` nesta etapa: a PR #342 ainda
   aberta tem mudanças de `control_api`/remoção do `agent-bridge` que não
   pertencem a esta entrega.
5. Gerar logs de teste e confirmar que chegam ao grupo novo.
6. Atualizar documentação e outputs.
7. Rodar o roteiro de demo.

Linha do tempo da janela de coleta:

```text
t0  terraform apply começa
t1  grupo novo criado
t2  apply termina; grupo antigo destruído
    Fluent Bit ainda aponta para o grupo antigo -> escrita falha / buffer
    nenhum evento novo aparece em /linx/dev/k3s/containers
t3  kubectl apply + rollout concluem
t4  novos eventos começam a chegar no grupo novo
```

A janela é `t2 -> t3`. Ela não é eliminada pelo `create_before_destroy`; ele
apenas garante que o grupo novo exista antes de o antigo ser destruído. Para
minimizar: rodar os passos 3 e 4 na mesma janela de manutenção, com o manifesto
já alterado e o rollout monitorado. Para perda zero, usar a migração em duas
fases descrita na seção 10.

Rollback: o Terraform recria os nomes antigos se o commit for revertido. O Log
Group antigo é destruído no apply e os logs dele não migram para o novo. Como o
ambiente é de desenvolvimento, a perda de histórico de 7 dias é aceitável e
será avisada antes do apply; para a apresentação, fazer a migração antes de
gerar os logs de demonstração.

## 13. Validação

Comandos e critérios:

```bash
terraform -chdir=infra/terraform fmt -check
terraform -chdir=infra/terraform validate
terraform -chdir=infra/terraform plan

aws cloudwatch list-dashboards --region us-east-2 \
  --dashboard-name-prefix linx-dev-dashboard-

aws cloudwatch get-dashboard --region us-east-2 \
  --dashboard-name linx-dev-dashboard-overview

aws cloudwatch describe-alarms --region us-east-2 \
  --alarm-name-prefix linx-dev-

aws logs describe-log-groups --region us-east-2 \
  --log-group-name-prefix /linx/dev/k3s/containers

aws logs describe-query-definitions --region us-east-2 \
  --query-definition-name-prefix linx-dev-query-
```

Critérios de aceite:

- os três dashboards existem e abrem no console sem erro de JSON;
- todos os widgets de recursos habilitados mostram dados após 10 minutos de
  tráfego (ou “OK” no caso de alarmes);
- widgets de ALB não aparecem quando `enable_alb = false`; com `true`, a
  validação do caminho ALB é separada e exige overlay nodeport, ALB e tráfego;
- os textos dos dashboards deixam claro que a janela de tempo e o refresh são
  escolhidos no console, não pelo Terraform;
- o filtro por serviço mostra pelo menos os serviços que estiverem emitindo
  logs no momento;
- as quatro consultas salvas aparecem no Logs Insights;
- o alarme de erro continua disparando com 5 erros em 5 minutos;
- a documentação não cita mais `LINX/Logs`, `ErrorCount` nem
  `linx-dev-log-errors`.

## 14. Roteiro de demonstração para o orientador

**Passo 0 — pré-demo (se a notificação real por e-mail for parte da demo):**

```bash
TOPIC_ARN=$(terraform -chdir=infra/terraform output -raw sns_alerts_topic_arn)

aws sns list-subscriptions-by-topic \
  --topic-arn "$TOPIC_ARN" --region us-east-2 \
  --query 'Subscriptions[].{Protocol:Protocol,Endpoint:Endpoint,Status:SubscriptionArn}'

aws sns publish \
  --topic-arn "$TOPIC_ARN" --region us-east-2 \
  --message "Teste de notificação do LINX CloudWatch"
```

Se a subscription aparecer como `PendingConfirmation`, abrir o e-mail da AWS e
confirmar antes da apresentação. O `sns publish` de teste comprova a entrega.
Sem confirmação, o alarme muda de estado no console, mas **nenhum e-mail é
entregue**; a demo deve dizer isso explicitamente.

1. Abrir `linx-dev-dashboard-overview` e explicar os três estados: OK, ALARM,
   INSUFFICIENT_DATA.
2. Mostrar CPU e alarmes; destacar que o cluster está saudável.
3. Gerar 6 logs de erro em um pod temporário (o comando fica na documentação):
   ```bash
   kubectl -n linx run cloudwatch-demo \
     --rm -it --restart=Never --image=busybox:1.36 -- \
     sh -c 'for i in 1 2 3 4 5 6; do echo "{\"level\":\"ERROR\",\"service\":\"demo\",\"message\":\"erro de demonstração $i\"}"; done'
   ```
4. Voltar à Visão Geral: o widget de erros sobe e o alarme muda para ALARM
   após o período de avaliação (até 5 minutos).
5. Abrir `linx-dev-dashboard-application`: mostrar erros por serviço e a tabela
   dos erros; abrir uma consulta salva e filtrar por `service = "demo"`.
6. Abrir `linx-dev-dashboard-infrastructure`: mostrar CPU e status checks.
7. Fechar explicando retenção, custo e o que ainda não é coletado (memória,
   disco, métricas internas do K3s).

Observação: o alarme só dispara com 5 ou mais erros em 5 minutos. A demo gera
6 para garantir. Se o e-mail do SNS não estiver confirmado, o estado muda no
console mesmo sem entrega de e-mail.

A demo padrão roda com `enable_alb = false` e não valida widgets de ALB. Se o
ambiente estiver com ALB habilitado, mostrar a seção de ALB da Infraestrutura
como bônus, sem gerar tráfego específico para ela.

## 15. Riscos e mitigação

| Risco | Impacto | Mitigação |
| --- | --- | --- |
| Renomear o Log Group cria janela sem coleta | Logs entre o `terraform apply` e o rollout do Fluent Bit podem se perder | `create_before_destroy` só ordena create/destroy; não redireciona o agente. Fazer o rollout imediatamente, validar o stream novo e, se perda zero for requisito, usar a migração em duas fases da seção 10 |
| Alarme de ALB cobre só o target group `identity_api` | Um target group futuro fica sem alarme de unhealthy | Registrar a limitação na doc e migrar para `for_each` quando houver mais de um target group ativo |
| SNS sem confirmação de e-mail | Alarme muda no console, mas ninguém recebe e-mail | Passo 0 da demo: listar subscriptions, confirmar `PendingConfirmation` e publicar mensagem de teste |
| Widget de log não renderiza por erro de schema | Dashboard abre vazio | Validar o JSON no `terraform plan`, abrir cada dashboard no console e ajustar antes do merge |
| Custo de Logs Insights em dashboard aberto | Aumento inesperado | O `DashboardBody` não controla janela/refresh; documentar recomendação de 1 h/3 h e refresh manual, e não deixar o painel aberto sem necessidade |
| Cardinalidade de `service` | Métrica customizada explode | O campo é controlado pelos entrypoints; revisar antes do apply e não usar `request_id` como dimensão |
| PR #342 ainda aberta e `kubectl apply -k` puxar mudanças alheias | Deploy mistura `control_api`/`agent-bridge` com a observabilidade | Aplicar só `infra/kubernetes/base/fluent-bit.yaml` no rollout; não tornar #342 pré-requisito |
| Nomes antigos continuarem em docs/entregas | Confusão na apresentação | Checklist de busca por `LINX/Logs`, `ErrorCount`, `linx-dev-log-errors`, `/linx/k3s/containers` |
| Divergência `environment=dev` (Terraform) vs `ENVIRONMENT=production` (ConfigMap) | Dashboard pode confundir | Rotular como ambiente de recurso e registrar pendência separada; não usar o campo do log como ambiente |

## 16. Plano de implementação

O plano executável está em
`docs/superpowers/plans/2026-12-06-cloudwatch-reorganization.md`. Ele divide a
entrega em seis commits, seguidos de validação:

1. Design e plano.
2. Terraform: Log Group, filtros e alarmes.
3. Terraform: dashboards, consultas e outputs.
4. Fluent Bit: novo `LOG_GROUP_NAME`.
5. Documentação: fonte única.
6. Documentação: referências nos READMEs, entrega e PROGRESS.

A validação na AWS e o ensaio da demo não geram commit, salvo correções.

Decisões que o plano fecha:

- `locals` dos widgets ficam no próprio `observability.tf`, junto dos recursos
  de observabilidade, para não criar um arquivo que só existe para JSON.
- As coordenadas dos widgets são fixas no `locals`, seguindo a grade de 24
  colunas do CloudWatch.
- A validação usa `terraform fmt/validate/plan` mais comandos `aws` de leitura;
  não há teste unitário de dashboard.
- A issue será criada antes do PR e referenciada nos commits.
