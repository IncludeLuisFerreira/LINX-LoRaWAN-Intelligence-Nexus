import logging
import os
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

import grpc
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc

logger = logging.getLogger(__name__)

TOKEN_ENV = "GRPC_SERVICE_TOKEN"
CA_CERT_ENV = "GRPC_CA_CERT_PATH"
CLIENT_CERT_ENV = "GRPC_CLIENT_CERT_PATH"
CLIENT_KEY_ENV = "GRPC_CLIENT_KEY_PATH"
RETRY_MAX_ATTEMPTS_ENV = "GRPC_RETRY_MAX_ATTEMPTS"
RETRY_BASE_DELAY_ENV = "GRPC_RETRY_BASE_DELAY_SECONDS"
RETRY_MAX_DELAY_ENV = "GRPC_RETRY_MAX_DELAY_SECONDS"
CIRCUIT_BREAKER_FAILURE_THRESHOLD_ENV = (
    "GRPC_CIRCUIT_BREAKER_FAILURE_THRESHOLD"
)
CIRCUIT_BREAKER_RECOVERY_ENV = "GRPC_CIRCUIT_BREAKER_RECOVERY_SECONDS"

DEFAULT_RETRY_MAX_ATTEMPTS = 3
DEFAULT_RETRY_BASE_DELAY_SECONDS = 0.5
DEFAULT_RETRY_MAX_DELAY_SECONDS = 8.0
DEFAULT_CIRCUIT_BREAKER_FAILURE_THRESHOLD = 5
DEFAULT_CIRCUIT_BREAKER_RECOVERY_SECONDS = 30.0

# Códigos transitórios: vale retentar com backoff. Erros de autenticação,
# permissão, argumento e recurso inexistente são definitivos e falham na
# primeira tentativa.
TRANSIENT_STATUS_CODES = frozenset(
    {
        grpc.StatusCode.UNAVAILABLE,
        grpc.StatusCode.DEADLINE_EXCEEDED,
        grpc.StatusCode.RESOURCE_EXHAUSTED,
        grpc.StatusCode.ABORTED,
    }
)
NON_RETRYABLE_STATUS_CODES = frozenset(
    {
        grpc.StatusCode.UNAUTHENTICATED,
        grpc.StatusCode.PERMISSION_DENIED,
        grpc.StatusCode.INVALID_ARGUMENT,
        grpc.StatusCode.NOT_FOUND,
    }
)


class AgentBootstrapError(RuntimeError):
    """Falha de comunicação com o Linx Core."""


class CircuitBreakerOpenError(AgentBootstrapError):
    """Circuito aberto: chamada recusada sem atingir o Linx Core."""


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning(
            "Valor inválido para %s=%r; usando default %s", name, raw, default
        )
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning(
            "Valor inválido para %s=%r; usando default %s", name, raw, default
        )
        return default


@dataclass(frozen=True)
class RetryPolicy:
    """Tentativas e backoff exponencial com jitter (full jitter)."""

    max_attempts: int
    base_delay_seconds: float
    max_delay_seconds: float

    @classmethod
    def from_env(cls) -> "RetryPolicy":
        return cls(
            max_attempts=max(
                1, _env_int(RETRY_MAX_ATTEMPTS_ENV, DEFAULT_RETRY_MAX_ATTEMPTS)
            ),
            base_delay_seconds=max(
                0.0,
                _env_float(
                    RETRY_BASE_DELAY_ENV, DEFAULT_RETRY_BASE_DELAY_SECONDS
                ),
            ),
            max_delay_seconds=max(
                0.0,
                _env_float(
                    RETRY_MAX_DELAY_ENV, DEFAULT_RETRY_MAX_DELAY_SECONDS
                ),
            ),
        )

    def delay_for_attempt(
        self, attempt: int, rand: Callable[[], float] | None = None
    ) -> float:
        """Delay do retry após a tentativa ``attempt`` (1-based)."""
        exponential = self.base_delay_seconds * (2 ** (attempt - 1))
        capped = min(exponential, self.max_delay_seconds)
        jitter = random.random() if rand is None else rand()
        return capped * jitter


