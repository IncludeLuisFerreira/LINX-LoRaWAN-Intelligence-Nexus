"""Adapter do ChirpStack interno, reutilizando ``ChirpStackClient`` (#376)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.schemas.device import DeviceCreate

from control_api.providers.base import (
    DeviceProfileNotFound,
    NetworkProviderAdapter,
    ProviderValidationError,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GatewaySnapshot:
    """Dados de gateway expostos pelo ChirpStack para o inventário local."""

    gateway_id: str
    name: str
    description: str
    properties: dict[str, str]
    last_seen_at: datetime | None


def _validate_gateway_id(value: Any) -> str:
    gateway_id = str(value or "")
    if len(gateway_id) != 16 or any(
        ch not in "0123456789abcdef" for ch in gateway_id
    ):
        raise ProviderValidationError(
            "ChirpStack returned a gateway_id that is not 16 lowercase "
            "hex characters"
        )
    return gateway_id


def _timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if hasattr(value, "ToDatetime"):
        if (
            getattr(value, "seconds", 0) == 0
            and getattr(value, "nanos", 0) == 0
        ):
            return None
        parsed = value.ToDatetime(tzinfo=timezone.utc)
    elif isinstance(value, datetime):
        parsed = value
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class ChirpStackAdapter(NetworkProviderAdapter):
    """Traduz o contrato canônico para as RPCs do ChirpStack."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def _tenant_id(self, connection: NetworkConnection) -> str:
        return str(connection.tenant_id)

    def provision_device(
        self,
        device: DeviceCreate,
        app_key: str,
        connection: NetworkConnection,
    ) -> None:
        try:
            profiles = self._client.list_device_profiles(
                self._tenant_id(connection)
            )
        except ExternalServiceError as exc:
            raise ProviderValidationError(exc.message) from exc

        if str(device.device_profile_id) not in {
            profile.id for profile in profiles
        }:
            raise DeviceProfileNotFound(
                "Device profile not found for this tenant!"
            )

        created = False
        try:
            self._client.create_device_for_app(
                dev_eui=device.dev_eui,
                application_id=str(device.app_id),
                device_profile_id=str(device.device_profile_id),
                join_eui=device.join_eui,
            )
            created = True
            self._client.create_device_keys(device.dev_eui, app_key)
        except ExternalServiceError:
            if created:
                self._delete_best_effort(device.dev_eui)
            raise

    def deprovision_device(
        self, dev_eui: str, connection: NetworkConnection
    ) -> None:
        self._client.delete_device(dev_eui)

    def send_downlink(
        self,
        dev_eui: str,
        data: bytes,
        f_port: int,
        confirmed: bool,
        connection: NetworkConnection,
    ) -> None:
        self._client.enqueue(
            dev_eui=dev_eui,
            data=data,
            f_port=f_port,
            confirmed=confirmed,
        )

    def validate_connection(self, connection: NetworkConnection) -> None:
        try:
            self._client.list_device_profiles(self._tenant_id(connection))
        except ExternalServiceError as exc:
            raise ProviderValidationError(exc.message) from exc

    def _delete_best_effort(self, dev_eui: str) -> None:
        try:
            self._client.delete_device(dev_eui)
        except ExternalServiceError:
            logger.warning(
                "Failed to delete device %s in ChirpStack; continuing",
                dev_eui,
            )

    def list_gateways(self) -> list[GatewaySnapshot]:
        """Lê gateways do ChirpStack sem acoplar o core ao banco dele.

        O contrato v4.19 de ``GatewayListItem`` traz ``gateway_id`` e
        ``properties`` (não ``id``/``tags``). IDs fora do formato canônico
        LoRaWAN (16 hex minúsculos) são rejeitados.
        """
        items = self._client.list_gateways()
        snapshots: list[GatewaySnapshot] = []
        for item in items:
            gateway_id = _validate_gateway_id(
                getattr(item, "gateway_id", None)
            )
            raw_properties = getattr(item, "properties", {}) or {}
            properties = {
                str(key): str(value)
                for key, value in dict(raw_properties).items()
            }
            snapshots.append(
                GatewaySnapshot(
                    gateway_id=gateway_id,
                    name=str(getattr(item, "name", "") or ""),
                    description=str(getattr(item, "description", "") or ""),
                    properties=properties,
                    last_seen_at=_timestamp(
                        getattr(item, "last_seen_at", None)
                    ),
                )
            )
        return snapshots
