"""Rota de onboarding self-service SaaS / Infra/headless (#458).

Autenticação: JWT de owner/admin do tenant ou ``X-Service-Token`` ops. Não
existe chave bootstrap pública. ``Idempotency-Key`` é obrigatória e escopada
por tenant existente (ou pelo principal, ao criar um tenant novo) + endpoint
+ chave.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Response, status
from linx_shared.db.base import get_db
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import (
    get_chirpstack_client,
    get_mqtt_admin_client,
    get_rabbitmq_client,
)
from control_api.mqtt_admin import MqttAdminClient
from control_api.rabbitmq_client import RabbitMQClient
from control_api.services.onboarding_service import (
    OnboardingCreateRequest,
    OnboardingResponse,
    onboard_tenant,
)

router = APIRouter(prefix="/api/v1/onboarding", tags=["Onboarding"])

ONBOARDING_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_400_BAD_REQUEST: {
        "description": "Idempotency-Key ausente ou inválida."
    },
    status.HTTP_401_UNAUTHORIZED: {
        "description": "Credenciais ausentes ou inválidas."
    },
    status.HTTP_403_FORBIDDEN: {
        "description": "Sem permissão de owner/ops para o tenant."
    },
    status.HTTP_404_NOT_FOUND: {
        "description": "tenant_id informado não existe."
    },
    status.HTTP_409_CONFLICT: {
        "description": ("Idempotency-Key reutilizada com corpo divergente.")
    },
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "description": "Payload fora do contrato (tenant/aplicação/plano)."
    },
    status.HTTP_429_TOO_MANY_REQUESTS: {
        "description": "Quota do plano excedida."
    },
    status.HTTP_502_BAD_GATEWAY: {
        "description": "Falha em ChirpStack/RabbitMQ/MQTT ao provisionar."
    },
}


@router.post(
    "/infra",
    status_code=status.HTTP_201_CREATED,
    response_model=OnboardingResponse,
    response_model_exclude_none=True,
    responses=ONBOARDING_RESPONSES,
)
def onboarding_infra(
    payload: OnboardingCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key"
    ),
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
    mqtt_admin: MqttAdminClient | None = Depends(get_mqtt_admin_client),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> OnboardingResponse:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Idempotency-Key"] = idempotency_key or ""
    return onboard_tenant(
        db=db,
        payload=payload,
        idempotency_key=idempotency_key or "",
        principal=principal,
        chirpstack=chirpstack,
        rabbitmq=rabbitmq,
        mqtt_admin=mqtt_admin,
    )
