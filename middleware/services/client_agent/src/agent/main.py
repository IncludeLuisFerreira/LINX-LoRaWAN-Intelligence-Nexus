import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response, status
from linx_shared.logging import (
    configure_logging,
    install_request_id_middleware,
)

from agent.auth import get_current_user
from agent.config import AgentSettings
from agent.grpc_client import SaasGrpcClient
from agent.service_token import verify_service_token

logger = logging.getLogger(__name__)

HEALTH_CACHE_TTL_SECONDS = 5.0


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = AgentSettings()
    # Reutilizada pelas dependencies por request (ex.: guard do /health)
    # para não reler o .env a cada chamada.
    app.state.settings = settings
    client = SaasGrpcClient(
        server=settings.saas_grpc_host,
        timeout=settings.grpc_timeout_seconds,
        cache_ttl_seconds=settings.config_cache_ttl_seconds,
        ca_cert_path=settings.grpc_ca_cert_path,
        client_cert_path=settings.grpc_client_cert_path,
        client_key_path=settings.grpc_client_key_path,
        retry_max_attempts=settings.grpc_retry_max_attempts,
        retry_base_delay_seconds=settings.grpc_retry_base_delay_seconds,
        retry_max_delay_seconds=settings.grpc_retry_max_delay_seconds,
        circuit_breaker_failure_threshold=(
            settings.grpc_circuit_breaker_failure_threshold
        ),
        circuit_breaker_recovery_seconds=(
            settings.grpc_circuit_breaker_recovery_seconds
        ),
    )
    connected = await asyncio.to_thread(client.check_connectivity)
    if connected:
        logger.info("Linx Core acessível em %s", settings.saas_grpc_host)
    app.state.saas_client = client
    app.state.saas_connected = connected
    app.state.saas_checked_at = time.monotonic()

    yield

    client.close()
    logger.info("Canal gRPC encerrado.")


app = FastAPI(title="LINX Client Agent API", lifespan=lifespan)
configure_logging("client-agent", fallback_to_text=True)
install_request_id_middleware(app)


async def _is_saas_connected(fastapi_app: FastAPI) -> bool:
    client = getattr(fastapi_app.state, "saas_client", None)
    if client is None:
        return False

    checked_at = getattr(fastapi_app.state, "saas_checked_at", None)
    now = time.monotonic()
    if checked_at is not None and now - checked_at < HEALTH_CACHE_TTL_SECONDS:
        return fastapi_app.state.saas_connected

    connected = await asyncio.to_thread(client.check_connectivity)
    fastapi_app.state.saas_connected = connected
    fastapi_app.state.saas_checked_at = now
    return connected


@app.get("/health", dependencies=[Depends(verify_service_token)])
async def health(request: Request, response: Response) -> dict:
    connected = await _is_saas_connected(request.app)
    if not connected:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ok" if connected else "degraded",
        "saas_grpc": connected,
    }


@app.get("/api/v1/agent/me")
async def agent_me(user: dict = Depends(get_current_user)) -> dict:
    """Endpoint protegido: devolve as claims do JWT validado.

    `GET /health` exige `X-Service-Token` (#84) e não usa esta dependência
    de JWT: as duas credenciais são independentes.
    """
    return user
