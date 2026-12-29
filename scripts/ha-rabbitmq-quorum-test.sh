#!/usr/bin/env bash
# Evidência/teste de RabbitMQ quorum 3 AZs (ADR 0007, #454).
# Alvo HA: RTO <= 15 min com quórum 2/3, publisher confirms e reconnect.
# Por omissão só recolhe evidência. Destrutivo com CONFIRM_RABBITMQ_FAILOVER=yes.
set -euo pipefail

NAMESPACE="${NAMESPACE:-linx}"
STATEFULSET="${STATEFULSET:-rabbitmq}"
MAX_RTO_SECONDS="${MAX_RTO_SECONDS:-900}"
MAX_WAIT_SECONDS="${MAX_WAIT_SECONDS:-900}"
TEST_QUEUE="${RABBITMQ_TEST_QUEUE:-linx.telemetry.audit}"
PROBE_QUEUE="${RABBITMQ_PROBE_QUEUE:-linx.ha.probe}"

die() { echo "ERROR: $*" >&2; exit 1; }
command -v kubectl >/dev/null 2>&1 || die "kubectl não encontrado"

echo "== pods RabbitMQ (3 réplicas / 3 AZs) =="
kubectl -n "$NAMESPACE" get statefulset "$STATEFULSET"
kubectl -n "$NAMESPACE" get pods -l app=rabbitmq -o wide
ready="$(kubectl -n "$NAMESPACE" get pods -l app=rabbitmq --field-selector=status.phase=Running \
  -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | wc -l | tr -d ' ')"
echo "running=$ready"
[ "$ready" -eq 3 ] || die "esperadas 3 réplicas rabbitmq running (got $ready)"

pod0="$(kubectl -n "$NAMESPACE" get pods -l app=rabbitmq -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | awk 'NR==1{print; exit}')"
echo "== filas (type/replica_count) em $pod0 =="
queues_out="$(kubectl -n "$NAMESPACE" exec "$pod0" -- \
  rabbitmqctl -q list_queues name type replica_count members consumers messages)"
echo "$queues_out"

line="$(printf '%s\n' "$queues_out" | awk -v q="$TEST_QUEUE" '$1==q {print $0; exit}')"
[ -n "$line" ] || die "fila $TEST_QUEUE não encontrada"
qtype="$(printf '%s\n' "$line" | awk '{print $2}')"
qreplicas="$(printf '%s\n' "$line" | awk '{print $3}')"
[ "$qtype" = "quorum" ] || die "fila $TEST_QUEUE não é quorum: $line"
[ "$qreplicas" = "3" ] || die "fila $TEST_QUEUE não tem replica_count=3: $line"

echo "== quorum status ($TEST_QUEUE) =="
if ! quorum_out="$(kubectl -n "$NAMESPACE" exec "$pod0" -- \
  rabbitmq-queues quorum_status "$TEST_QUEUE")"; then
  die "rabbitmq-queues quorum_status falhou para $TEST_QUEUE"
fi
echo "$quorum_out"

probe_pod="${RABBITMQ_PROBE_POD:-$(kubectl -n "$NAMESPACE" get pods -l app=jobs-worker \
  --field-selector=status.phase=Running \
  -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | awk 'NR==1{print; exit}')}"
[ -n "$probe_pod" ] || die "nenhum pod jobs-worker running para probe AMQP (defina RABBITMQ_PROBE_POD)"
echo "probe pod AMQP=$probe_pod queue=$PROBE_QUEUE"

declare_quorum_queue() {
  kubectl -n "$NAMESPACE" exec -i "$probe_pod" -- python - "$PROBE_QUEUE" <<'PY'
import os
import sys
import pika

queue = sys.argv[1]
conn = pika.BlockingConnection(pika.URLParameters(os.environ["RABBITMQ_AMQP_URL"]))
ch = conn.channel()
ch.queue_declare(queue=queue, durable=True, arguments={"x-queue-type": "quorum"})
conn.close()
PY
}

