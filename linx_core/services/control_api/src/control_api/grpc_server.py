"""Servidor gRPC do control_api: ReportViolation (#336).

Hospeda apenas `ReportViolation`; os demais RPCs do contrato
(`GetAppConfig`, `IngestTelemetry`, `SyncRule`) respondem UNIMPLEMENTED.
Autenticação por token dedicado `AGENT_REPORT_TOKEN` no metadado
``authorization: Bearer <token>``, em tempo constante e com falha fechada.
"""

import logging
import re
import secrets
from collections.abc import Iterable
from concurrent import futures
from uuid import UUID

import grpc
from linx_shared.app_service_token import app_service_token_matches
from linx_shared.core.config import require_secret
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from control_api.config import ControleSettings, settings
from control_api.models import Alert, Rule
from control_api.notifications_client import ApplicationNotifier

logger = logging.getLogger(__name__)

MIN_AGENT_TOKEN_LENGTH = 32
MAX_MESSAGE_LENGTH = 4096
DEV_EUI_RE = re.compile(r"^[0-9A-Fa-f]{16}$")
UNIMPLEMENTED_DETAILS = "not implemented by control_api"


def _extract_bearer_token(
    invocation_metadata: Iterable[tuple[str, str]] | None,
) -> str | None:
    """Retorna o token do metadado ``authorization: Bearer <token>``."""
    prefix = "Bearer "
    for key, value in invocation_metadata or ():
        if key.lower() == "authorization" and value.startswith(prefix):
            prefix_len = len(prefix)
            return value[prefix_len:].strip()
    return None


def _authorize(context, expected_token: str) -> None:
    """Valida o token da chamada; falha fechada com UNAUTHENTICATED."""
    provided = _extract_bearer_token(context.invocation_metadata()) or ""
    if not expected_token or not secrets.compare_digest(
        provided.encode("utf-8"), expected_token.encode("utf-8")
    ):
        logger.error("Chamada gRPC recusada: token inválido ou ausente.")
        context.abort(grpc.StatusCode.UNAUTHENTICATED, "Not authorized")


def validate_app_service_token(app_id: str, provided_token: str) -> bool:
    """Valida a credencial interna da aplicação contra o ``app_id``.

    Deriva o token esperado de ``APP_SERVICE_TOKEN_PEPPER`` e compara em
    tempo constante. Uma credencial da aplicação A nunca valida a aplicação
    B, pois o ``app_id`` entra na mensagem do HMAC.
    """
    pepper = (settings.app_service_token_pepper or "").strip()
    return app_service_token_matches(provided_token, app_id, pepper)


def ensure_agent_report_token(app_settings: ControleSettings) -> None:
    """Rejeita o startup quando o token do RPC está ausente, fraco ou repetido.

    Obrigatório quando GRPC_ENABLED=true: o processo falha rápido em vez de
    subir exposto. O valor também não pode coincidir com os outros tokens do
    sistema (SERVICE_TOKEN, PROVISIONER_SERVICE_TOKEN,
    TENANT_AGENT_SERVICE_TOKEN e APP_SERVICE_TOKEN_PEPPER).
    """
    if not app_settings.grpc_enabled:
        return

    try:
        token = require_secret(
            "AGENT_REPORT_TOKEN",
            app_settings.agent_report_token,
            min_length=MIN_AGENT_TOKEN_LENGTH,
        )
    except ValueError as err:
        raise RuntimeError(str(err)) from err

    others = {
        "SERVICE_TOKEN": app_settings.service_token,
        "PROVISIONER_SERVICE_TOKEN": app_settings.provisioner_service_token,
        "TENANT_AGENT_SERVICE_TOKEN": (
            app_settings.tenant_agent_service_token
        ),
        "APP_SERVICE_TOKEN_PEPPER": app_settings.app_service_token_pepper,
    }
    for name, value in others.items():
        cleaned = (value or "").strip()
        if cleaned and secrets.compare_digest(
            token.encode("utf-8"), cleaned.encode("utf-8")
        ):
            raise RuntimeError(f"AGENT_REPORT_TOKEN must differ from {name}.")


def _read_tls_file(path: str, label: str) -> bytes:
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


def _build_server_credentials(
    ca_cert_path: str,
    cert_chain_path: str,
    private_key_path: str,
) -> grpc.ServerCredentials:
    """mTLS do servidor: os três arquivos são obrigatórios juntos."""
    paths = {
        "GRPC_CA_CERT_PATH": ca_cert_path,
        "GRPC_CERT_CHAIN_PATH": cert_chain_path,
        "GRPC_PRIVATE_KEY_PATH": private_key_path,
    }
    missing = sorted(name for name, value in paths.items() if not value)
    if missing and missing != sorted(paths):
        raise RuntimeError(
            "Configuração mTLS parcial: configure juntos e preenchidos "
            + ", ".join(missing)
        )
    if not missing:
        return grpc.ssl_server_credentials(
            [
                (
                    _read_tls_file(private_key_path, "chave privada"),
                    _read_tls_file(cert_chain_path, "certificado"),
                )
            ],
            root_certificates=_read_tls_file(ca_cert_path, "CA"),
            require_client_auth=True,
        )
    return grpc.local_server_credentials()


