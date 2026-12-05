from typing import Any
from unittest.mock import MagicMock, patch

import grpc
import pytest
from linx_shared.grpc import linx_agent_pb2

from agent.grpc_client import (
    AgentBootstrapError,
    CircuitBreakerOpenError,
    CircuitState,
    RetryPolicy,
    SaasGrpcClient,
    TenantRuntimeConfig,
)


def _client(stub: MagicMock) -> SaasGrpcClient:
    with (
        patch("agent.grpc_client.grpc.insecure_channel"),
        patch(
            "agent.grpc_client.linx_agent_pb2_grpc.AgentBridgeStub",
            return_value=stub,
        ),
    ):
        return SaasGrpcClient(
            server="localhost:50051", timeout=1.0, cache_ttl_seconds=60.0
        )


def _client_with(stub: MagicMock, **kwargs) -> SaasGrpcClient:
    with (
        patch("agent.grpc_client.grpc.insecure_channel"),
        patch(
            "agent.grpc_client.linx_agent_pb2_grpc.AgentBridgeStub",
            return_value=stub,
        ),
    ):
        return SaasGrpcClient(
            server="localhost:50051",
            timeout=1.0,
            cache_ttl_seconds=0.0,
            **kwargs,
        )


class FakeRpcError(grpc.RpcError):
    """RpcError concreto para os testes (mypy não aceita method-assign)."""

    def __init__(self, code: grpc.StatusCode, details: str = "falha") -> None:
        self._code = code
        self._details = details

    def code(self) -> grpc.StatusCode:
        return self._code

    def details(self) -> str:
        return self._details


def _rpc_error(code: grpc.StatusCode, details: str = "falha") -> FakeRpcError:
    return FakeRpcError(code, details)


def _app_config() -> Any:
    app_config = getattr(linx_agent_pb2, "AppConfig")
    return app_config(
        db_host="postgres-tenant", db_port=5432, mqtt_topic="app/tenant/#"
    )


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_channel_uses_configured_server():
    with (
        patch("agent.grpc_client.grpc.insecure_channel") as channel,
        patch("agent.grpc_client.linx_agent_pb2_grpc.AgentBridgeStub"),
    ):
        SaasGrpcClient("saas:50051", timeout=1.0)

    channel.assert_called_once_with("saas:50051")


def test_close_closes_channel():
    with (
        patch("agent.grpc_client.grpc.insecure_channel") as channel,
        patch("agent.grpc_client.linx_agent_pb2_grpc.AgentBridgeStub"),
    ):
        client = SaasGrpcClient("saas:50051", timeout=1.0)
        client.close()

    channel.return_value.close.assert_called_once_with()


def test_get_app_config_maps_response():
    stub = MagicMock()
    stub.GetAppConfig.return_value = linx_agent_pb2.AppConfig(
        db_host="postgres-tenant", db_port=5432, mqtt_topic="app/tenant1/#"
    )
    client = _client(stub)

    config = client.get_app_config("tenant1")

    assert config == TenantRuntimeConfig(
        "postgres-tenant", 5432, "app/tenant1/#"
    )
    stub.GetAppConfig.assert_called_once()


def test_get_app_config_rpc_error_raises_bootstrap_error():
    stub = MagicMock()
    error = grpc.RpcError()
    error.code = lambda: grpc.StatusCode.NOT_FOUND
    error.details = lambda: "Aplicação não encontrada"
    stub.GetAppConfig.side_effect = error
    client = _client(stub)

    with pytest.raises(AgentBootstrapError) as exc:
        client.get_app_config("missing")

    assert "NOT_FOUND" in str(exc.value)


def test_get_app_config_uses_cache():
    stub = MagicMock()
    stub.GetAppConfig.return_value = linx_agent_pb2.AppConfig(
        db_host="h", db_port=1, mqtt_topic="t"
    )
    client = _client(stub)

    client.get_app_config("tenant1")
    client.get_app_config("tenant1")

    assert stub.GetAppConfig.call_count == 1


def test_get_app_config_refreshes_after_ttl():
    stub = MagicMock()
    stub.GetAppConfig.return_value = linx_agent_pb2.AppConfig(
        db_host="h", db_port=1, mqtt_topic="t"
    )
    client = _client(stub)

    with patch("agent.grpc_client.time.monotonic", side_effect=[0.0, 61.0]):
        client.get_app_config("tenant1")
        client.get_app_config("tenant1")

    assert stub.GetAppConfig.call_count == 2


def test_check_connectivity_true_when_ready():
    future = MagicMock()
    future.result.return_value = None
    with (
        patch("agent.grpc_client.grpc.insecure_channel"),
        patch("agent.grpc_client.linx_agent_pb2_grpc.AgentBridgeStub"),
        patch(
            "agent.grpc_client.grpc.channel_ready_future", return_value=future
        ),
    ):
        client = SaasGrpcClient("localhost:50051", timeout=1.0)
        assert client.check_connectivity() is True