publish_confirm() {
  local body="$1"
  kubectl -n "$NAMESPACE" exec -i "$probe_pod" -- python - "$PROBE_QUEUE" "$body" <<'PY'
import os
import sys
import pika

queue, body = sys.argv[1], sys.argv[2]
conn = pika.BlockingConnection(pika.URLParameters(os.environ["RABBITMQ_AMQP_URL"]))
ch = conn.channel()
ch.confirm_delivery()
ch.queue_declare(queue=queue, durable=True, arguments={"x-queue-type": "quorum"})
ch.basic_publish(
    exchange="",
    routing_key=queue,
    body=body.encode(),
    properties=pika.BasicProperties(delivery_mode=2, content_type="text/plain"),
    mandatory=True,
)
conn.close()
PY
}

consume_marker() {
  local marker="$1"
  kubectl -n "$NAMESPACE" exec -i "$probe_pod" -- python - "$PROBE_QUEUE" "$marker" <<'PY'
import os
import sys
import time
import pika

queue, marker = sys.argv[1], sys.argv[2]
conn = pika.BlockingConnection(pika.URLParameters(os.environ["RABBITMQ_AMQP_URL"]))
ch = conn.channel()
deadline = time.time() + 60
while time.time() < deadline:
    method, _props, body = ch.basic_get(queue=queue, auto_ack=False)
    if method is None:
        time.sleep(2)
        continue
    if body.decode() == marker:
        ch.basic_ack(delivery_tag=method.delivery_tag)
        conn.close()
        sys.exit(0)
    ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
    time.sleep(2)
conn.close()
sys.exit(1)
PY
}

if [ "${CONFIRM_RABBITMQ_FAILOVER:-}" != "yes" ]; then
  echo "DRY-RUN: para derrubar um pod/AZ e medir reconexão use CONFIRM_RABBITMQ_FAILOVER=yes $0"
  exit 0
fi

declare_quorum_queue
marker="ha-quorum-$(date -u +%Y%m%dT%H%M%SZ)-$$"
echo "[quorum] publicar $marker com publisher confirm em $PROBE_QUEUE"
publish_confirm "$marker"

victim="${RABBITMQ_VICTIM_POD:-$pod0}"
echo "[quorum] a eliminar pod $victim em $(date -u +%FT%TZ)"
start=$(date +%s)
kubectl -n "$NAMESPACE" delete pod "$victim" --wait=false

ok=0
while [ $(( $(date +%s) - start )) -le "$MAX_WAIT_SECONDS" ]; do
  running="$(kubectl -n "$NAMESPACE" get pods -l app=rabbitmq --field-selector=status.phase=Running \
    -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | wc -l | tr -d ' ')"
  if [ "$running" -ge 2 ]; then
    probe="$(kubectl -n "$NAMESPACE" get pods -l app=rabbitmq --field-selector=status.phase=Running \
      -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | awk 'NR==1{print; exit}')"
    if kubectl -n "$NAMESPACE" exec "$probe" -- rabbitmq-diagnostics -q check_running >/dev/null 2>&1 \
      && kubectl -n "$NAMESPACE" exec "$probe" -- rabbitmq-queues quorum_status "$PROBE_QUEUE" >/dev/null 2>&1 \
      && consume_marker "$marker" >/dev/null 2>&1; then
      post_marker="${marker}-post"
      if publish_confirm "$post_marker" >/dev/null 2>&1 && consume_marker "$post_marker" >/dev/null 2>&1; then
        ok=1
        break
      fi
    fi
  fi
  sleep 5
done
elapsed=$(( $(date +%s) - start ))
echo "[quorum] tempo=${elapsed}s (alvo <= ${MAX_RTO_SECONDS}s)"
[ "$ok" = "1" ] || die "RabbitMQ não ficou saudável/com quórum e publish+consume confirmados em ${MAX_WAIT_SECONDS}s"
[ "$elapsed" -le "$MAX_RTO_SECONDS" ] || die "RTO ${elapsed}s excedeu ${MAX_RTO_SECONDS}s"
echo "[quorum] OK: $TEST_QUEUE type=quorum replica_count=3; mensagem pré-failover consumida e publish+consume pós-failover confirmados ($post_marker)"
