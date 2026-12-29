"""Rota única de ingestão de uplinks (#376).

Recebe o payload bruto de qualquer provedor autenticado pelo token da
conexão, normaliza para ``CanonicalUplinkEvent`` e publica só o evento
canônico em ``tenant.{app_id}.canonical``.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Response, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.tenant_quota import (
    QUOTA_STORAGE_BYTES,
    QUOTA_UPLINKS_PER_DAY,
)
from linx_shared.models.usage import (
    USAGE_BYTES_UPLINK,
    USAGE_UPLINKS,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import get_ingest_connection
from control_api.dependencies import get_canonical_publisher
from control_api.ingest.errors import NormalizationError
from control_api.ingest.normalizer import normalize
from control_api.services import metering
from control_api.services.plan_limits import (
    PLAN_LIMIT_RESPONSES,
    apply_usage_warning_header,
    check_plan_limit,
    merge_usage_warning,
)

router = APIRouter(prefix="/api/v1/ingest", tags=["Ingest"])


def _payload_app_id(raw: dict[str, Any]) -> uuid.UUID | None:
    """Extrai um ``app_id`` que seja UUID (cross-app) do payload, se houver."""
    candidates: list[Any] = [raw.get("app_id"), raw.get("application_id")]
    device_info = raw.get("deviceInfo")
    if isinstance(device_info, dict):
        candidates.append(device_info.get("applicationId"))

    for candidate in candidates:
        if not candidate:
            continue
        try:
            return uuid.UUID(str(candidate))
        except (TypeError, ValueError):
            continue
    return None


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Connection not found!",
    )


@router.post(
    "/v1/{provider_type}/{connection_id}",
    status_code=status.HTTP_202_ACCEPTED,
    responses=PLAN_LIMIT_RESPONSES,
)
def ingest_uplink(
    provider_type: str,
    connection_id: UUID4,
    response: Response,
    payload: dict[str, Any] = Body(...),
    connection: NetworkConnection = Depends(get_ingest_connection),
    db: Session = Depends(get_db),
    publisher=Depends(get_canonical_publisher),
) -> dict[str, Any]:
    if provider_type != connection.provider_type:
        # Provider divergente nunca revela a conexão de outro tipo.
        raise _not_found()

    application = db.get(Application, connection.app_id)
    if application is None or application.tenant_id != connection.tenant_id:
        raise _not_found()

    payload_app_id = _payload_app_id(payload)
    if payload_app_id is not None and payload_app_id != connection.app_id:
        raise _not_found()

    try:
        event = normalize(
            provider_type,
            payload,
            connection.app_id,
            connection.id,
        )
    except NormalizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    # Exige vínculo real: o device precisa existir na app da conexão e estar
    # associado exatamente a esta conexão southbound. Um dev_eui de outra app
    # (ou de outra conexão) nunca é aceito; a busca é escopada por app_id.
    device = db.scalar(
        select(Device).where(
            Device.app_id == connection.app_id,
            Device.dev_eui == event.dev_eui,
        )
    )
    if device is None or device.network_connection_id != connection.id:
        raise _not_found()

    if publisher is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Canonical event publisher is not configured",
        )

    # Bloqueio antes de aceitar/enfileirar: evento rejeitado não soma uso.
    warning = check_plan_limit(
        db,
        application.tenant_id,
        QUOTA_UPLINKS_PER_DAY,
        delta=1,
        app_id=application.id,
    )
    storage_warning = check_plan_limit(
        db,
        application.tenant_id,
        QUOTA_STORAGE_BYTES,
        delta=1,
        app_id=application.id,
    )
    warning = merge_usage_warning(warning, storage_warning)

    publisher.publish(event)

    event_key = f"uplink:{event.event_id}"
    metering.record_usage(
        tenant_id=application.tenant_id,
        app_id=application.id,
        metric=USAGE_UPLINKS,
        delta=1,
        event_id=event_key,
    )
    payload_bytes = len(
        json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
    )
    metering.record_usage(
        tenant_id=application.tenant_id,
        app_id=application.id,
        metric=USAGE_BYTES_UPLINK,
        delta=max(1, payload_bytes),
        event_id=event_key,
    )
    apply_usage_warning_header(response, warning)
    return {"accepted": True, "event_id": str(event.event_id)}
