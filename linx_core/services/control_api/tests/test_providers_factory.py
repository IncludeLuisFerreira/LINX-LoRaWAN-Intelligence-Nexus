"""Contrato da interface e factory de adapters southbound (#376)."""

import uuid
from types import SimpleNamespace

import pytest
from linx_shared.models.network_connection import NetworkConnection

from control_api.providers.base import NetworkProviderAdapter
from control_api.providers.factory import get_adapter


def test_adapter_is_abstract() -> None:
    with pytest.raises(TypeError):
        NetworkProviderAdapter()  # type: ignore[abstract]

    class Incomplete(NetworkProviderAdapter):
        pass

    with pytest.raises(TypeError):
        Incomplete()  # type: ignore[abstract]


def _connection(provider_type: str) -> NetworkConnection:
    return NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        app_id=uuid.uuid4(),
        name="Conexão",
        provider_type=provider_type,
        config_encrypted=None,
        ingest_token_hash=b"x" * 32,
        is_default=True,
        status="active",
    )


@pytest.mark.parametrize(
    ("provider_type", "class_name"),
    [
        ("chirpstack", "ChirpStackAdapter"),
        ("ttn", "TtnAdapter"),
        ("everynet", "EverynetAdapter"),
        ("generic_ingest", "GenericIngestAdapter"),
    ],
)
def test_get_adapter(provider_type, class_name) -> None:
    fake = SimpleNamespace()
    adapter = get_adapter(_connection(provider_type), chirpstack_client=fake)

    assert type(adapter).__name__ == class_name


def test_unknown_provider_raises() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        get_adapter(_connection("bogus"))


def test_connection_without_provider_defaults_to_chirpstack() -> None:
    adapter = get_adapter(
        SimpleNamespace(provider_type=None),  # type: ignore[arg-type]
        chirpstack_client=SimpleNamespace(),
    )

    assert type(adapter).__name__ == "ChirpStackAdapter"
