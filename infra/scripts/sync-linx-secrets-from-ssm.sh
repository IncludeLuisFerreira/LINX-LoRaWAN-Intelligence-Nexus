#!/usr/bin/env bash
# Sincroniza os segredos da aplicação do SSM Parameter Store para o Secret
# Kubernetes `linx-secrets` no namespace `linx` (issue #339).
#
# Rode este script NO MASTER do cluster (ele usa o instance profile da
# instância) ou em qualquer host com credenciais AWS e kubectl configurado.
#
# Uso:
#   infra/scripts/sync-linx-secrets-from-ssm.sh
#
# Variáveis opcionais:
#   LINX_APP_SECRETS_PARAMETER  nome do parâmetro SSM (default: /linx/app-secrets)
#   AWS_REGION                  região AWS (default: us-east-2)
#   LINX_NAMESPACE              namespace Kubernetes (default: linx)
#
# O conteúdo é enviado por pipe; nenhum valor é impresso no terminal/log.
# O parâmetro deve estar no formato env-file (KEY=value), o mesmo aceito por
# `kubectl create secret generic --from-env-file`.
set -euo pipefail

PARAM_NAME="${LINX_APP_SECRETS_PARAMETER:-/linx/app-secrets}"
AWS_REGION="${AWS_REGION:-us-east-2}"
NAMESPACE="${LINX_NAMESPACE:-linx}"
SECRET_NAME="linx-secrets"

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

command -v aws >/dev/null 2>&1 || fail "aws CLI não encontrado no PATH."
command -v kubectl >/dev/null 2>&1 || fail "kubectl não encontrado no PATH."

if ! kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then
  fail "namespace '$NAMESPACE' não existe. Aplique infra/kubernetes/base/namespace.yaml primeiro."
fi

# Erros do AWS CLI (ex.: ParameterNotFound) não contêm segredos e podem ser
# exibidos para facilitar o diagnóstico. O valor do parâmetro não é impresso.
if ! PARAM_VALUE="$(aws ssm get-parameter \
  --name "$PARAM_NAME" \
  --with-decryption \
  --region "$AWS_REGION" \
  --query 'Parameter.Value' \
  --output text)"; then
  fail "não foi possível ler o parâmetro SSM '$PARAM_NAME' na região '$AWS_REGION'. Verifique se ele existe e se a identidade usada tem ssm:GetParameter + kms:Decrypt."
fi

if [ -z "$PARAM_VALUE" ] || [ "$PARAM_VALUE" = "None" ]; then
  fail "o parâmetro SSM '$PARAM_NAME' está vazio ou ausente. Popule-o com um env-file KEY=value antes de rodar este script."
fi

if ! printf '%s\n' "$PARAM_VALUE" | grep -Eq '^[A-Za-z_][A-Za-z0-9_]*='; then
  fail "o parâmetro SSM '$PARAM_NAME' não contém nenhuma linha KEY=value válida (formato env-file)."
fi

# Falha cedo em vez de deixar os pods em CrashLoop por chave ausente.
REQUIRED_KEYS="
POSTGRES_USER
POSTGRES_PASSWORD
POSTGRES_DB
POSTGRES_REPLICATION_PASSWORD
DATABASE_URL
SERVICE_TOKEN
PROVISIONER_SERVICE_TOKEN
CHIRPSTACK_API_TOKEN
RABBITMQ_ADMIN_USER
RABBITMQ_ADMIN_PASSWORD
RABBITMQ_TENANT_SECRET
RABBITMQ_AMQP_URL
RABBITMQ_ERLANG_COOKIE
REDIS_PASSWORD
REDIS_SENTINEL_PASSWORD
"
for key in $REQUIRED_KEYS; do
  if ! printf '%s\n' "$PARAM_VALUE" | grep -q "^${key}="; then
    fail "chave obrigatória ausente no parâmetro SSM '$PARAM_NAME': $key"
  fi
done

if printf '%s\n' "$PARAM_VALUE" | grep -Eq '^DATABASE_URL=.*@(postgres|postgres-0\.postgres)\.linx\.svc\.cluster\.local'; then
  echo "WARNING: DATABASE_URL ainda aponta para o Postgres in-cluster (postgres/postgres-0), removido em #454. Use o endpoint RDS Multi-AZ (terraform output -raw rds_endpoint)." >&2
fi

# --from-env-file=/dev/stdin evita gravar o segredo em disco; o dry-run
# permite aplicar de forma idempotente (create ou update).
printf '%s\n' "$PARAM_VALUE" | kubectl -n "$NAMESPACE" create secret generic "$SECRET_NAME" \
  --from-env-file=/dev/stdin \
  --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -

unset PARAM_VALUE

echo "Secret '$SECRET_NAME' sincronizado no namespace '$NAMESPACE' a partir de '$PARAM_NAME' (valores não impressos)."
echo "Reinicie os workloads que usam o Secret para garantir o rollout:"
echo "  kubectl -n $NAMESPACE rollout restart deployment/identity-api deployment/jobs-worker deployment/jobs-status-worker"
