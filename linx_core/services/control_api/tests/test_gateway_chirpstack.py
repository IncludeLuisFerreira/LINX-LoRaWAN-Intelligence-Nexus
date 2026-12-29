"""Contrato ChirpStack 4.19 para gateways (#459)."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import grpc
import pytest
from chirpstack_api import api
from linx_shared.core.exceptions import ExternalServiceError

from control_api.chirpstack import ChirpStackClient
from control_api.providers.base import ProviderValidationError
from control_api.providers.chirpstack_adapter import ChirpStackAdapter
from tests.fakes import FakeChirpStackClient


class _FakeRpcError(grpc.RpcError):
    def details(self) -> str:
        return "grpc down"


def _item(
    gateway_id: str = "0123456789abcdef",
    *,
    name: str = "gw-1",
    properties: dict[str, str] | None = None,
    last_seen_at: datetime | None = None,
) -> api.GatewayListItem:
    item = api.GatewayListItem(
        gateway_id=gateway_id,
        name=name,
        tenant_id="ops",
        properties=properties or {},
    )
    if last_seen_at is not None:
        item.last_seen_at.FromDatetime(last_seen_at)
    return item


def test_list_gateways_uses_gateway_id_properties_and_token(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    item = _item(
        properties={"region": "AU915", "frequency": "915MHz"},
    )
    fake_stub.List.side_effect = [
        api.ListGatewaysResponse(result=[item], total_count=2),
        api.ListGatewaysResponse(
            result=[item, _item("fedcba9876543210", name="gw-2")],
            total_count=2,
        ),
    ]
    monkeypatch.setattr(api, "GatewayServiceStub", lambda channel: fake_stub)
    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    gateways = client.list_gateways()

    assert fake_stub.List.call_count == 2
    first_args, first_kwargs = fake_stub.List.call_args_list[0]
    assert first_args[0].limit == 1
    assert first_kwargs["metadata"] == [("authorization", "Bearer tok")]
    second_args, _ = fake_stub.List.call_args_list[1]
    assert second_args[0].limit == 2
    assert [item.gateway_id for item in gateways] == [
        "0123456789abcdef",
        "fedcba9876543210",
    ]
    assert gateways[0].properties["region"] == "AU915"
    assert not hasattr(gateways[0], "id")
    assert not hasattr(gateways[0], "tags")


def test_list_gateways_empty_returns_empty_and_tenant_filter(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.List.return_value = api.ListGatewaysResponse(
        result=[], total_count=0
    )
    monkeypatch.setattr(api, "GatewayServiceStub", lambda channel: fake_stub)
    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    assert client.list_gateways("tenant-a") == []
    assert fake_stub.List.call_count == 1
    args, _kwargs = fake_stub.List.call_args
    assert args[0].tenant_id == "tenant-a"


def test_list_gateways_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.List.side_effect = _FakeRpcError()
    monkeypatch.setattr(api, "GatewayServiceStub", lambda channel: fake_stub)
    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.list_gateways()
    assert exc_info.value.operation == "list_gateways"
    assert exc_info.value.message == "grpc down"


def test_adapter_maps_real_contract_gateway_id_and_properties():
    fake = FakeChirpStackClient()
    seen = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
    fake.gateways = [
        _item(
            "0123456789abcdef",
            name="Centro",
            properties={"region": "AU915", "frequency": "915MHz"},
            last_seen_at=seen,
        )
    ]

    snapshots = ChirpStackAdapter(fake).list_gateways()

    assert len(snapshots) == 1
    snapshot = snapshots[0]
    assert snapshot.gateway_id == "0123456789abcdef"
    assert snapshot.name == "Centro"
    assert snapshot.properties == {
        "region": "AU915",
        "frequency": "915MHz",
    }
    assert snapshot.last_seen_at == seen


def test_adapter_never_seen_timestamp_zero_is_none():
    fake = FakeChirpStackClient()
    fake.gateways = [_item("0123456789abcdef")]
    snapshot = ChirpStackAdapter(fake).list_gateways()[0]
    assert snapshot.last_seen_at is None


@pytest.mark.parametrize(
    "gateway_id",
    [
        "0123456789ABCDEF",
        "0123456789abcde",
        "0123456789abcdef0",
        "zzzzzzzzzzzzzzzz",
    ],
)
def test_adapter_rejects_invalid_gateway_id(gateway_id):
    fake = FakeChirpStackClient()
    fake.gateways = [_item(gateway_id)]
    with pytest.raises(ProviderValidationError):
        ChirpStackAdapter(fake).list_gateways()
