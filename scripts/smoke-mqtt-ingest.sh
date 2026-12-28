#!/usr/bin/env bash
# Smoke test manual no cluster K3s do caminho de ingestão (#441):
# gateway/bridge -> Mosquitto TLS 8883 -> routing -> RabbitMQ.
# Requer kubectl apontando para o cluster com a issue aplicada.
set -euo pipefail

NS="${LINX_NAMESPACE:-linx}"
POD="smoke-mqtt-ingest"
DENY_POD="smoke-mqtt-deny"
cleanup() {
  kubectl -n "$NS" delete pod "$POD" "$DENY_POD" --ignore-not-found --wait=false >/dev/null 2>&1 || true
}
trap cleanup EXIT

# Todos os Deployments existentes precisam continuar Ready com as allowlists
# e o default-deny aplicados (valida probes do kubelet e tráfego permitido).
kubectl -n "$NS" get deploy mosquitto chirpstack chirpstack-gateway-bridge routing rabbitmq >/dev/null
for deploy in $(kubectl -n "$NS" get deploy -o jsonpath='{.items[*].metadata.name}'); do
  kubectl -n "$NS" rollout status "deployment/$deploy" --timeout=180s
done

# Pod temporário rotulado como chirpstack para passar nas allowlists de rede.
cat <<'YAML' | kubectl apply -f -
apiVersion: v1
kind: Pod
metadata:
  name: smoke-mqtt-ingest
  namespace: linx
  labels:
    app: chirpstack
spec:
  restartPolicy: Never
  containers:
    - name: client
      image: eclipse-mosquitto:2
      command: ["sh", "-c", "sleep 120"]
      env:
        - name: MQTT_CHIRPSTACK_USER
          valueFrom:
            secretKeyRef:
              name: chirpstack-mqtt-secrets
              key: MQTT_CHIRPSTACK_USER
        - name: MQTT_CHIRPSTACK_PASSWORD
          valueFrom:
            secretKeyRef:
              name: chirpstack-mqtt-secrets
              key: MQTT_CHIRPSTACK_PASSWORD
      volumeMounts:
        - name: mosquitto-ca
          mountPath: /mosquitto/certs
          readOnly: true
  volumes:
    - name: mosquitto-ca
      secret:
        secretName: mosquitto-tls
        items:
          - key: ca.crt
            path: ca.crt
YAML
kubectl -n "$NS" wait --for=condition=Ready pod/$POD --timeout=90s >/dev/null

APP="smoke"
DEV="0000000000000001"
TOPIC="application/${APP}/device/${DEV}/event/up"
PAYLOAD='{"deviceInfo":{"applicationId":"smoke","devEui":"0000000000000001"},"object":{"temperature":25.5},"time":"2026-12-27T00:00:00Z"}'

kubectl -n "$NS" exec "$POD" -- sh -eu -c '
  mosquitto_pub -h mosquitto.linx.svc.cluster.local -p 8883 \
    --cafile /mosquitto/certs/ca.crt \
    -u "$MQTT_CHIRPSTACK_USER" -P "$MQTT_CHIRPSTACK_PASSWORD" \
    -q 1 -t "$1" -m "$2"
' sh "$TOPIC" "$PAYLOAD"

echo "Aguardando routing publicar exchange linx.telemetry.${APP}..."
found=0
for _ in $(seq 1 15); do
  if kubectl -n "$NS" exec deploy/rabbitmq -- \
      rabbitmqctl -q list_exchanges name 2>/dev/null | grep -qx "linx.telemetry.${APP}"; then
    found=1
    break
  fi
  sleep 2
done
if [ "$found" -ne 1 ]; then
  echo "FAIL: exchange linx.telemetry.${APP} não foi criada pelo routing" >&2
  exit 1
fi

# Verificação negativa: pod comum não pode alcançar Mosquitto (default-deny).
kubectl -n "$NS" run "$DENY_POD" --image=busybox:1.36 --labels=app=denied-probe \
  --restart=Never --command -- sleep 60 >/dev/null
kubectl -n "$NS" wait --for=condition=Ready pod/"$DENY_POD" --timeout=60s >/dev/null
if kubectl -n "$NS" exec "$DENY_POD" -- nc -z -w 3 mosquitto.linx.svc.cluster.local 8883 >/dev/null 2>&1; then
  echo "FAIL: NetworkPolicy permitiu pod genérico acessar Mosquitto" >&2
  exit 1
fi

echo "OK: ingestão MQTT/TLS -> routing -> RabbitMQ e default-deny validados"