def test_check_connectivity_false_on_timeout():
    future = MagicMock()
    future.result.side_effect = grpc.FutureTimeoutError()
    with (
        patch("agent.grpc_client.grpc.insecure_channel"),
        patch("agent.grpc_client.linx_agent_pb2_grpc.AgentBridgeStub"),
        patch(
            "agent.grpc_client.grpc.channel_ready_future", return_value=future
        ),
    ):
        client = SaasGrpcClient("localhost:50051", timeout=1.0)
        assert client.check_connectivity() is False


def _fake_mtls_files(tmp_path):
    ca = tmp_path / "ca.crt"
    cert = tmp_path / "client.crt"
    key = tmp_path / "client.key"
    ca.write_bytes(b"ca")
    cert.write_bytes(b"cert")
    key.write_bytes(b"key")
    return ca, cert, key


def test_channel_uses_mtls_credentials(tmp_path):
    ca, cert, key = _fake_mtls_files(tmp_path)

    with (
        patch(
            "agent.grpc_client.grpc.ssl_channel_credentials",
            return_value="creds",
        ) as credentials,
        patch("agent.grpc_client.grpc.secure_channel") as secure_channel,
        patch("agent.grpc_client.linx_agent_pb2_grpc.AgentBridgeStub"),
    ):
        SaasGrpcClient(
            "saas:50051",
            ca_cert_path=str(ca),
            client_cert_path=str(cert),
            client_key_path=str(key),
        )

    credentials.assert_called_once_with(
        root_certificates=b"ca",
        certificate_chain=b"cert",
        private_key=b"key",
    )
    secure_channel.assert_called_once_with("saas:50051", "creds")


def test_channel_reads_mtls_paths_from_env(monkeypatch, tmp_path):
    ca, cert, key = _fake_mtls_files(tmp_path)
    monkeypatch.setenv("GRPC_CA_CERT_PATH", str(ca))
    monkeypatch.setenv("GRPC_CLIENT_CERT_PATH", str(cert))
    monkeypatch.setenv("GRPC_CLIENT_KEY_PATH", str(key))

    with (
        patch(
            "agent.grpc_client.grpc.ssl_channel_credentials",
            return_value="creds",
        ) as credentials,
        patch("agent.grpc_client.grpc.secure_channel"),
        patch("agent.grpc_client.linx_agent_pb2_grpc.AgentBridgeStub"),
    ):
        SaasGrpcClient("saas:50051")

    credentials.assert_called_once_with(
        root_certificates=b"ca",
        certificate_chain=b"cert",
        private_key=b"key",
    )


def test_channel_rejects_partial_mtls_config(tmp_path):
    ca, cert, key = _fake_mtls_files(tmp_path)

    with pytest.raises(RuntimeError, match="GRPC_CA_CERT_PATH"):
        SaasGrpcClient(
            "saas:50051",
            client_cert_path=str(cert),
            client_key_path=str(key),
        )

    with pytest.raises(RuntimeError, match="GRPC_CLIENT_CERT_PATH"):
        SaasGrpcClient("saas:50051", ca_cert_path=str(ca))


def test_channel_rejects_unreadable_ca(tmp_path):
    _, cert, key = _fake_mtls_files(tmp_path)

    with pytest.raises(RuntimeError, match="CA do gRPC"):
        SaasGrpcClient(
            "saas:50051",
            ca_cert_path=str(tmp_path / "missing.crt"),
            client_cert_path=str(cert),
            client_key_path=str(key),
        )


def test_get_app_config_retries_transient_errors_then_succeeds():
    stub = MagicMock()
    stub.GetAppConfig.side_effect = [
        _rpc_error(grpc.StatusCode.UNAVAILABLE),
        _rpc_error(grpc.StatusCode.DEADLINE_EXCEEDED),
        _app_config(),
    ]
    sleeps: list[float] = []
    client = _client_with(
        stub,
        retry_max_attempts=3,
        retry_base_delay_seconds=0.5,
        retry_max_delay_seconds=10.0,
        sleep=sleeps.append,
    )

    with patch("agent.grpc_client.random.random", return_value=1.0):
        config = client.get_app_config("tenant1")

    assert config == TenantRuntimeConfig(
        "postgres-tenant", 5432, "app/tenant/#"
    )
    assert stub.GetAppConfig.call_count == 3
    assert sleeps == [0.5, 1.0]
    assert client._circuit_breaker.state is CircuitState.CLOSED