class CircuitBreaker:
    """Circuit breaker thread-safe com estados CLOSED/OPEN/HALF_OPEN."""

    def __init__(
        self,
        failure_threshold: int,
        recovery_timeout_seconds: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._failure_threshold = max(1, failure_threshold)
        self._recovery_timeout = max(0.0, recovery_timeout_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._opened_at: float | None = None
        self._half_open_in_flight = False

    @property
    def state(self) -> CircuitState:
        with self._lock:
            return self._state

    @property
    def failure_count(self) -> int:
        with self._lock:
            return self._failures

    def before_call(self) -> None:
        """Reserva a chamada; em OPEN falha rápido e em HALF_OPEN libera 1."""
        with self._lock:
            if self._state is CircuitState.OPEN:
                now = self._clock()
                opened_at = now if self._opened_at is None else self._opened_at
                elapsed = now - opened_at
                if elapsed >= self._recovery_timeout:
                    self._transition(
                        CircuitState.HALF_OPEN,
                        "recovery timeout expirou; liberando tentativa teste",
                    )
                    self._half_open_in_flight = True
                    return
                remaining = self._recovery_timeout - elapsed
                raise CircuitBreakerOpenError(
                    "Circuit breaker OPEN para o Linx Core; "
                    f"nova tentativa em {remaining:.1f}s"
                )
            if self._state is CircuitState.HALF_OPEN:
                if self._half_open_in_flight:
                    raise CircuitBreakerOpenError(
                        "Circuit breaker HALF_OPEN com tentativa de teste "
                        "em andamento"
                    )
                self._half_open_in_flight = True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._half_open_in_flight = False
            self._opened_at = None
            if self._state is not CircuitState.CLOSED:
                self._transition(
                    CircuitState.CLOSED, "chamada de teste bem-sucedida"
                )

    def record_failure(self, *, count: bool = True) -> None:
        """Registra falha; erros definitivos não contam para o threshold."""
        with self._lock:
            if not count:
                if self._state is CircuitState.HALF_OPEN:
                    # A tentativa de teste falhou: volta a abrir.
                    self._open("falha definitiva durante HALF_OPEN")
                return
            if self._state is CircuitState.HALF_OPEN:
                self._open("falha durante tentativa de teste")
                return
            if self._state is CircuitState.CLOSED:
                self._failures += 1
                if self._failures >= self._failure_threshold:
                    self._open(
                        f"{self._failures} falhas consecutivas "
                        f"(threshold {self._failure_threshold})"
                    )

    def _open(self, reason: str) -> None:
        self._opened_at = self._clock()
        self._half_open_in_flight = False
        if self._state is not CircuitState.OPEN:
            self._transition(CircuitState.OPEN, reason)

    def _transition(self, state: CircuitState, reason: str) -> None:
        previous = self._state
        self._state = state
        if previous is state:
            return
        log = logger.warning if state is CircuitState.OPEN else logger.info
        log(
            "Circuit breaker %s -> %s (%s); failures=%s threshold=%s",
            previous.value,
            state.value,
            reason,
            self._failures,
            self._failure_threshold,
        )


@dataclass(frozen=True)
class TenantRuntimeConfig:
    db_host: str
    db_port: int
    mqtt_topic: str


def _read_tls_file(path: str, label: str) -> bytes:
    """Lê certificado/chave em bytes, falhando com erro explícito."""
    try:
        with open(path, "rb") as handle:
            content = handle.read()
    except OSError as err:
        raise RuntimeError(
            f"Não foi possível ler {label} em {path}: {err}"
        ) from err
    if not content:
        raise RuntimeError(f"Arquivo de {label} vazio: {path}")
    return content


def _build_channel(
    server: str,
    ca_cert_path: str | None,
    client_cert_path: str | None = None,
    client_key_path: str | None = None,
) -> grpc.Channel:
    """Canal mTLS com CA e par cliente; inseguro apenas em dev.

    A presença de apenas parte das credenciais é erro de configuração: o
    servidor exige certificado do cliente, então um canal sem ele falharia
    de qualquer forma. Falhar no startup deixa o problema explícito.
    """
    if not any((ca_cert_path, client_cert_path, client_key_path)):
        logger.warning(
            "Conectando ao Linx Core em %s sem mTLS (canal inseguro). "
            "Configure GRPC_CA_CERT_PATH, GRPC_CLIENT_CERT_PATH e "
            "GRPC_CLIENT_KEY_PATH em produção.",
            server,
        )
        return grpc.insecure_channel(server)
    if not ca_cert_path:
        raise RuntimeError(
            "GRPC_CA_CERT_PATH é obrigatório quando o certificado do "
            "cliente gRPC é configurado."
        )
    if not client_cert_path or not client_key_path:
        raise RuntimeError(
            "mTLS do gRPC exige GRPC_CLIENT_CERT_PATH e "
            "GRPC_CLIENT_KEY_PATH juntos (ou nenhum, apenas em dev)."
        )

    credentials = grpc.ssl_channel_credentials(
        root_certificates=_read_tls_file(ca_cert_path, "CA do gRPC"),
        certificate_chain=_read_tls_file(
            client_cert_path, "certificado do cliente gRPC"
        ),
        private_key=_read_tls_file(client_key_path, "chave do cliente gRPC"),
    )
    logger.info(
        "Canal gRPC mTLS configurado para %s (cert=%s)",
        server,
        client_cert_path,
    )
    return grpc.secure_channel(server, credentials)


class SaasGrpcClient:
    def __init__(
        self,
        server: str,
        timeout: float = 5.0,
        cache_ttl_seconds: float = 60.0,
        service_token: str | None = None,
        ca_cert_path: str | None = None,
        client_cert_path: str | None = None,
        client_key_path: str | None = None,
        retry_max_attempts: int | None = None,
        retry_base_delay_seconds: float | None = None,
        retry_max_delay_seconds: float | None = None,
        circuit_breaker_failure_threshold: int | None = None,
        circuit_breaker_recovery_seconds: float | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._server = server
        self._timeout = timeout
        self._cache_ttl = cache_ttl_seconds
        self._retry = RetryPolicy(
            max_attempts=max(
                1,
                (
                    retry_max_attempts
                    if retry_max_attempts is not None
                    else _env_int(
                        RETRY_MAX_ATTEMPTS_ENV, DEFAULT_RETRY_MAX_ATTEMPTS
                    )
                ),
            ),
            base_delay_seconds=max(
                0.0,
                (
                    retry_base_delay_seconds
                    if retry_base_delay_seconds is not None
                    else _env_float(
                        RETRY_BASE_DELAY_ENV, DEFAULT_RETRY_BASE_DELAY_SECONDS
                    )
                ),
            ),
            max_delay_seconds=max(
                0.0,
                (
                    retry_max_delay_seconds
                    if retry_max_delay_seconds is not None
                    else _env_float(
                        RETRY_MAX_DELAY_ENV, DEFAULT_RETRY_MAX_DELAY_SECONDS
                    )
                ),
            ),
        )
        self._sleep = sleep or time.sleep
        self._circuit_breaker = CircuitBreaker(
            failure_threshold=(
                circuit_breaker_failure_threshold
                if circuit_breaker_failure_threshold is not None
                else _env_int(
                    CIRCUIT_BREAKER_FAILURE_THRESHOLD_ENV,
                    DEFAULT_CIRCUIT_BREAKER_FAILURE_THRESHOLD,
                )
            ),
            recovery_timeout_seconds=(
                circuit_breaker_recovery_seconds
                if circuit_breaker_recovery_seconds is not None
                else _env_float(
                    CIRCUIT_BREAKER_RECOVERY_ENV,
                    DEFAULT_CIRCUIT_BREAKER_RECOVERY_SECONDS,
                )
            ),
            clock=clock or time.monotonic,
        )
        self._service_token = (
            service_token
            if service_token is not None
            else os.environ.get(TOKEN_ENV, "")
        )
        resolved_ca = (
            ca_cert_path
            if ca_cert_path is not None
            else os.environ.get(CA_CERT_ENV, "")
        )
        resolved_client_cert = (
            client_cert_path
            if client_cert_path is not None
            else os.environ.get(CLIENT_CERT_ENV, "")
        )
        resolved_client_key = (
            client_key_path
            if client_key_path is not None
            else os.environ.get(CLIENT_KEY_ENV, "")
        )
        self._metadata: list[tuple[str, str]] = []
        if self._service_token:
            self._metadata.append(
                ("authorization", f"Bearer {self._service_token}")
            )
        else:
            logger.warning(
                "GRPC_SERVICE_TOKEN ausente; chamadas ao Linx Core serão "
                "recusadas com UNAUTHENTICATED."
            )
        self._channel = _build_channel(
            self._server,
            resolved_ca or None,
            resolved_client_cert or None,
            resolved_client_key or None,
        )
        self._stub = linx_agent_pb2_grpc.AgentBridgeStub(self._channel)
        self._cache: dict[str, tuple[TenantRuntimeConfig, float]] = {}

    def _call_with_retry(self, request, app_id: str):
        """Executa GetAppConfig com retry para códigos transitórios."""
        last_attempt = self._retry.max_attempts
        for attempt in range(1, last_attempt + 1):
            try:
                return self._stub.GetAppConfig(
                    request,
                    timeout=self._timeout,
                    metadata=self._metadata,
                )
            except grpc.RpcError as rpc_err:
                code = (
                    rpc_err.code() if hasattr(rpc_err, "code") else "UNKNOWN"
                )
                if (
                    code not in TRANSIENT_STATUS_CODES
                    or attempt >= last_attempt
                ):
                    raise
                delay = self._retry.delay_for_attempt(attempt)
                logger.warning(
                    "gRPC GetAppConfig transitório app_id=%s code=%s "
                    "tentativa=%s/%s; retry em %.3fs",
                    app_id,
                    code,
                    attempt,
                    last_attempt,
                    delay,
                )
                self._sleep(delay)
        raise AssertionError("unreachable")

    def get_app_config(self, app_id: str) -> TenantRuntimeConfig:
        now = time.monotonic()
        cached = self._cache.get(app_id)
        if cached is not None and cached[1] > now:
            return cached[0]

        request = linx_agent_pb2.AppId(  # type: ignore[attr-defined]
            app_id=app_id
        )
        self._circuit_breaker.before_call()
        try:
            response = self._call_with_retry(request, app_id)
        except grpc.RpcError as rpc_err:
            code = rpc_err.code() if hasattr(rpc_err, "code") else "UNKNOWN"
            details = (
                rpc_err.details()
                if hasattr(rpc_err, "details")
                else str(rpc_err)
            )
            # Erros definitivos não devem abrir o circuito; falhas de
            # disponibilidade/timeout contam para o threshold.
            self._circuit_breaker.record_failure(
                count=code in TRANSIENT_STATUS_CODES
            )
            logger.error(
                "Falha gRPC GetAppConfig app_id=%s code=%s details=%s",
                app_id,
                code,
                details,
            )
            raise AgentBootstrapError(
                f"Falha ao obter AppConfig ({code}): {details}"
            ) from rpc_err
        except Exception:
            self._circuit_breaker.record_failure()
            raise
        else:
            self._circuit_breaker.record_success()

        config = TenantRuntimeConfig(
            db_host=response.db_host,
            db_port=response.db_port,
            mqtt_topic=response.mqtt_topic,
        )
        self._cache[app_id] = (config, now + self._cache_ttl)
        return config

    def check_connectivity(self) -> bool:
        try:
            grpc.channel_ready_future(self._channel).result(
                timeout=self._timeout
            )
            return True
        except Exception as err:
            logger.warning(
                "Linx Core inacessível em %s: %s", self._server, err
            )
            return False

    def close(self) -> None:
        self._channel.close()
