"""Guard do token de serviço do Client Agent (issue #84).

`X-Service-Token` é um segredo de infraestrutura compartilhado com o SaaS e
com os agentes. Ele identifica chamadas internas e é distinto do JWT de
usuário validado em `agent.auth`.
"""

import logging
import secrets

from fastapi import Header, HTTPException, Request, status

from agent.config import AgentSettings

SERVICE_TOKEN_HEADER = "X-Service-Token"

logger = logging.getLogger(__name__)


def verify_service_token(
    request: Request,
    x_service_token: str | None = Header(
        default=None, alias=SERVICE_TOKEN_HEADER
    ),
) -> None:
    """Exige o token de serviço compartilhado nas rotas internas.

    Usa comparação em tempo constante e falha fechada: se `SERVICE_TOKEN`
    não estiver configurado, nenhuma chamada é autorizada (`503`).

    A configuração vem do `app.state`, carregada uma vez no lifespan, para
    não reler o `.env` do disco a cada request.
    """
    settings: AgentSettings | None = getattr(
        request.app.state, "settings", None
    )
    expected = settings.service_token if settings is not None else ""
    if not expected:
        logger.warning(
            "SERVICE_TOKEN não configurado; /health bloqueado (fail-closed)."
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service unavailable",
        )

    provided = (x_service_token or "").encode("utf-8")
    if not secrets.compare_digest(provided, expected.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid service token",
        )
