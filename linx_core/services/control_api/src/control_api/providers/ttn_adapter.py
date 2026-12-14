"""Adapter TTN (The Things Stack) com HTTP mínimo (#376)."""

from __future__ import annotations

import base64
from typing import Any
from urllib.parse import urlparse

import httpx2
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.schemas.device import DeviceCreate
from linx_shared.schemas.network_connection import validate_provider_base_url

from control_api.providers.base import (
    NetworkProviderAdapter,
    ProviderValidationError,
    connection_config,
)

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
        with httpx2.Client(timeout=self._timeout) as client:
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
            "frequency_plan_id": str(
                config.get("frequency_plan_id") or "AU_915_928_FSB_2"
            ),
            "lorawan_version": str(config.get("lorawan_version") or "1.0.3"),
            "lorawan_phy_version": str(
                config.get("lorawan_phy_version") or "1.0.3-a"
            ),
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
        if response.status_code >= 400:
            raise ProviderValidationError(
                "TTN validation failed with status " f"{response.status_code}"
            )

    @staticmethod
    def _device_id(dev_eui: str) -> str:
        return dev_eui.lower()

    @staticmethod
    def _ids(device_id: str, dev_eui: str, join_eui: str) -> dict[str, str]:
        return {
            "device_id": device_id,
            "dev_eui": dev_eui,
            "join_eui": join_eui,
        }

    def _registry_url(
        self,
        config: dict[str, str],
        registry: str,
        device_id: str,
        *,
        collection: bool = False,
    ) -> str:
        app_id = config["application_id"]
        base = config["base_url"]
        if registry == "identity":
            suffix = "" if collection else f"/{device_id}"
            return f"{base}/api/v3/applications/{app_id}/devices{suffix}"
        return (
            f"{base}/api/v3/{registry}/applications/{app_id}"
            f"/devices/{device_id}"
        )

    def provision_device(
        self,
        device: DeviceCreate,
        app_key: str,
        connection: NetworkConnection,
    ) -> None:
        config = self._config(connection)
        device_id = self._device_id(device.dev_eui)
        ids = self._ids(device_id, device.dev_eui, device.join_eui)
        host = urlparse(config["base_url"]).netloc

        identity = {
            "end_device": {
                "ids": ids,
                "join_server_address": host,
                "network_server_address": host,
                "application_server_address": host,
            },
            "field_mask": {
                "paths": [
                    "join_server_address",
                    "network_server_address",
                    "application_server_address",
                    "ids.dev_eui",
                    "ids.join_eui",
                ]
            },
        }
        join = {
            "end_device": {
                "ids": ids,
                "root_keys": {"app_key": {"key": app_key}},
            },
            "field_mask": {
                "paths": [
                    "ids.device_id",
                    "ids.dev_eui",
                    "ids.join_eui",
                    "root_keys.app_key.key",
                ]
            },
        }
        network = {
            "end_device": {
                "supports_join": True,
                "lorawan_version": config["lorawan_version"],
                "ids": ids,
                "lorawan_phy_version": config["lorawan_phy_version"],
                "frequency_plan_id": config["frequency_plan_id"],
            },
            "field_mask": {
                "paths": [
                    "supports_join",
                    "lorawan_version",
                    "ids.device_id",
                    "ids.dev_eui",
                    "ids.join_eui",
                    "lorawan_phy_version",
                    "frequency_plan_id",
                ]
            },
        }
        application = {
            "end_device": {"ids": ids},
            "field_mask": {
                "paths": [
                    "ids.device_id",
                    "ids.dev_eui",
                    "ids.join_eui",
                ]
            },
        }

        identity_created = False
        try:
            self._call(
                "POST",
                self._registry_url(
                    config, "identity", device_id, collection=True
                ),
                config,
                operation="provision_identity",
                json=identity,
            )
            identity_created = True
            self._call(
                "PUT",
                self._registry_url(config, "js", device_id),
                config,
                operation="provision_join",
                json=join,
            )
            self._call(
                "PUT",
                self._registry_url(config, "ns", device_id),
                config,
                operation="provision_network",
                json=network,
            )
            self._call(
                "PUT",
                self._registry_url(config, "as", device_id),
                config,
                operation="provision_application",
                json=application,
            )
        except ExternalServiceError:
            if identity_created:
                self._delete_registries(config, device_id)
            raise

    def deprovision_device(
        self, dev_eui: str, connection: NetworkConnection
    ) -> None:
        config = self._config(connection)
        self._delete_registries(config, self._device_id(dev_eui))

    def _delete_registries(
        self, config: dict[str, str], device_id: str
    ) -> None:
        for registry in ("as", "ns", "js", "identity"):
            try:
                self._call(
                    "DELETE",
                    self._registry_url(config, registry, device_id),
                    config,
                    operation=f"deprovision_{registry}",
                    ignore_404=True,
                )
            except ExternalServiceError:
                # Rollback e limpeza são best effort: um registry ausente
                # nunca deve impedir a remoção dos demais.
                continue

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
            f"{config['application_id']}/devices/"
            f"{self._device_id(dev_eui)}/down/push",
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

    def configure_ingest(
        self, connection: NetworkConnection, ingest_token: str
    ) -> None:
        from control_api.config import settings

        config = self._config(connection)
        public_base = settings.linx_public_base_url.strip().rstrip("/")
        parsed = urlparse(public_base)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ProviderValidationError(
                "LINX_PUBLIC_BASE_URL must be an absolute http(s) URL"
            )

        connection_id = str(connection.id)
        webhook_id = f"linx-{connection_id}"
        webhook = {
            "ids": {
                "application_ids": {
                    "application_id": config["application_id"]
                },
                "webhook_id": webhook_id,
            },
            "base_url": f"{public_base}/api/v1/ingest/v1/ttn",
            "format": "json",
            "headers": {"Authorization": f"Bearer {ingest_token}"},
            "uplink_message": {"path": f"/{connection_id}"},
            "join_accept": {"path": f"/{connection_id}"},
        }
        self._call(
            "PUT",
            f"{config['base_url']}/api/v3/as/webhooks/"
            f"{config['application_id']}/{webhook_id}",
            config,
            operation="configure_ingest",
            json={
                "webhook": webhook,
                "field_mask": {
                    "paths": [
                        "base_url",
                        "format",
                        "headers",
                        "uplink_message.path",
                        "join_accept.path",
                    ]
                },
            },
        )

    def deprovision_ingest(self, connection: NetworkConnection) -> None:
        config = self._config(connection)
        webhook_id = f"linx-{connection.id}"
        self._call(
            "DELETE",
            f"{config['base_url']}/api/v3/as/webhooks/"
            f"{config['application_id']}/{webhook_id}",
            config,
            operation="deprovision_ingest",
            ignore_404=True,
        )

    def _call(
        self,
        method: str,
        url: str,
        config: dict[str, str],
        *,
        operation: str,
        json: dict[str, Any] | None = None,
        ignore_404: bool = False,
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
        if ignore_404 and response.status_code == 404:
            return
        if response.status_code >= 400:
            raise ExternalServiceError(
                service="ttn",
                operation=operation,
                message=f"status {response.status_code}",
            )
