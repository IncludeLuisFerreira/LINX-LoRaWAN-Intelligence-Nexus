#!/usr/bin/env bash
# Cria/atualiza o Secret Kubernetes `linx-grpc-tls` a partir dos certificados
# gerados por `scripts/gen-grpc-certs.sh` (issue #339).
#
# O Secret é consumido como servidor mTLS pelo docker-provisioner
# (`GRPC_TLS_CA_CERT_PATH`/`GRPC_TLS_CERT_CHAIN_PATH`/
# `GRPC_TLS_PRIVATE_KEY_PATH`) e como cliente mTLS por jobs-worker e
# control-api (`PROVISIONER_GRPC_CA_CERT_PATH`/
# `PROVISIONER_GRPC_CLIENT_CERT_PATH`/`PROVISIONER_GRPC_CLIENT_KEY_PATH`).
# Nenhuma chave é impressa no terminal.
#
# Uso (na máquina com kubectl configurado para o cluster):
#   infra/scripts/create-grpc-tls-secret.sh
#
# Variáveis opcionais:
#   GRPC_CERT_DIR   diretório dos certificados (default: certs/grpc na raiz do repo)
#   LINX_NAMESPACE  namespace Kubernetes (default: linx)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

CERT_DIR="${GRPC_CERT_DIR:-$REPO_ROOT/certs/grpc}"
NAMESPACE="${LINX_NAMESPACE:-linx}"
SECRET_NAME="linx-grpc-tls"

CA_CERT="$CERT_DIR/ca/ca.crt"
SERVER_CERT="$CERT_DIR/server/server.crt"
SERVER_KEY="$CERT_DIR/server/server.key"
CLIENT_CERT="$CERT_DIR/client/client.crt"
CLIENT_KEY="$CERT_DIR/client/client.key"

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

command -v kubectl >/dev/null 2>&1 || fail "kubectl não encontrado no PATH."

for file in "$CA_CERT" "$SERVER_CERT" "$SERVER_KEY" "$CLIENT_CERT" "$CLIENT_KEY"; do
  [ -s "$file" ] || fail "certificado ausente ou vazio: $file. Gere com 'bash scripts/gen-grpc-certs.sh' na raiz do repositório."
done

if ! kubectl get namespace "$NAMESPACE" >/dev/null 2>&1; then
  fail "namespace '$NAMESPACE' não existe. Aplique infra/kubernetes/base/namespace.yaml primeiro."
fi

# --dry-run=client -o yaml | kubectl apply torna a operação idempotente.
kubectl -n "$NAMESPACE" create secret generic "$SECRET_NAME" \
  --from-file=ca.crt="$CA_CERT" \
  --from-file=server.crt="$SERVER_CERT" \
  --from-file=server.key="$SERVER_KEY" \
  --from-file=client.crt="$CLIENT_CERT" \
  --from-file=client.key="$CLIENT_KEY" \
  --dry-run=client -o yaml | kubectl -n "$NAMESPACE" apply -f -

echo "Secret '$SECRET_NAME' criado/atualizado no namespace '$NAMESPACE' (chaves não impressas)."
echo "Consumo servidor: GRPC_TLS_CA_CERT_PATH/GRPC_TLS_CERT_CHAIN_PATH/GRPC_TLS_PRIVATE_KEY_PATH (docker-provisioner)"
echo "Consumo clientes: PROVISIONER_GRPC_CA_CERT_PATH/PROVISIONER_GRPC_CLIENT_CERT_PATH/PROVISIONER_GRPC_CLIENT_KEY_PATH (jobs-worker/control-api)"
