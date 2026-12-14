"""Envio das violações de regra ao control_api via ``ReportViolation`` (#419).

O ``telemetry_consumer`` é quem tem a telemetria e as regras do tenant, então
é ele quem detecta a violação. Este módulo fecha o caminho até o alerta:
transforma cada :class:`~telemetry_consumer.rules_engine.RuleViolation` em um
``Violation`` do contrato gRPC e chama o ``ReportViolation`` hospedado pelo
``control_api``, autenticando com ``AGENT_REPORT_TOKEN``.

O envio é **best-effort**: falha de gRPC/rejeição é apenas logada e contada,
nunca derruba a ingestão de telemetria. A idempotência fica garantida pelo
``violation_id`` determinístico (:func:`build_violation_id`): a mesma
violação reenviada aponta para o mesmo ``Alert`` no plano de controle.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from uuid import NAMESPACE_URL, uuid5

import grpc
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc

from telemetry_consumer.config import ConsumerSettings
from telemetry_consumer.rules_engine import RuleViolation

logger = logging.getLogger(__name__)

_NAMESPACE = "linx:rule-violation"


@dataclass
class ViolationReporterStats:
    """Contadores expostos em ``GET /health``.

    Os incrementos ocorrem nas threads de ``asyncio.to_thread``; o lock
    evita corrida em ``+=`` quando duas violações são reportadas em paralelo
    e mantém ``snapshot`` consistente.
    """

    reported: int = 0
    failed: int = 0
    _lock: threading.Lock = field(
        default_factory=threading.Lock,
        init=False,
        repr=False,
        compare=False,
    )

    def record_reported(self) -> None:
        with self._lock:
            self.reported += 1

    def record_failed(self) -> None:
        with self._lock:
            self.failed += 1

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {"reported": self.reported, "failed": self.failed}


def build_violation_id(
    *,
    app_id: str,
    rule_id: str,
    dev_eui: str,
    timestamp: str,
    event_type: str,
) -> str:
    """Deriva um UUIDv5 determinístico para a violação.

    A identidade usada é a mesma chave de deduplicação da telemetria no
    TimescaleDB (``app_id``, ``dev_eui``, ``timestamp``, ``event_type``) mais
    a regra. Assim, reentrega ou retry do mesmo evento reenvia exatamente o
    mesmo ``violation_id`` e o ``control_api`` não duplica o alerta.
    """
    key = (
        f"{_NAMESPACE}:{app_id}:{rule_id}:{dev_eui}:"
        f"{timestamp}:{event_type}"
    )
    return str(uuid5(NAMESPACE_URL, key))


def format_message(violation: RuleViolation) -> str:
    """Mensagem legível persistida no alerta quando o campo está vazio."""
    return (
        f"{violation.sensor_field} {violation.operator} "
        f"{violation.threshold} (valor {violation.value})"
    )


class ViolationReporter:
    """Cliente gRPC de ``ReportViolation`` com token dedicado.

    ``stub`` permite injetar um dublê nos testes; sem ele o canal é criado a
    partir de ``target`` e das credenciais configuradas.
    """

    def __init__(
        self,
        *,
        target: str,
        token: str,
        timeout: float = 5.0,
        allow_insecure: bool = False,
        ca_cert_path: str = "",
        cert_chain_path: str = "",
        private_key_path: str = "",
        stub=None,
    ) -> None:
        self._target = target
        self._token = token
        self._timeout = timeout
        self._channel: grpc.Channel | None = None
        self.stats = ViolationReporterStats()

        if stub is not None:
            self._stub = stub
            return

        self._channel = self._open_channel(
            target=target,
            allow_insecure=allow_insecure,
            ca_cert_path=ca_cert_path,
            cert_chain_path=cert_chain_path,
            private_key_path=private_key_path,
        )
        self._stub = linx_agent_pb2_grpc.AgentBridgeStub(self._channel)

    @staticmethod
    def _open_channel(
        *,
        target: str,
        allow_insecure: bool,
        ca_cert_path: str,
        cert_chain_path: str,
        private_key_path: str,
    ) -> grpc.Channel:
        tls_paths = [ca_cert_path, cert_chain_path, private_key_path]
        if any(tls_paths) and not all(tls_paths):
            raise ValueError(
                "configuração mTLS parcial: configure os três caminhos "
                "do control_api juntos"
            )
        if all(tls_paths):
            credentials = grpc.ssl_channel_credentials(
                root_certificates=_read_file(ca_cert_path),
                certificate_chain=_read_file(cert_chain_path),
                private_key=_read_file(private_key_path),
            )
            return grpc.secure_channel(target, credentials)
        if not allow_insecure:
            raise ValueError(
                "refusing to send AGENT_REPORT_TOKEN over plaintext gRPC; "
                "configure mTLS or set CONTROL_API_GRPC_ALLOW_INSECURE=true"
            )
        return grpc.insecure_channel(target)

    @classmethod
    def from_settings(
        cls, settings: ConsumerSettings
    ) -> "ViolationReporter | None":
        """Cria o reporter quando a configuração está completa.

        Sem ``target`` **e** ``token`` o envio fica desligado (comportamento
        anterior). Sem TLS e sem ``ALLOW_INSECURE`` o reporter também não é
        criado: o token nunca trafega em texto puro por acidente.
        """
        target = settings.control_api_grpc_target
        token = settings.agent_report_token
        if not target or not token:
            # Token sem target é config incompleta e digna de aviso; target
            # sem token é o estado "desligado" padrão (compose/.env.example),
            # então não polui o log de boot.
            if token and not target:
                logger.warning(
                    "ReportViolation desligado: AGENT_REPORT_TOKEN definido "
                    "sem CONTROL_API_GRPC_TARGET."
                )
            return None

        try:
            return cls(
                target=target,
                token=token,
                timeout=settings.control_api_grpc_timeout_seconds,
                allow_insecure=settings.control_api_grpc_allow_insecure,
                ca_cert_path=settings.control_api_grpc_ca_cert_path,
                cert_chain_path=settings.control_api_grpc_cert_chain_path,
                private_key_path=settings.control_api_grpc_private_key_path,
            )
        except ValueError as exc:
            logger.warning("ReportViolation desligado: %s", exc)
            return None
        except OSError as exc:
            logger.warning(
                "ReportViolation desligado: falha ao ler credencial mTLS: %s",
                exc,
            )
            return None

    def report(
        self,
        violation: RuleViolation,
        *,
        violation_id: str,
    ) -> bool:
        """Envia uma violação; ``True`` somente quando o servidor aceita."""
        request = linx_agent_pb2.Violation(  # type: ignore[attr-defined]
            rule_id=violation.rule_id,
            dev_eui=violation.dev_eui,
            message=format_message(violation),
            violation_id=violation_id,
        )
        metadata = (("authorization", f"Bearer {self._token}"),)
        try:
            ack = self._stub.ReportViolation(
                request,
                timeout=self._timeout,
                metadata=metadata,
            )
        except grpc.RpcError as exc:
            self.stats.record_failed()
            logger.warning(
                "ReportViolation falhou para rule_id=%s dev_eui=%s: %s",
                violation.rule_id,
                violation.dev_eui,
                exc,
            )
            return False
        except Exception as exc:  # noqa: BLE001 - nunca derruba ingestão
            # Erro não-RPC do stub (ex.: serialização protobuf) também conta
            # como falha de envio, para ``alerts_report_failed`` não subcontar.
            self.stats.record_failed()
            logger.warning(
                "ReportViolation erro inesperado para rule_id=%s dev_eui=%s: "
                "%s",
                violation.rule_id,
                violation.dev_eui,
                exc,
            )
            return False

        if not ack.ok:
            self.stats.record_failed()
            logger.warning(
                "ReportViolation rejeitado para rule_id=%s dev_eui=%s: %s",
                violation.rule_id,
                violation.dev_eui,
                ack.error or "erro desconhecido",
            )
            return False

        self.stats.record_reported()
        return True

    def close(self) -> None:
        if self._channel is not None:
            self._channel.close()
            self._channel = None


def _read_file(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()
