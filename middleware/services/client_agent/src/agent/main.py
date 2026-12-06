import logging

from fastapi import Depends, FastAPI, Response
from linx_shared.logging import (
    configure_logging,
    install_request_id_middleware,
)

from agent.auth import get_current_user
from agent.config import AgentSettings
from agent.service_token import verify_service_token

logger = logging.getLogger(__name__)

app = FastAPI(title="LINX Client Agent API")
configure_logging("client-agent", fallback_to_text=True)
install_request_id_middleware(app)


@app.on_event("startup")
def _load_settings() -> None:
    # Reutilizada pelas dependencies por request (ex.: guard do /health)
    # para não reler o .env a cada chamada.
    app.state.settings = AgentSettings()


@app.get("/health", dependencies=[Depends(verify_service_token)])
async def health(response: Response) -> dict:
    """Health local: sem dependência de serviço externo (#336).

    O antigo `check_connectivity` gRPC contra o `agent_bridge` foi removido
    junto com o serviço. Falha externa deixa de degradar o /health.
    """
    return {"status": "ok"}


@app.get("/api/v1/agent/me")
async def agent_me(user: dict = Depends(get_current_user)) -> dict:
    """Endpoint protegido: devolve as claims do JWT validado.

    `GET /health` exige `X-Service-Token` (#84) e não usa esta dependência
    de JWT: as duas credenciais são independentes.
    """
    return user
