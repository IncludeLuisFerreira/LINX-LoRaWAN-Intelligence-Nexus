"""Adapter do ChirpStack interno, reutilizando ``ChirpStackClient`` (#376)."""

from __future__ import annotations

import logging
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
