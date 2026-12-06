#!/usr/bin/env bash
# Sobe os microserviços do módulo SaaS em modo desenvolvimento:
#   identity_api       -> REST  (http://localhost:8000)
#   control_api        -> REST+gRPC (http://localhost:8002, gRPC 127.0.0.1:50051)
#   docker_provisioner -> gRPC  (localhost:50052)
#   jobs_worker        -> consome RabbitMQ e chama o docker_provisioner
#   jobs_status_worker -> consome RabbitMQ e atualiza o status dos jobs
# Ctrl+C encerra os seis.
#
# Requer um RabbitMQ acessível em RABBITMQ_AMQP_URL (por exemplo,
# `docker compose up -d rabbitmq` ou um broker local na porta 5672).
set -euo pipefail

cd "$(dirname "$0")/.."

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

echo "Aplicando migrations..."
poetry run task migrate

pids=()
cleanup() {
  echo ""
  echo "Encerrando serviços..."
  for pid in "${pids[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "Subindo identity_api (REST :8000)..."
poetry -C services/identity_api run uvicorn identity_api.main:app --reload &
pids+=("$!")

echo "Subindo control_api (REST :8002, gRPC :50051)..."
# O control_api.env carrega JWT_PUBLIC_KEY e AGENT_REPORT_TOKEN; é carregado
# apenas neste subshell para não expor esses segredos aos demais processos.
if [ ! -f services/control_api/control_api.env ]; then
  if [ ! -f control_api.env ]; then
    echo "control_api.env não encontrado. Copie o exemplo:"
    echo "  cp control_api.env.example control_api.env"
    exit 1
  fi
  ENV_FILE="control_api.env"
else
  ENV_FILE="services/control_api/control_api.env"
fi
(
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
  GRPC_HOST=127.0.0.1 GRPC_PORT=50051 \
    poetry -C services/control_api run uvicorn control_api.main:app --port 8002
) &
pids+=("$!")

echo "Subindo docker_provisioner (gRPC :50052)..."
# O .env compartilhado tem GRPC_PORT=50051 (control_api); sobrescreve para
# evitar que os dois servidores tentem a mesma porta no modo host.
GRPC_HOST=127.0.0.1 GRPC_PORT=50052 \
  poetry -C services/docker_provisioner run python -m docker_provisioner.server &
pids+=("$!")

echo "Subindo jobs_worker (RabbitMQ)..."
poetry -C services/jobs_worker run python -m jobs_worker.main &
pids+=("$!")

echo "Subindo jobs_status_worker (RabbitMQ)..."
poetry -C services/jobs_status_worker run python -m jobs_status_worker.main &
pids+=("$!")

echo "Serviços rodando. Pressione Ctrl+C para encerrar."
wait
