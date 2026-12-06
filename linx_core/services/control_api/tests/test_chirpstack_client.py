from unittest.mock import MagicMock

import grpc
import pytest
from chirpstack_api import api
from linx_shared.core.exceptions import ExternalServiceError

from control_api.chirpstack import ChirpStackClient


class _FakeRpcError(grpc.RpcError):
    def details(self) -> str:
        return "grpc down"


def test_list_device_profiles_sends_tenant_id_and_returns_items(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.List.side_effect = [
        api.ListDeviceProfilesResponse(
            result=[api.DeviceProfileListItem(id="p1", name="profile-1")],
            total_count=2,
        ),
        api.ListDeviceProfilesResponse(
            result=[
                api.DeviceProfileListItem(id="p1", name="profile-1"),
                api.DeviceProfileListItem(id="p2", name="profile-2"),
            ],
            total_count=2,
        ),
    ]
    monkeypatch.setattr(
        api, "DeviceProfileServiceStub", lambda channel: fake_stub
    )

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    profiles = client.list_device_profiles("tenant-abc")

    assert fake_stub.List.call_count == 2
    first_call_args, first_call_kwargs = fake_stub.List.call_args_list[0]
    assert first_call_args[0].tenant_id == "tenant-abc"
    assert first_call_args[0].limit == 1
    assert first_call_kwargs["metadata"] == [("authorization", "Bearer tok")]
    assert [p.id for p in profiles] == ["p1", "p2"]


def test_list_device_profiles_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.List.side_effect = _FakeRpcError()
    monkeypatch.setattr(
        api, "DeviceProfileServiceStub", lambda channel: fake_stub
    )

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.list_device_profiles("tenant-abc")

    error = exc_info.value
    assert error.service == "chirpstack"
    assert error.operation == "list_device_profiles"
    assert error.message == "grpc down"
    assert isinstance(error.original_error, grpc.RpcError)


def test_close_closes_channel():
    fake_channel = MagicMock()

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)
    client.close()

    fake_channel.close.assert_called_once()


def test_tls_enabled_uses_secure_channel(monkeypatch):
    monkeypatch.setattr(grpc, "secure_channel", MagicMock())
    monkeypatch.setattr(grpc, "ssl_channel_credentials", MagicMock())

    ChirpStackClient("localhost:8080", "tok", use_tls=True)

    grpc.secure_channel.assert_called_once()
    grpc.ssl_channel_credentials.assert_called_once()


def test_tls_with_ca_cert_reads_file(tmp_path, monkeypatch):
    ca_cert = tmp_path / "ca.pem"
    ca_cert.write_bytes(b"test-ca")
    monkeypatch.setattr(grpc, "secure_channel", MagicMock())
    credentials = MagicMock()
    monkeypatch.setattr(
        grpc, "ssl_channel_credentials", MagicMock(return_value=credentials)
    )

    ChirpStackClient(
        "localhost:8080",
        "tok",
        use_tls=True,
        ca_cert=str(ca_cert),
    )

    grpc.ssl_channel_credentials.assert_called_once_with(
        root_certificates=b"test-ca"
    )
