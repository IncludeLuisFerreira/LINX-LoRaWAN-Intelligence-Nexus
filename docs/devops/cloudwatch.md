# CloudWatch: logs e alarmes do cluster K3s

Este documento cobre a coleta de logs dos containers do k3s na AWS, a consulta
no CloudWatch Logs e os alarmes provisionados pelo Terraform. Os manifestos do
cluster ficam em `infra/kubernetes/README.md` e a infraestrutura em
`infra/terraform/README.md`.

## O que é coletado

O DaemonSet `fluent-bit` (namespace `linx`, arquivo
`infra/kubernetes/base/fluent-bit.yaml`) roda em todos os nós — inclusive no
master, por causa do toleration `operator: Exists` — e lê:

- `/var/log/containers/*.log` no host, que no k3s aponta para os logs dos pods
  em `/var/log/pods`;
- o parser CRI separa `time`, `stream` e `log`;
- um filtro `parser` com `Key_Name log` e `Parser json` promove o JSON dos
  serviços ao topo do evento. É isso que faz o campo `level` existir em
  `$.level` e alimentar o filtro de métrica do Terraform;
- linhas que não são JSON continuam sendo enviadas como texto (o parser falha,
  mas o evento não é descartado).

Os serviços Python usam `linx_shared.logging` com `LOG_FORMAT=json` e
`LOG_LEVEL=INFO` definidos no ConfigMap `linx-config`. O JSON contém
`timestamp`, `level`, `service`, `environment`, `logger`, `message`,
`request_id` e, quando aplicável, `exception`, `trace_id`, `event` e
`duration_ms`. O `RedactionFilter` mascara tokens, senhas, `api_key` e tickets
antes de enviar a linha.

| Item | Valor |
| --- | --- |
| Log Group | `/linx/k3s/containers` |
| Retenção | `log_retention_days` (default **7 dias**) |
| Streams | prefixo `<nome-do-nó>-` |
| Métrica de erro | `LINX/Logs/ErrorCount` |
| Filtro de métrica | `{ $.level = "ERROR" || $.level = "CRITICAL" }` |
| Tópico de alarmes | `linx-<environment>-alerts` (SNS) |

O Terraform **cria** o Log Group, o filtro, a métrica, o tópico SNS e os
alarmes. Ele **não** instala o Fluent Bit: o agente é um DaemonSet aplicado com
os demais manifestos. O agente autentica com o instance profile
`linx-k3s-node`, que já tem `logs:CreateLogStream`, `logs:PutLogEvents`,
`logs:DescribeLogStreams`, `logs:DescribeLogGroups` e
`cloudwatch:PutMetricData`. Não há access key estática no pod; o SDK usa as
credenciais do IMDSv2 do nó (`automountServiceAccountToken: false`).

## Ordem de aplicação

1. `terraform apply` cria o Log Group, o instance profile e os alarmes.
2. Aplique os manifestos (o Fluent Bit entra junto):

   ```bash
   kubectl apply -k infra/kubernetes
   kubectl -n linx rollout status ds/fluent-bit
   ```

3. Confirme que os pods estão `Running` em cada nó:

   ```bash
   kubectl -n linx get ds fluent-bit
   kubectl -n linx get pods -l app.kubernetes.io/name=fluent-bit -o wide
   ```

Se o cluster tiver sido criado antes do instance profile, um `terraform apply`
recente já anexa a role. Nós antigos podem precisar de reboot/recriação para
receber o profile atualizado; confira com o comando do IMDS abaixo.

## Como consultar os logs

Acompanhar em tempo real:

```bash
aws logs tail /linx/k3s/containers --follow --region us-east-2
```

Filtrar erros das últimas horas (o CloudWatch avalia JSON no filter pattern):

```bash
START_TIME=$(( $(date +%s) * 1000 - 3600000 ))
aws logs filter-log-events \
  --region us-east-2 \
  --log-group-name /linx/k3s/containers \
  --start-time "$START_TIME" \
  --filter-pattern '{ $.level = "ERROR" || $.level = "CRITICAL" }' \
  --query 'events[].message' \
  --output text
```

Filtrar por serviço e request id:

```bash
aws logs filter-log-events \
  --region us-east-2 \
  --log-group-name /linx/k3s/containers \
  --filter-pattern '{ $.service = "identity-api" }' \
  --query 'events[].message' \
  --output text | tail -20
```

No console: **CloudWatch → Logs → Log groups → `/linx/k3s/containers` →
Logs Insights**. Consulta útil:

```sql
fields @timestamp, level, service, request_id, message
| filter level = "ERROR" or level = "CRITICAL"
| sort @timestamp desc
| limit 50
```

Para correlação ponta a ponta, filtre por um `request_id` específico:

```sql
fields @timestamp, level, service, logger, request_id, message, exception
| filter request_id = "SEU_REQUEST_ID"
| sort @timestamp asc
```

Linhas sem JSON (por exemplo, um container que ainda não usa
`LOG_FORMAT=json`) aparecem em `@message` e não têm os campos `level`/`service`;
use `parse @message` ou o filtro antigo nesses casos.

## Alarmes e SNS

O Terraform cria os alarmes com o prefixo `linx-<environment>-` (default
`linx-dev-`). Liste-os:

```bash
aws cloudwatch describe-alarms --region us-east-2 \
  --alarm-name-prefix "linx-dev-" \
  --query 'MetricAlarms[].{Name:AlarmName,State:StateValue,Metric:MetricName,Threshold:Threshold}' \
  --output table
```

Alarmes existentes:

