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


def test_create_device_propagates_token_and_device(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    monkeypatch.setattr(api, "DeviceServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)
    device = api.Device(dev_eui="1122334455667788", name="sensor-01")

    client.create_device(device)

    fake_stub.Create.assert_called_once()
    args, kwargs = fake_stub.Create.call_args
    assert args[0].device.dev_eui == "1122334455667788"
    assert kwargs["metadata"] == [("authorization", "Bearer tok")]


def test_create_device_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.Create.side_effect = _FakeRpcError()
    monkeypatch.setattr(api, "DeviceServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.create_device(api.Device(dev_eui="1122334455667788"))

    error = exc_info.value
    assert error.service == "chirpstack"
    assert error.operation == "create_device"
    assert error.message == "grpc down"
    assert isinstance(error.original_error, grpc.RpcError)


def test_delete_device_propagates_dev_eui_and_token(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    monkeypatch.setattr(api, "DeviceServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    client.delete_device("1122334455667788")

    fake_stub.Delete.assert_called_once()
    args, kwargs = fake_stub.Delete.call_args
    assert args[0].dev_eui == "1122334455667788"
    assert kwargs["metadata"] == [("authorization", "Bearer tok")]


def test_delete_device_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.Delete.side_effect = _FakeRpcError()
    monkeypatch.setattr(api, "DeviceServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.delete_device("1122334455667788")

    error = exc_info.value
    assert error.service == "chirpstack"
    assert error.operation == "delete_device"
    assert error.message == "grpc down"
    assert isinstance(error.original_error, grpc.RpcError)


def test_create_device_keys_propagates_dev_eui_app_key_and_token(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    monkeypatch.setattr(api, "DeviceServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    client.create_device_keys(
        "1122334455667788", "00112233445566778899aabbccddeeff"
    )

    fake_stub.CreateKeys.assert_called_once()
    args, kwargs = fake_stub.CreateKeys.call_args
    assert args[0].device_keys.dev_eui == "1122334455667788"
    assert args[0].device_keys.nwk_key == "00112233445566778899aabbccddeeff"
    assert args[0].device_keys.app_key == "00112233445566778899aabbccddeeff"
    assert kwargs["metadata"] == [("authorization", "Bearer tok")]


def test_create_device_keys_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.CreateKeys.side_effect = _FakeRpcError()
    monkeypatch.setattr(api, "DeviceServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.create_device_keys(
            "1122334455667788", "00112233445566778899aabbccddeeff"
        )

    error = exc_info.value
    assert error.service == "chirpstack"
    assert error.operation == "create_device_keys"
    assert error.message == "grpc down"
    assert isinstance(error.original_error, grpc.RpcError)


def test_create_tenant_propagates_name_and_token(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.Create.return_value = api.CreateTenantResponse(id="tenant-1")
    monkeypatch.setattr(api, "TenantServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    created = client.create_tenant("Tenant A", "desc")

    assert created == "tenant-1"
    fake_stub.Create.assert_called_once()
    args, kwargs = fake_stub.Create.call_args
    assert args[0].tenant.name == "Tenant A"
    assert args[0].tenant.description == "desc"
    assert kwargs["metadata"] == [("authorization", "Bearer tok")]


def test_create_tenant_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.Create.side_effect = _FakeRpcError()
    monkeypatch.setattr(api, "TenantServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.create_tenant("Tenant A", "desc")

    error = exc_info.value
    assert error.service == "chirpstack"
    assert error.operation == "create_tenant"
    assert error.message == "grpc down"


def test_update_tenant_propagates_fields_and_token(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    monkeypatch.setattr(api, "TenantServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    client.update_tenant("tenant-1", "Tenant Novo", "desc")

    fake_stub.Update.assert_called_once()
    args, kwargs = fake_stub.Update.call_args
    assert args[0].tenant.id == "tenant-1"
    assert args[0].tenant.name == "Tenant Novo"
    assert args[0].tenant.description == "desc"
    assert kwargs["metadata"] == [("authorization", "Bearer tok")]


def test_update_tenant_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.Update.side_effect = _FakeRpcError()
    monkeypatch.setattr(api, "TenantServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.update_tenant("tenant-1", "Tenant Novo", "desc")

    error = exc_info.value
    assert error.service == "chirpstack"
    assert error.operation == "update_tenant"
    assert error.message == "grpc down"


def test_delete_tenant_propagates_id_and_token(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    monkeypatch.setattr(api, "TenantServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    client.delete_tenant("tenant-1")

    fake_stub.Delete.assert_called_once()
    args, kwargs = fake_stub.Delete.call_args
    assert args[0].id == "tenant-1"
    assert kwargs["metadata"] == [("authorization", "Bearer tok")]


def test_delete_tenant_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.Delete.side_effect = _FakeRpcError()
    monkeypatch.setattr(api, "TenantServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.delete_tenant("tenant-1")

    error = exc_info.value
    assert error.service == "chirpstack"
    assert error.operation == "delete_tenant"
    assert error.message == "grpc down"


def test_enqueue_builds_queue_item_and_token(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    monkeypatch.setattr(api, "DeviceServiceStub", lambda channel: fake_stub)
    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    client.enqueue("1122334455667788", b"\x01\x02", 10, True)

    args, kwargs = fake_stub.Enqueue.call_args
    item = args[0].queue_item
    assert item.dev_eui == "1122334455667788"
    assert item.data == b"\x01\x02"
    assert item.f_port == 10
    assert item.confirmed is True
    assert kwargs["metadata"] == [("authorization", "Bearer tok")]
    assert kwargs["timeout"] == 10.0


def test_enqueue_wraps_rpc_error(monkeypatch):
    fake_channel = MagicMock()
    fake_stub = MagicMock()
    fake_stub.Enqueue.side_effect = _FakeRpcError()
    monkeypatch.setattr(api, "DeviceServiceStub", lambda channel: fake_stub)

    client = ChirpStackClient("localhost:8080", "tok", channel=fake_channel)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.enqueue("1122334455667788", b"\x01", 1, False)

    error = exc_info.value
    assert error.service == "chirpstack"
    assert error.operation == "enqueue"
    assert error.message == "grpc down"
    assert isinstance(error.original_error, grpc.RpcError)