class ControlAgentServicer(linx_agent_pb2_grpc.AgentBridgeServicer):
    """Implementa ReportViolation; demais RPCs do contrato: UNIMPLEMENTED."""

    def __init__(
        self,
        session_factory,
        notifier: ApplicationNotifier | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._notifier = notifier
        self._expected_token = (settings.agent_report_token or "").strip()

    def _unimplemented(self, context) -> None:
        context.abort(grpc.StatusCode.UNIMPLEMENTED, UNIMPLEMENTED_DETAILS)

    def _notify_and_mark(self, session, alert, rule, message: str) -> None:
        """Notifica o alerta e marca ``notified`` quando houver entrega.

        Best-effort: qualquer falha é logada e não propaga para o RPC.
        """
        if self._notifier is None or rule.action_type not in {
            "telegram",
            "email",
        }:
            return

        try:
            contacts = rule.notification_contacts
            email_to = [
                contact.value
                for contact in contacts
                if contact.channel == "email"
            ]
            telegram_chat_ids = [
                contact.value
                for contact in contacts
                if contact.channel == "telegram"
            ]
            delivered = self._notifier.notify_application(
                application_id=str(rule.application_id),
                action_type=rule.action_type,
                message=message,
                alert_id=str(alert.id),
                email_to=email_to or None,
                telegram_chat_ids=telegram_chat_ids or None,
            )
        except Exception:  # noqa: BLE001 - notificação nunca derruba o RPC
            logger.exception("Falha ao notificar alerta alert_id=%s", alert.id)
            return

        if not delivered:
            return

        alert.notified = True
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            logger.exception(
                "Falha ao marcar alerta como notificado alert_id=%s",
                alert.id,
            )

    def GetAppConfig(self, request, context):
        self._unimplemented(context)

    def IngestTelemetry(self, request, context):
        self._unimplemented(context)

    def SyncRule(self, request, context):
        self._unimplemented(context)

    def ReportViolation(self, request, context):
        _authorize(context, self._expected_token)

        try:
            rule_id = UUID(request.rule_id)
            violation_id = UUID(request.violation_id)
        except ValueError:
            return linx_agent_pb2.Ack(ok=False, error="invalid payload")

        dev_eui = request.dev_eui.strip()
        if not DEV_EUI_RE.fullmatch(dev_eui):
            return linx_agent_pb2.Ack(ok=False, error="invalid payload")

        message = request.message.strip()
        if len(message) > MAX_MESSAGE_LENGTH:
            return linx_agent_pb2.Ack(ok=False, error="invalid payload")

        try:
            with self._session_factory() as session:
                existing = session.get(Alert, violation_id)
                if existing is not None:
                    if (
                        existing.rule_id != rule_id
                        or existing.dev_eui != dev_eui
                    ):
                        return linx_agent_pb2.Ack(
                            ok=False, error="violation_id conflict"
                        )
                    if existing.notified:
                        return linx_agent_pb2.Ack(ok=True)
                    rule = session.scalar(
                        select(Rule).where(Rule.id == rule_id)
                    )
                    if rule is None:
                        return linx_agent_pb2.Ack(
                            ok=False, error="rule not found"
                        )
                    self._notify_and_mark(
                        session, existing, rule, existing.message
                    )
                    return linx_agent_pb2.Ack(ok=True)

                rule = session.scalar(select(Rule).where(Rule.id == rule_id))
                if rule is None:
                    return linx_agent_pb2.Ack(ok=False, error="rule not found")

                if not message:
                    message = (
                        f"{rule.sensor_field} {rule.operator} {rule.threshold}"
                    )
                alert = Alert(
                    id=violation_id,
                    rule_id=rule.id,
                    dev_eui=dev_eui,
                    message=message,
                )
                session.add(alert)
                session.commit()
                self._notify_and_mark(session, alert, rule, message)
        except IntegrityError as exc:
            # Race de retry: outro worker persistiu o mesmo violation_id entre
            # o check e o commit. Só unique/PK é deduplicação; FK (regra
            # apagada entre o SELECT e o INSERT) é erro de negócio.
            code = getattr(exc.orig, "pgcode", None) or getattr(
                exc.orig, "sqlstate", None
            )
            if code == "23503":
                return linx_agent_pb2.Ack(ok=False, error="rule not found")
            try:
                with self._session_factory() as session:
                    existing = session.get(Alert, violation_id)
                    if existing is not None:
                        if (
                            existing.rule_id != rule_id
                            or existing.dev_eui != dev_eui
                        ):
                            return linx_agent_pb2.Ack(
                                ok=False, error="violation_id conflict"
                            )
                        return linx_agent_pb2.Ack(ok=True)
            except SQLAlchemyError:
                logger.exception(
                    "Falha ao confirmar deduplicação da violação %s",
                    violation_id,
                )
            logger.exception("Falha de banco ao persistir violação.")
            context.abort(
                grpc.StatusCode.UNAVAILABLE, "Banco de dados indisponível"
            )
        except SQLAlchemyError:
            logger.exception("Falha de banco ao persistir violação.")
            context.abort(
                grpc.StatusCode.UNAVAILABLE, "Banco de dados indisponível"
            )

        return linx_agent_pb2.Ack(ok=True)


def create_grpc_server(
    servicer: ControlAgentServicer,
    host: str,
    port: int,
    *,
    auth_token: str | None = None,
    ca_cert_path: str = "",
    cert_chain_path: str = "",
    private_key_path: str = "",
) -> grpc.Server:
    """Monta o servidor gRPC em memória; o caller faz bind e start."""
    if auth_token is not None:
        servicer._expected_token = auth_token

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    if ca_cert_path or cert_chain_path or private_key_path:
        credentials = _build_server_credentials(
            ca_cert_path, cert_chain_path, private_key_path
        )
        address = f"{host}:{port}" if ":" not in host else f"[{host}]:{port}"
        server.add_secure_port(address, credentials)
    return server
