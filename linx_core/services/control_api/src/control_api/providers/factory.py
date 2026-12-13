"""Factory de adapters por ``provider_type`` (#376)."""

from __future__ import annotations

from typing import Any

from linx_shared.models.network_connection import NetworkConnection

from control_api.providers.base import NetworkProviderAdapter
from control_api.providers.chirpstack_adapter import ChirpStackAdapter
from control_api.providers.everynet_adapter import EverynetAdapter
from control_api.providers.generic_ingest_adapter import GenericIngestAdapter
from control_api.providers.ttn_adapter import TtnAdapter

ADAPTERS: dict[str, type[NetworkProviderAdapter]] = {
    "chirpstack": ChirpStackAdapter,
    "ttn": TtnAdapter,
    "everynet": EverynetAdapter,
    "generic_ingest": GenericIngestAdapter,
}


def get_adapter(
    connection: NetworkConnection | None,
    *,
    chirpstack_client: Any = None,
) -> NetworkProviderAdapter:
    """Resolve o adapter pelo tipo da conexão.

    Sem conexão (apps legadas) assume ChirpStack. Tipo desconhecido levanta
    ``ValueError`` com mensagem de configuração.
    """
    provider_type = getattr(connection, "provider_type", None) or "chirpstack"
    adapter_class = ADAPTERS.get(provider_type)
    if adapter_class is None:
        raise ValueError(
            f"unsupported network provider_type: {provider_type!r}"
        )

    if provider_type == "chirpstack":
        if chirpstack_client is None:
            from control_api.dependencies import get_chirpstack_client

            chirpstack_client = get_chirpstack_client()
        return ChirpStackAdapter(chirpstack_client)
    return adapter_class()
