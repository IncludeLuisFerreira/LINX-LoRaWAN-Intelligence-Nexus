"""Operações da frota de gateways compartilhados (#459).

Rotas restritas à operação LINX (service token, admin global ou usuário com
``TenantUser.is_gateway_admin`` em tenant da allowlist ops). Clientes comuns
não visualizam nem alteram gateways. O inventário é local (sem FK para o
ChirpStack); status/última atividade são derivados do ``last_seen_at`` lido
via adapter ChirpStack 4.19. Toda mutação é auditada com ``tenant_id=None``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.db.base import get_db
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.authorization import require_gateway_ops_access
from control_api.dependencies import get_chirpstack_client
from control_api.models import GatewayInventory
from control_api.providers.base import ProviderValidationError
from control_api.providers.chirpstack_adapter import (
    ChirpStackAdapter,
    GatewaySnapshot,
)
from control_api.services.audit_service import (
    actor_from_principal,
    record_audit,
)
from control_api.services.gateway_fleet import (
    GatewayStatus,
    alert_for_status,
    classify_gateway_status,
    validate_gateway_id,
)

router = APIRouter(
    prefix="/api/v1/ops/gateways",
    tags=["Gateway Fleet"],
    dependencies=[Depends(require_gateway_ops_access)],
)


def _clean_text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


class GatewayCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gateway_id: str
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    location: str = Field(default="", max_length=255)
    region: str = Field(default="", max_length=32)
    frequency: str = Field(default="", max_length=32)
    max_clients: int = Field(default=0, ge=0)
    max_devices: int = Field(default=0, ge=0)

    @field_validator("gateway_id")
    @classmethod
    def _validate_gateway_id(cls, value: str) -> str:
        try:
            return validate_gateway_id(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator(
        "name", "description", "location", "region", "frequency", mode="before"
    )
    @classmethod
    def _strip_text(cls, value: Any) -> str:
        return _clean_text(value)


class GatewayUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    location: str | None = Field(default=None, max_length=255)
    region: str | None = Field(default=None, max_length=32)
    frequency: str | None = Field(default=None, max_length=32)
    max_clients: int | None = Field(default=None, ge=0)
    max_devices: int | None = Field(default=None, ge=0)

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data: Any) -> Any:
        if isinstance(data, dict):
            nulls = [
                key
                for key in cls.model_fields
                if key in data and data[key] is None
            ]
            if nulls:
                raise ValueError(
                    "Fields cannot be null: " + ", ".join(sorted(nulls))
                )
        return data

    @field_validator(
        "name", "description", "location", "region", "frequency", mode="before"
    )
    @classmethod
    def _strip_text(cls, value: Any) -> Any:
        if value is None:
            return None
        return _clean_text(value)


class GatewayView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    gateway_id: str
    name: str
    description: str
    location: str
    region: str
    frequency: str
    max_clients: int
    max_devices: int
    status: GatewayStatus
    last_seen_at: datetime | None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class GatewayStatusResponse(BaseModel):
    total: int
    online: int
    degraded: int
    offline: int
    never_seen: int
    generated_at: datetime


class GatewayCapacityResponse(BaseModel):
    max_clients: int
    max_devices: int


class GatewayRegionCoverage(BaseModel):
    region: str
    gateways: int
    online: int
    degraded: int
    offline: int
    never_seen: int
    max_clients: int
    max_devices: int


class GatewayCoverageResponse(BaseModel):
    total_gateways: int
    by_status: dict[str, int]
    by_region: dict[str, int]
    by_frequency: dict[str, int]
    capacity: GatewayCapacityResponse
    regions: list[GatewayRegionCoverage]


class GatewayAlertView(BaseModel):
    gateway_id: str
    alert_type: Literal["gateway_degraded", "gateway_offline"]
    severity: Literal["warning", "critical"]
    status: GatewayStatus
    message: str
    last_seen_at: datetime | None


def _load_snapshots(client: Any) -> dict[str, GatewaySnapshot]:
    adapter = ChirpStackAdapter(client)
    try:
        snapshots = adapter.list_gateways()
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=exc.message,
        ) from exc
    except ProviderValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return {snapshot.gateway_id: snapshot for snapshot in snapshots}


def _view(
    row: GatewayInventory, snapshot: GatewaySnapshot | None
) -> GatewayView:
    last_seen_at = snapshot.last_seen_at if snapshot is not None else None
    return GatewayView(
        gateway_id=row.gateway_id,
        name=row.name,
        description=row.description,
        location=row.location,
        region=row.region,
        frequency=row.frequency,
        max_clients=row.max_clients,
        max_devices=row.max_devices,
        status=classify_gateway_status(last_seen_at),
        last_seen_at=last_seen_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _all_views(
    db: Session, client: Any
) -> list[tuple[GatewayInventory, GatewayView]]:
    rows = list(
        db.scalars(
            select(GatewayInventory).order_by(GatewayInventory.gateway_id)
        ).all()
    )
    snapshots = _load_snapshots(client)
    return [(row, _view(row, snapshots.get(row.gateway_id))) for row in rows]


def _row_or_404(db: Session, gateway_id: str) -> GatewayInventory:
    row = db.get(GatewayInventory, gateway_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Gateway not found!",
        )
    return row


@router.get("", response_model=list[GatewayView])
def list_gateways(
    region: str | None = Query(default=None),
    frequency: str | None = Query(default=None),
    gateway_status: GatewayStatus | None = Query(default=None, alias="status"),
    db: Session = Depends(get_db),
    client: Any = Depends(get_chirpstack_client),
):
    views = [view for _row, view in _all_views(db, client)]
    if region is not None:
        cleaned = region.strip()
        views = [view for view in views if view.region == cleaned]
    if frequency is not None:
        cleaned = frequency.strip()
        views = [view for view in views if view.frequency == cleaned]
    if gateway_status is not None:
        views = [view for view in views if view.status == gateway_status]
    return views


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=GatewayView,
)
def create_gateway(
    payload: GatewayCreate,
    db: Session = Depends(get_db),
    client: Any = Depends(get_chirpstack_client),
    principal: dict[str, Any] | None = Depends(get_current_principal),
    _access: dict[str, Any] | None = Depends(require_gateway_ops_access),
):
    existing = db.get(GatewayInventory, payload.gateway_id)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Gateway already exists!",
        )
    row = GatewayInventory(**payload.model_dump())
    # Lê o snapshot antes de persistir: falha do ChirpStack devolve 502 sem
    # deixar mutação/auditoria órfãs (retry continua possível).
    snapshots = _load_snapshots(client)
    db.add(row)
    db.commit()
    db.refresh(row)
    record_audit(
        tenant_id=None,
        actor=actor_from_principal(principal),
        action="create",
        resource_type="gateway",
        resource_id=row.gateway_id,
        delta={
            "gateway_id": row.gateway_id,
            "name": row.name,
            "region": row.region,
            "frequency": row.frequency,
            "max_clients": row.max_clients,
            "max_devices": row.max_devices,
        },
    )
    return _view(row, snapshots.get(row.gateway_id))


@router.get("/status", response_model=GatewayStatusResponse)
def gateway_status_summary(
    db: Session = Depends(get_db),
    client: Any = Depends(get_chirpstack_client),
):
    views = [view for _row, view in _all_views(db, client)]
    counts = {"online": 0, "degraded": 0, "offline": 0, "never_seen": 0}
    for view in views:
        counts[view.status] += 1
    return GatewayStatusResponse(
        total=len(views),
        **counts,
        generated_at=datetime.now(timezone.utc),
    )


@router.get("/coverage", response_model=GatewayCoverageResponse)
def gateway_coverage(
    db: Session = Depends(get_db),
    client: Any = Depends(get_chirpstack_client),
):
    views = [view for _row, view in _all_views(db, client)]
    by_status = {"online": 0, "degraded": 0, "offline": 0, "never_seen": 0}
    by_region: dict[str, int] = {}
    by_frequency: dict[str, int] = {}
    regions: dict[str, GatewayRegionCoverage] = {}
    max_clients = 0
    max_devices = 0
    for view in views:
        by_status[view.status] += 1
        region_key = view.region or "unknown"
        frequency_key = view.frequency or "unknown"
        by_region[region_key] = by_region.get(region_key, 0) + 1
        by_frequency[frequency_key] = by_frequency.get(frequency_key, 0) + 1
        max_clients += view.max_clients
        max_devices += view.max_devices
        item = regions.get(region_key)
        if item is None:
            item = GatewayRegionCoverage(
                region=region_key,
                gateways=0,
                online=0,
                degraded=0,
                offline=0,
                never_seen=0,
                max_clients=0,
                max_devices=0,
            )
            regions[region_key] = item
        item.gateways += 1
        setattr(item, view.status, getattr(item, view.status) + 1)
        item.max_clients += view.max_clients
        item.max_devices += view.max_devices
    return GatewayCoverageResponse(
        total_gateways=len(views),
        by_status=by_status,
        by_region=by_region,
        by_frequency=by_frequency,
        capacity=GatewayCapacityResponse(
            max_clients=max_clients,
            max_devices=max_devices,
        ),
        regions=[item for _key, item in sorted(regions.items())],
    )


@router.get("/alerts", response_model=list[GatewayAlertView])
def gateway_alerts(
    db: Session = Depends(get_db),
    client: Any = Depends(get_chirpstack_client),
):
    alerts: list[dict[str, Any]] = []
    for _row, view in _all_views(db, client):
        alert = alert_for_status(
            view.gateway_id,
            view.status,
            last_seen_at=view.last_seen_at,
        )
        if alert is not None:
            alerts.append(alert)
    return alerts


@router.get("/{gateway_id}", response_model=GatewayView)
def get_gateway(
    gateway_id: str,
    db: Session = Depends(get_db),
    client: Any = Depends(get_chirpstack_client),
):
    row = _row_or_404(db, gateway_id)
    snapshots = _load_snapshots(client)
    return _view(row, snapshots.get(row.gateway_id))


@router.patch("/{gateway_id}", response_model=GatewayView)
def update_gateway(
    gateway_id: str,
    payload: GatewayUpdate,
    db: Session = Depends(get_db),
    client: Any = Depends(get_chirpstack_client),
    principal: dict[str, Any] | None = Depends(get_current_principal),
    _access: dict[str, Any] | None = Depends(require_gateway_ops_access),
):
    row = _row_or_404(db, gateway_id)
    changes = payload.model_dump(exclude_unset=True)
    # Lê o snapshot antes de persistir: falha do ChirpStack devolve 502 sem
    # deixar mutação/auditoria órfãs (retry continua possível).
    snapshots = _load_snapshots(client)
    for key, value in changes.items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    record_audit(
        tenant_id=None,
        actor=actor_from_principal(principal),
        action="update",
        resource_type="gateway",
        resource_id=row.gateway_id,
        delta=changes,
    )
    return _view(row, snapshots.get(row.gateway_id))


@router.delete("/{gateway_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_gateway(
    gateway_id: str,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
    _access: dict[str, Any] | None = Depends(require_gateway_ops_access),
):
    row = _row_or_404(db, gateway_id)
    db.delete(row)
    db.commit()
    record_audit(
        tenant_id=None,
        actor=actor_from_principal(principal),
        action="delete",
        resource_type="gateway",
        resource_id=gateway_id,
    )
    return None
