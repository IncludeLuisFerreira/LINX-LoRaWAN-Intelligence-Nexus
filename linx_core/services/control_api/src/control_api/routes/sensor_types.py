"""Rota do catálogo de ``sensor_type`` (#409).

Catálogo global estático: autenticado, sem gate de tenant — o onboarding já
roda em contexto autenticado e o conteúdo não varia por tenant.
"""

from fastapi import APIRouter, Depends, status

from control_api.auth import get_current_principal
from control_api.sensor_types import sensor_type_catalog

router = APIRouter(prefix="/api/v1", tags=["Sensor type"])


@router.get(
    "/sensor-types",
    status_code=status.HTTP_200_OK,
)
def list_sensor_types(
    principal: dict | None = Depends(get_current_principal),
) -> list[dict]:
    return sensor_type_catalog()
