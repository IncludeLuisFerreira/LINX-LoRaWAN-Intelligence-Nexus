"""Adapter TTN (The Things Stack) com HTTP mínimo (#376)."""

from __future__ import annotations

import base64
from typing import Any

import httpx2
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.schemas.device import DeviceCreate
from linx_shared.schemas.network_connection import validate_provider_base_url

from control_api.providers.base import (
    NetworkProviderAdapter,
    ProviderPermanentError,
    ProviderValidationError,
    connection_config,
)
from control_api.providers.egress import safe_client

DEFAULT_TIMEOUT_SECONDS = 10.0


class TtnAdapter(NetworkProviderAdapter):
    """TTN v3: valida a conexão e faz provision/downlink mínimos."""

    def __init__(
        self,
        client: httpx2.Client | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._client = client
        self._timeout = timeout

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> httpx2.Response:
        if self._client is not None:
            return self._client.request(
                method, url, headers=headers, json=json
            )
        with safe_client(timeout=self._timeout) as client:
            return client.request(method, url, headers=headers, json=json)

    @staticmethod
    def _config(connection: NetworkConnection) -> dict[str, Any]:
        config = connection_config(connection)
        base_url = str(config.get("base_url") or "").strip().rstrip("/")
        api_key = str(config.get("api_key") or "").strip()
        application_id = str(config.get("application_id") or "").strip()
        if not base_url or not api_key or not application_id:
            raise ProviderValidationError(
                "TTN connection config requires base_url, api_key and "
                "application_id"
            )
        try:
            safe_base_url = validate_provider_base_url(base_url).rstrip("/")
        except ValueError as exc:
            raise ProviderValidationError(
                f"TTN connection config has an invalid base_url: {exc}"
            ) from exc
        return {
            "base_url": safe_base_url,
            "api_key": api_key,
            "application_id": application_id,
        }

    def validate_connection(self, connection: NetworkConnection) -> None:
        config = self._config(connection)
        try:
            response = self._request(
                "GET",
                f"{config['base_url']}/api/v3/applications/"
                f"{config['application_id']}",
                headers={"Authorization": f"Bearer {config['api_key']}"},
            )
        except httpx2.HTTPError as exc:
            raise ProviderValidationError(
                f"TTN request failed: {type(exc).__name__}"
            ) from exc
        if response.status_code >= 300:
            raise ProviderValidationError(
                "TTN validation failed with status " f"{response.status_code}"
            )

    def provision_device(
        self,
        device: DeviceCreate,
        app_key: str,
        connection: NetworkConnection,
    ) -> None:
        config = self._config(connection)
        self._call(
            "POST",
            f"{config['base_url']}/api/v3/applications/"
            f"{config['application_id']}/devices",
            config,
            operation="provision_device",
            json={
                "end_device": {
                    "ids": {
                        "dev_eui": device.dev_eui,
                        "join_eui": device.join_eui,
                    }
                }
            },
        )

    def deprovision_device(
        self, dev_eui: str, connection: NetworkConnection
    ) -> None:
        config = self._config(connection)
        self._call(
            "DELETE",
            f"{config['base_url']}/api/v3/applications/"
            f"{config['application_id']}/devices/{dev_eui}",
            config,
            operation="deprovision_device",
        )

    def send_downlink(
        self,
        dev_eui: str,
        data: bytes,
        f_port: int,
        confirmed: bool,
        connection: NetworkConnection,
    ) -> None:
        config = self._config(connection)
        payload = base64.b64encode(data).decode("ascii")
        self._call(
            "POST",
            f"{config['base_url']}/api/v3/as/applications/"
            f"{config['application_id']}/devices/{dev_eui}/down/push",
            config,
            operation="send_downlink",
            json={
                "downlinks": [
                    {
                        "frm_payload": payload,
                        "f_port": f_port,
                        "confirmed": confirmed,
                    }
                ]
            },
        )

    def _call(
        self,
        method: str,
        url: str,
        config: dict[str, str],
        *,
        operation: str,
        json: dict[str, Any] | None = None,
    ) -> None:
        try:
            response = self._request(
                method,
                url,
                headers={"Authorization": f"Bearer {config['api_key']}"},
                json=json,
            )
        except httpx2.HTTPError as exc:
            raise ExternalServiceError(
                service="ttn",
                operation=operation,
                message=type(exc).__name__,
                original_error=exc,
            ) from exc
        if response.status_code >= 300:
            if response.status_code >= 500 or response.status_code in {
                408,
                429,
            }:
                raise ExternalServiceError(
                    service="ttn",
                    operation=operation,
                    message=f"status {response.status_code}",
                )
            raise ProviderPermanentError(
                f"TTN {operation} rejected with status "
                f"{response.status_code}"
            )
