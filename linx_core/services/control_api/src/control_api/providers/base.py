"""Contrato southbound independente de provedor (#376)."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from linx_shared.models.network_connection import NetworkConnection
from linx_shared.schemas.device import DeviceCreate
from linx_shared.security.secrets import (
    decrypt_secret,
    load_secret_encryption_key,
)


class ProviderError(Exception):
    """Erro de configuração/operação do provedor southbound."""


class DeviceProfileNotFound(ProviderError):
    """O device profile não existe no tenant do provedor."""


class ProviderValidationError(ProviderError):
    """Falha ao validar a conexão/configuração com o provedor."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class ProviderUnsupportedOperation(ProviderError):
    """O provedor não implementa a operação solicitada."""


class NetworkProviderAdapter(ABC):
    """Interface única para provisionar, remover e enviar downlink."""

    @abstractmethod
    def provision_device(
        self,
        device: DeviceCreate,
        app_key: str,
        connection: NetworkConnection,
    ) -> None:
        """Cria o device no provedor e grava as chaves."""

    @abstractmethod
    def deprovision_device(
        self, dev_eui: str, connection: NetworkConnection
    ) -> None:
        """Remove o device do provedor."""

    @abstractmethod
    def send_downlink(
        self,
        dev_eui: str,
        data: bytes,
        f_port: int,
        confirmed: bool,
        connection: NetworkConnection,
    ) -> None:
        """Enfileira um downlink no provedor."""

    @abstractmethod
    def validate_connection(self, connection: NetworkConnection) -> None:
        """Valida a configuração contra o provedor, falhando claramente."""

    def configure_ingest(
        self, connection: NetworkConnection, ingest_token: str
    ) -> None:
        """Registra o callback de ingestão, se o provedor suportar."""
        return None

    def deprovision_ingest(self, connection: NetworkConnection) -> None:
        """Remove o callback de ingestão, se existir."""
        return None


def connection_config(connection: Any) -> dict[str, Any]:
    """Descriptografa ``config_encrypted`` só em memória.

    ``None``/vazio significa conexão sem configuração (ChirpStack interno).
    """
    if connection is None:
        return {}
    blob = getattr(connection, "config_encrypted", None)
    if not blob:
        return {}
    if isinstance(blob, (bytes, bytearray, memoryview)):
        text = bytes(blob).decode("utf-8")
    else:
        text = str(blob)

    from control_api.config import settings

    key = load_secret_encryption_key(settings.linx_encryption_key)
    return json.loads(decrypt_secret(text, key))
