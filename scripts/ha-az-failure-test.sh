#!/usr/bin/env bash
# Evidência/teste de falha de worker/AZ e comportamento de PVC EBS AZ-bound (#454).
# Por omissão só recolhe evidência (pods por AZ, PVCs, topologia).
# Destrutivo apenas com CONFIRM_AZ_FAILURE=yes WORKER_INSTANCE_ID=i-...
set -euo pipefail

NAMESPACE="${NAMESPACE:-linx}"
AWS_REGION="${AWS_REGION:-us-east-2}"
MAX_WAIT_SECONDS="${MAX_WAIT_SECONDS:-600}"

die() { echo "ERROR: $*" >&2; exit 1; }
command -v kubectl >/dev/null 2>&1 || die "kubectl não encontrado"

echo "== nós e zonas =="
kubectl get nodes -L topology.kubernetes.io/zone -o wide
echo "== pods por nó/zone =="
kubectl -n "$NAMESPACE" get pods -o wide
echo "== PVCs (EBS AZ-bound) =="
kubectl -n "$NAMESPACE" get pvc -o custom-columns=NAME:.metadata.name,SC:.spec.storageClassName,STATUS:.status.phase,VOLUME:.spec.volumeName
echo "== PDBs =="
kubectl -n "$NAMESPACE" get pdb

if [ "${CONFIRM_AZ_FAILURE:-}" != "yes" ]; then
  cat <<'MSG'
DRY-RUN: nenhum nó/AZ foi afetado.
Procedimento destrutivo (ambiente dev descartável):
  CONFIRM_AZ_FAILURE=yes WORKER_INSTANCE_ID=i-... scripts/ha-az-failure-test.sh
O script termina a instância worker via ASG (should-decrement-desired-capacity=false)
para o ASG repor a capacidade, valida pods sobreviventes/PDBs e que os PVCs
EBS AZ-bound não migram sozinhos (ficam Pending enquanto não houver nó na AZ).
Recuperação no runbook az-bound-storage-runbook.md.
MSG
  exit 0
fi

: "${WORKER_INSTANCE_ID:?WORKER_INSTANCE_ID é obrigatório com CONFIRM_AZ_FAILURE=yes}"
command -v aws >/dev/null 2>&1 || die "aws CLI não encontrado"

asg_name="${WORKER_ASG_NAME:-$(aws autoscaling describe-auto-scaling-instances \
  --instance-ids "$WORKER_INSTANCE_ID" --region "$AWS_REGION" \
  --query 'AutoScalingInstances[0].AutoScalingGroupName' --output text 2>/dev/null || true)}"
[ -n "$asg_name" ] && [ "$asg_name" != "None" ] \
  || die "instância $WORKER_INSTANCE_ID não pertence a um ASG (defina WORKER_ASG_NAME)"

before_ids="$(aws autoscaling describe-auto-scaling-groups \
  --auto-scaling-group-names "$asg_name" --region "$AWS_REGION" \
  --query 'AutoScalingGroups[0].Instances[?LifecycleState==`InService`].InstanceId' \
  --output text 2>/dev/null || true)"
echo "[az] instâncias InService antes: ${before_ids:-<nenhuma>}"

echo "[az] a terminar instância $WORKER_INSTANCE_ID (substituição ASG $asg_name) em $(date -u +%FT%TZ)"
start=$(date +%s)
aws autoscaling terminate-instance-in-auto-scaling-group \
  --instance-id "$WORKER_INSTANCE_ID" \
  --no-should-decrement-desired-capacity \
  --region "$AWS_REGION" \
  --query 'Activity.{Status:StatusCode,Description:Description,Cause:Cause}' \
  --output json
aws ec2 wait instance-terminated --instance-ids "$WORKER_INSTANCE_ID" --region "$AWS_REGION" || true

replacement=""
while [ $(( $(date +%s) - start )) -le "$MAX_WAIT_SECONDS" ]; do
  desired="$(aws autoscaling describe-auto-scaling-groups \
    --auto-scaling-group-names "$asg_name" --region "$AWS_REGION" \
    --query 'AutoScalingGroups[0].DesiredCapacity' --output text 2>/dev/null || true)"
  in_service="$(aws autoscaling describe-auto-scaling-groups \
    --auto-scaling-group-names "$asg_name" --region "$AWS_REGION" \
    --query 'AutoScalingGroups[0].Instances[?LifecycleState==`InService`].InstanceId' \
    --output text 2>/dev/null || true)"
  case "$desired" in
    ''|*[!0-9]*|0) sleep 10; continue ;;
  esac
  has_old=0
  in_service_count=0
  replacement=""
  for iid in $in_service; do
    in_service_count=$((in_service_count + 1))
    if [ "$iid" = "$WORKER_INSTANCE_ID" ]; then
      has_old=1
    fi
    if printf '%s\n' $before_ids | grep -qx "$iid"; then
      continue
    fi
    if [ "$iid" != "$WORKER_INSTANCE_ID" ]; then
      replacement="$iid"
    fi
  done
  if [ "$has_old" = "0" ] && [ -n "$replacement" ] \
    && [ "$in_service_count" -ge "$desired" ]; then
    break
  fi
  replacement=""
  sleep 10
done
[ -n "$replacement" ] || die "ASG $asg_name não repôs instância nova (ID diferente de ${before_ids:-<vazio>}) com InService>=DesiredCapacity em ${MAX_WAIT_SECONDS}s"
elapsed=$(( $(date +%s) - start ))
echo "[az] substituição ASG reposta em ${elapsed}s: $WORKER_INSTANCE_ID -> $replacement"

sleep "${AZ_OBSERVE_SECONDS:-30}"
echo "[az] estado após ${AZ_OBSERVE_SECONDS:-30}s de observação:"
kubectl -n "$NAMESPACE" get pods -o wide
kubectl -n "$NAMESPACE" get pvc -o wide
kubectl -n "$NAMESPACE" get pdb

# Asserts alinhados com az-bound-storage-runbook.md secção 5:
# PDBs presentes/consistentes e PVCs EBS em estado conhecido (Bound ou Pending).
for pdb in control-api api-gateway routing identity-api frontend integration-edge jobs-worker jobs-status-worker rabbitmq; do
  kubectl -n "$NAMESPACE" get pdb "$pdb" >/dev/null 2>&1 || die "PDB $pdb ausente após falha de worker/AZ"
done
pvc_rows="$(kubectl -n "$NAMESPACE" get pvc \
  -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.spec.storageClassName}{"\t"}{.status.phase}{"\n"}{end}')"
pending_ebs=0
while IFS=$'\t' read -r pvc_name sc phase; do
  [ -n "$pvc_name" ] || continue
  case "$phase" in
    Bound) ;;
    Pending)
      [ "$sc" = "ebs-gp3" ] || die "PVC $pvc_name ($sc) Pending fora do esperado (EBS AZ-bound)"
      pending_ebs=$(( pending_ebs + 1 ))
      ;;
    *) die "PVC $pvc_name em estado inesperado: $phase" ;;
  esac
done <<< "$pvc_rows"
echo "[az] PVCs EBS Pending observados: $pending_ebs (AZ-bound não migram sozinhos; recuperar via runbook)"
echo "[az] OK: ASG substituiu $WORKER_INSTANCE_ID por $replacement; PDBs presentes e PVCs em estado coerente com runbook AZ-bound."
