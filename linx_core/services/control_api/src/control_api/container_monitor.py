from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol
from uuid import UUID

import httpx2
from linx_shared.models.application_instance import ApplicationInstance
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.config import settings

CONTAINER_DOWN_TOPIC = "linx/events/container_down"
HEALTH_PATH = "/health"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MonitoredTenant:
    app_id: UUID
    host: str
    port: int

    @property
    def health_url(self) -> str:
        return f"http://{self.host}:{self.port}{HEALTH_PATH}"


@dataclass
class _DownState:
    down_since: datetime
    published: bool = False


class ContainerDownPublisher(Protocol):
    def publish_container_down(self, app_id: str) -> bool: ...


class PahoContainerDownPublisher:
    """Publica o evento container_down em MQTT via paho com TLS."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        *,
        use_tls: bool = True,
        ca_cert: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.host = host
        self._port = port
        self._username = username
        self._password = password
        self._use_tls = use_tls
        self._ca_cert = ca_cert
        self._timeout = timeout

    def publish_container_down(self, app_id: str) -> bool:
        try:
            import paho.mqtt.client as mqtt

            connected = threading.Event()
            connection_failed: list[str] = []

            def on_connect(
                client,
                userdata,
                flags,
                reason_code,
                properties=None,
            ) -> None:
                if getattr(reason_code, "is_failure", False):
                    connection_failed.append(str(reason_code))
                connected.set()

            client = mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION2,
                client_id=(
                    "linx-container-monitor-" f"{secrets.token_hex(4)}"
                ),
            )
            if self._username:
                client.username_pw_set(self._username, self._password)
            if self._use_tls:
                client.tls_set(ca_certs=self._ca_cert or None)
            client.on_connect = on_connect

            try:
                client.connect_async(
                    self.host,
                    self._port,
                    keepalive=max(1, int(self._timeout)),
                )
                client.loop_start()
                if not connected.wait(self._timeout):
                    logger.error(
                        "MQTT connect timeout host=%s port=%s",
                        self.host,
                        self._port,
                    )
                    return False
                if connection_failed:
                    logger.error(
                        "MQTT connection rejected host=%s port=%s "
                        "reason=%s",
                        self.host,
                        self._port,
                        connection_failed[0],
                    )
                    return False

                info = client.publish(
                    CONTAINER_DOWN_TOPIC,
                    json.dumps({"app_id": app_id}),
                    qos=1,
                    retain=False,
                )
                try:
                    info.wait_for_publish(timeout=self._timeout)
                except (RuntimeError, ValueError) as exc:
                    logger.error(
                        "MQTT publish failed topic=%s app_id=%s error=%s",
                        CONTAINER_DOWN_TOPIC,
                        app_id,
                        exc,
                    )
                    return False
                if info.rc != mqtt.MQTT_ERR_SUCCESS:
                    logger.error(
                        "MQTT publish rc=%s topic=%s app_id=%s",
                        info.rc,
                        CONTAINER_DOWN_TOPIC,
                        app_id,
                    )
                    return False
                if not info.is_published():
                    logger.error(
                        "MQTT publish timeout topic=%s app_id=%s",
                        CONTAINER_DOWN_TOPIC,
                        app_id,
                    )
                    return False
                return True
            finally:
                try:
                    client.loop_stop()
                except Exception:  # noqa: BLE001
                    logger.exception("failed to stop MQTT loop")
                try:
                    client.disconnect()
                except Exception:  # noqa: BLE001
                    logger.exception("failed to disconnect MQTT client")
        except Exception:  # noqa: BLE001
            logger.exception(
                "failed to publish container_down app_id=%s",
                app_id,
            )
            return False


def load_monitored_tenants(
    session: Session,
    *,
    default_host: str,
) -> list[MonitoredTenant]:
    """Lista instâncias running com porta publicada e host resolvível."""
    instances = session.scalars(
        select(ApplicationInstance).where(
            ApplicationInstance.status == "running",
            ApplicationInstance.port.is_not(None),
        )
    ).all()
    fallback = (default_host or "").strip()
    tenants: list[MonitoredTenant] = []
    for instance in instances:
        host = (instance.host or "").strip() or fallback
        if not host:
            logger.warning(
                "tenant health monitor skipped app_id=%s "
                "reason=unresolved_host",
                instance.app_id,
            )
            continue
        if instance.port is None:
            continue
        tenants.append(
            MonitoredTenant(
                app_id=instance.app_id,
                host=host,
                port=int(instance.port),
            )
        )
    return tenants


def _probe_health(url: str, timeout: float) -> bool:
    try:
        with httpx2.Client(timeout=timeout) as client:
            response = client.get(url)
    except (httpx2.HTTPError, OSError, ValueError):
        logger.warning("tenant health probe failed url=%s", url)
        return False
    return response.status_code == 200


class ContainerDownMonitor:
    """Monitora /health dos tenants e publica container_down após o limiar."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        publisher: ContainerDownPublisher,
        *,
        threshold_seconds: float | None = None,
        timeout_seconds: float | None = None,
        interval_seconds: float | None = None,
        host: str | None = None,
        now: Callable[[], datetime] | None = None,
        probe: Callable[[str, float], bool] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._publisher = publisher
        self._threshold_seconds = (
            threshold_seconds
            if threshold_seconds is not None
            else settings.tenant_health_monitor_down_threshold_seconds
        )
        self._timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.tenant_health_monitor_timeout_seconds
        )
        self._interval_seconds = (
            interval_seconds
            if interval_seconds is not None
            else settings.tenant_health_monitor_interval_seconds
        )
        self._host = (
            host if host is not None else settings.tenant_health_monitor_host
        )
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._probe = probe or _probe_health
        self._states: dict[str, _DownState] = {}

    def check_once(
        self,
        *,
        now: datetime | None = None,
        tenants: list[MonitoredTenant] | None = None,
    ) -> None:
        checked_tenants = tenants
        if checked_tenants is None:
            session = self._session_factory()
            try:
                checked_tenants = load_monitored_tenants(
                    session,
                    default_host=self._host,
                )
            finally:
                session.close()

        desired = {str(tenant.app_id) for tenant in checked_tenants}

        for tenant in checked_tenants:
            app_key = str(tenant.app_id)
            try:
                healthy = self._probe(
                    tenant.health_url,
                    self._timeout_seconds,
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "tenant health probe raised app_id=%s",
                    app_key,
                    exc_info=True,
                )
                healthy = False

            if healthy:
                if self._states.pop(app_key, None) is not None:
                    logger.info("tenant_healthy app_id=%s", app_key)
                continue

            current = now or self._now()
            state = self._states.get(app_key)
            if state is None:
                state = _DownState(down_since=current)
                self._states[app_key] = state

            if state.published:
                continue

            elapsed = (current - state.down_since).total_seconds()
            if elapsed < self._threshold_seconds:
                continue

            if self._publisher.publish_container_down(app_key):
                state.published = True
                logger.warning(
                    "container_down app_id=%s down_since=%s",
                    app_key,
                    state.down_since.isoformat(),
                )
            else:
                logger.error(
                    "failed to publish container_down app_id=%s "
                    "down_since=%s",
                    app_key,
                    state.down_since.isoformat(),
                )

        for stale in list(self._states):
            if stale not in desired:
                self._states.pop(stale, None)

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="tenant-health-monitor",
        )
        try:
            while not stop_event.is_set():
                try:
                    await loop.run_in_executor(executor, self.check_once)
                except Exception:  # noqa: BLE001
                    logger.exception("tenant health monitor cycle failed")
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self._interval_seconds,
                    )
                except TimeoutError:
                    continue
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