def test_get_app_config_does_not_retry_non_transient_error():
    stub = MagicMock()
    stub.GetAppConfig.side_effect = _rpc_error(
        grpc.StatusCode.NOT_FOUND, "aplicação não encontrada"
    )
    sleeps: list[float] = []
    client = _client_with(
        stub,
        retry_max_attempts=3,
        retry_base_delay_seconds=0.1,
        sleep=sleeps.append,
    )

    with pytest.raises(AgentBootstrapError):
        client.get_app_config("missing")

    assert stub.GetAppConfig.call_count == 1
    assert sleeps == []
    assert client._circuit_breaker.state is CircuitState.CLOSED
    assert client._circuit_breaker.failure_count == 0


def test_get_app_config_raises_after_exhausting_transient_retries():
    stub = MagicMock()
    stub.GetAppConfig.side_effect = _rpc_error(grpc.StatusCode.UNAVAILABLE)
    client = _client_with(
        stub,
        retry_max_attempts=2,
        retry_base_delay_seconds=0.0,
        sleep=lambda _delay: None,
    )

    with pytest.raises(AgentBootstrapError):
        client.get_app_config("tenant1")

    assert stub.GetAppConfig.call_count == 2


def test_circuit_breaker_opens_after_threshold_and_fails_fast():
    stub = MagicMock()
    stub.GetAppConfig.side_effect = _rpc_error(grpc.StatusCode.UNAVAILABLE)
    clock = FakeClock()
    client = _client_with(
        stub,
        retry_max_attempts=1,
        circuit_breaker_failure_threshold=2,
        circuit_breaker_recovery_seconds=10.0,
        clock=clock,
        sleep=lambda _delay: None,
    )

    for _ in range(2):
        with pytest.raises(AgentBootstrapError):
            client.get_app_config("tenant1")

    assert client._circuit_breaker.state is CircuitState.OPEN
    calls_before = stub.GetAppConfig.call_count

    with pytest.raises(CircuitBreakerOpenError):
        client.get_app_config("tenant1")

    assert stub.GetAppConfig.call_count == calls_before


def test_half_open_closes_after_successful_trial():
    stub = MagicMock()
    stub.GetAppConfig.side_effect = _rpc_error(grpc.StatusCode.UNAVAILABLE)
    clock = FakeClock()
    client = _client_with(
        stub,
        retry_max_attempts=1,
        circuit_breaker_failure_threshold=1,
        circuit_breaker_recovery_seconds=10.0,
        clock=clock,
        sleep=lambda _delay: None,
    )

    with pytest.raises(AgentBootstrapError):
        client.get_app_config("tenant1")
    assert client._circuit_breaker.state is CircuitState.OPEN

    clock.advance(10.0)
    stub.GetAppConfig.side_effect = None
    stub.GetAppConfig.return_value = _app_config()

    config = client.get_app_config("tenant1")

    assert config.db_host == "postgres-tenant"
    assert client._circuit_breaker.state is CircuitState.CLOSED
    assert client._circuit_breaker.failure_count == 0


def test_half_open_failure_reopens_circuit():
    stub = MagicMock()
    stub.GetAppConfig.side_effect = _rpc_error(grpc.StatusCode.UNAVAILABLE)
    clock = FakeClock()
    client = _client_with(
        stub,
        retry_max_attempts=1,
        circuit_breaker_failure_threshold=1,
        circuit_breaker_recovery_seconds=10.0,
        clock=clock,
        sleep=lambda _delay: None,
    )

    with pytest.raises(AgentBootstrapError):
        client.get_app_config("tenant1")

    clock.advance(10.0)
    with pytest.raises(AgentBootstrapError):
        client.get_app_config("tenant1")

    assert client._circuit_breaker.state is CircuitState.OPEN
    calls_before = stub.GetAppConfig.call_count
    with pytest.raises(CircuitBreakerOpenError):
        client.get_app_config("tenant1")
    assert stub.GetAppConfig.call_count == calls_before


def test_retry_policy_reads_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GRPC_RETRY_MAX_ATTEMPTS", "4")
    monkeypatch.setenv("GRPC_RETRY_BASE_DELAY_SECONDS", "0.25")
    monkeypatch.setenv("GRPC_RETRY_MAX_DELAY_SECONDS", "2.5")

    policy = RetryPolicy.from_env()

    assert policy.max_attempts == 4
    assert policy.base_delay_seconds == 0.25
    assert policy.max_delay_seconds == 2.5
    assert policy.delay_for_attempt(1, rand=lambda: 1.0) == 0.25
    assert policy.delay_for_attempt(2, rand=lambda: 1.0) == 0.5
    assert policy.delay_for_attempt(4, rand=lambda: 1.0) == 2.0


def test_retry_policy_clamps_delay_to_max(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GRPC_RETRY_MAX_ATTEMPTS", "10")
    monkeypatch.setenv("GRPC_RETRY_BASE_DELAY_SECONDS", "1")
    monkeypatch.setenv("GRPC_RETRY_MAX_DELAY_SECONDS", "3")

    policy = RetryPolicy.from_env()

    assert policy.delay_for_attempt(5, rand=lambda: 1.0) == 3.0