| Alarme | Métrica / condição |
| --- | --- |
| `linx-dev-master-cpu-high` | `CPUUtilization > cpu_alarm_threshold` (2 avaliações de 300s) |
| `linx-dev-worker-N-cpu-high` | idem, por worker |
| `linx-dev-master-status-check-failed` | `StatusCheckFailed >= 1` em 60s |
| `linx-dev-worker-N-status-check-failed` | idem, por worker |
| `linx-dev-log-errors` | `LINX/Logs/ErrorCount >= 5` em 5 minutos (`notBreaching` sem dados) |
| `linx-dev-alb-target-5xx` | `HTTPCode_Target_5XX_Count >= 5` (só com `enable_alb`) |
| `linx-dev-alb-unhealthy-hosts` | `UnHealthyHostCount >= 1` (só com `enable_alb`) |

Todos publicam no tópico SNS `linx-<environment>-alerts`. A subscription de
e-mail é opcional (`alert_email`) e **só entrega depois da confirmação** no
e-mail enviado pela AWS. Confirme o estado:

```bash
TOPIC_ARN=$(terraform -chdir=infra/terraform output -raw sns_alerts_topic_arn)
aws sns list-subscriptions-by-topic \
  --topic-arn "$TOPIC_ARN" --region us-east-2 \
  --query 'Subscriptions[].{Protocol:Protocol,Endpoint:Endpoint,Arn:SubscriptionArn}' \
  --output table
```

Uma subscription pendente aparece como `PendingConfirmation`. Se o e-mail não
chegou, verifique spam ou recrie a subscription no console.

## Teste rápido de ponta a ponta

Gere um log `ERROR` em JSON a partir de um pod temporário:

```bash
kubectl -n linx run cloudwatch-log-test \
  --rm -it --restart=Never --image=busybox:1.36 -- \
  sh -c 'echo "{\"level\":\"ERROR\",\"service\":\"log-test\",\"message\":\"teste cloudwatch\"}"'
```

O Fluent Bit faz flush a cada 5 segundos. Confira:

```bash
# 1. o agente está lendo/enviando?
kubectl -n linx logs ds/fluent-bit --tail=50

# 2. o stream do nó apareceu?
aws logs describe-log-streams \
  --region us-east-2 \
  --log-group-name /linx/k3s/containers \
  --order-by LastEventTime --descending --max-items 5

# 3. o evento chegou?
aws logs filter-log-events \
  --region us-east-2 \
  --log-group-name /linx/k3s/containers \
  --filter-pattern '{ $.service = "log-test" }' \
  --query 'events[].message' --output text
```

A métrica `ErrorCount` leva até um período de 5 minutos para aparecer no
alarme; para conferir antes:

```bash
aws cloudwatch get-metric-statistics \
  --region us-east-2 --namespace LINX/Logs --metric-name ErrorCount \
  --start-time "$(date -u -d '15 minutes ago' +%Y-%m-%dT%H:%M:%SZ)" \
  --end-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --period 300 --statistics Sum
```

> O limiar do alarme é **5 logs** de erro em 5 minutos. Um único evento de
> teste não dispara o alarme; ele apenas prova a coleta e o filtro.

## Troubleshooting

| Sintoma | Verificação / causa provável |
| --- | --- |
| `ResourceNotFoundException` no `aws logs tail` | Log Group não existe: rode `terraform apply` antes de aplicar o DaemonSet. O output `cloudwatch_log_group_name` deve ser `/linx/k3s/containers`. |
| Log Group existe, mas sem streams | Fluent Bit não está rodando em nenhum nó (`kubectl -n linx get ds fluent-bit`), imagem não puxou ou o ConfigMap não montou. Veja `kubectl -n linx describe ds fluent-bit` e os eventos do pod. |
| `AccessDenied`/`InvalidClientTokenId` nos logs do Fluent Bit | Instance profile ausente no nó ou IMDS bloqueado. Confirme a role e o IMDSv2 no master (veja o README do Terraform) e reinicie o DaemonSet: `kubectl -n linx rollout restart ds/fluent-bit`. |
| `level` não aparece no topo do JSON | O container não está emitindo JSON (`LOG_FORMAT=json` no `linx-config`) ou o filtro `parser` não está parseando. Teste localmente com `kubectl -n linx exec ds/fluent-bit -- cat /fluent-bit/etc/fluent-bit.conf` e verifique o parser `json` em `parsers.conf`. |
| Linhas de stack trace quebradas em vários eventos | O Fluent Bit não junta multiline. Os logs JSON já trazem o traceback no campo `exception`; para logs texto, cada linha vira um evento. |
| Pod do Fluent Bit em `CrashLoopBackOff` | Erro de sintaxe no `fluent-bit.conf`/`parsers.conf`, falta do hostPath `/var/log` ou `/var/lib/fluent-bit` sem permissão. `kubectl -n linx logs ds/fluent-bit` mostra a linha exata. |
| Streams de um nó somem | O nó foi recriado e o prefixo do stream mudou (`<node>-`). O DB em `/var/lib/fluent-bit` é local ao nó; em recriação o backlog local não é preservado. |

## Segurança e custos

- O pod do Fluent Bit não fala com a API do Kubernetes e não monta token de
  ServiceAccount.
- O bucket/state do Terraform contém segredos, mas o Log Group não: ainda
  assim, evite logar payloads de dispositivos, tickets ou tokens. O
  `RedactionFilter` cobre os padrões conhecidos, não dados arbitrários.
- A retenção default é de 7 dias. Aumente `log_retention_days` se a operação
  precisar de histórico maior; isso aumenta o custo de armazenamento.
- O tráfego do Fluent Bit para o CloudWatch sai pelo IGW (não há NAT/VPC
  endpoint) e é cobrado como transferência de dados de saída.
