"""Adapter de ingestão genérica: sem provision/downlink (#376)."""

from __future__ import annotations

from linx_shared.models.network_connection import NetworkConnection
from linx_shared.schemas.device import DeviceCreate

from control_api.providers.base import (
    NetworkProviderAdapter,
    ProviderUnsupportedOperation,
    connection_config,
)


class GenericIngestAdapter(NetworkProviderAdapter):
    """Só recebe uplinks por ingestão HTTP; configuração livre/minimal."""

    def validate_connection(self, connection: NetworkConnection) -> None:
        # Config mínima é livre; o contrato de ingestão é local.
        connection_config(connection)

    def provision_device(
        self,
        device: DeviceCreate,
        app_key: str,
        connection: NetworkConnection,
    ) -> None:
        raise ProviderUnsupportedOperation(
            "generic_ingest does not support device provisioning"
        )

    def deprovision_device(
        self, dev_eui: str, connection: NetworkConnection
    ) -> None:
        raise ProviderUnsupportedOperation(
            "generic_ingest does not support device deprovisioning"
        )

    def send_downlink(
        self,
        dev_eui: str,
        data: bytes,
        f_port: int,
        confirmed: bool,
        connection: NetworkConnection,
    ) -> None:
        raise ProviderUnsupportedOperation(
            "generic_ingest does not support downlinks"
        )
