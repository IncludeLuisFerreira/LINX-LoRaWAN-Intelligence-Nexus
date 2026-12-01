"""Guard do token de serviço do Client Agent (issue #84).

`X-Service-Token` é um segredo de infraestrutura compartilhado com o SaaS e
com os agentes. Ele identifica chamadas internas e é distinto do JWT de
usuário validado em `agent.auth`.
"""

import secrets

from fastapi import Header, HTTPException, status

from agent.config import AgentSettings

SERVICE_TOKEN_HEADER = "X-Service-Token"


def verify_service_token(
    x_service_token: str | None = Header(
        default=None, alias=SERVICE_TOKEN_HEADER
    ),
) -> None:
    """Exige o token de serviço compartilhado nas rotas internas.

    Usa comparação em tempo constante e falha fechada: se `SERVICE_TOKEN`
    não estiver configurado, nenhuma chamada é autorizada (`503`).
    """
    expected = AgentSettings().service_token
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="SERVICE_TOKEN is not configured",
        )

    provided = (x_service_token or "").encode("utf-8")
    if not secrets.compare_digest(provided, expected.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid service token",
        )
