from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Callable, Sequence

from notifications_api.config import (
    NotificationChannel,
    NotificationSettings,
)
from notifications_api.config import settings as default_settings
from notifications_api.email import send_email
from notifications_api.exceptions import NotificationError
from notifications_api.telegram import send_telegram

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NotificationTarget:
    channels: tuple[NotificationChannel, ...]
    telegram_chat_id: str | None
    email_to: tuple[str, ...]
    telegram_chat_ids: tuple[str, ...] = ()
    blocked_reason: str | None = None


@dataclass(frozen=True)
class ChannelResult:
    channel: str
    ok: bool
    error: str | None = None


@dataclass(frozen=True)
class DispatchResult:
    application_id: str
    delivered: bool
    results: list[ChannelResult] = field(default_factory=list)


def resolve_notification_target(
    application_id: str,
    action_type: NotificationChannel | None,
    settings: NotificationSettings,
) -> NotificationTarget:
    """Resolve canais e destinos da aplicação com fallback global.

    ``action_type`` é a autoridade do canal quando presente. A lista
    ``channels`` da aplicação, se não vazia, funciona como allow-list.
    """
    app_key = str(application_id).strip().lower()
    app_config = settings.notification_apps.get(app_key)

    blocked_reason: str | None = None
    if action_type is not None:
        channels: tuple[NotificationChannel, ...] = (action_type,)
        if (
            app_config is not None
            and app_config.channels
            and action_type not in app_config.channels
        ):
            blocked_reason = (
                f"channel {action_type} is disabled for application {app_key}"
            )
    else:
        defaults = tuple(settings.notification_default_channels)
        if app_config is not None and app_config.channels:
            channels = tuple(
                channel
                for channel in defaults
                if channel in app_config.channels
            )
        else:
            channels = defaults

    telegram_chat_id = (
        app_config.telegram_chat_id
        if app_config is not None and app_config.telegram_chat_id
        else settings.telegram_default_chat_id or None
    )
    email_to = (
        tuple(app_config.email_to)
        if app_config is not None and app_config.email_to
        else tuple(settings.notification_default_email_to)
    )

    return NotificationTarget(
        channels=channels,
        telegram_chat_id=telegram_chat_id,
        email_to=email_to,
        telegram_chat_ids=(telegram_chat_id,) if telegram_chat_id else (),
        blocked_reason=blocked_reason,
    )


def _run_telegram(
    target: NotificationTarget,
    message: str,
    settings: NotificationSettings,
    telegram_sender: Callable[..., None],
) -> ChannelResult:
    """Entrega para todos os chats, isolando falhas por destinatário."""
    chat_ids = target.telegram_chat_ids or (
        (target.telegram_chat_id,) if target.telegram_chat_id else ()
    )
    if not chat_ids:
        return ChannelResult(
            "telegram",
            False,
            "telegram_chat_id is not configured",
        )

    def deliver_one(chat_id: str) -> tuple[bool, str | None]:
        try:
            telegram_sender(
                chat_id=chat_id,
                message=message,
                settings=settings,
            )
        except NotificationError as exc:
            logger.warning(
                "telegram recipient failed chat_id=%s error=%s",
                chat_id,
                exc.message,
            )
            return False, f"{chat_id}: {exc.message}"
        except Exception as exc:  # noqa: BLE001 - isola destinatário
            logger.exception(
                "telegram recipient crashed chat_id=%s error=%s",
                chat_id,
                type(exc).__name__,
            )
            return False, f"{chat_id}: unexpected delivery error"
        return True, None

    with ThreadPoolExecutor(max_workers=min(8, len(chat_ids))) as executor:
        outcomes = list(executor.map(deliver_one, chat_ids))

    failures = [
        error for ok, error in outcomes if not ok and error is not None
    ]
    delivered = sum(1 for ok, _ in outcomes if ok)

    if delivered:
        if failures:
            logger.warning(
                "telegram partial delivery delivered=%s failed=%s",
                delivered,
                len(failures),
            )
        return ChannelResult("telegram", True)
    return ChannelResult("telegram", False, "; ".join(failures)[:500])


def _run_channel(
    channel: NotificationChannel,
    target: NotificationTarget,
    message: str,
    subject: str,
    settings: NotificationSettings,
    telegram_sender: Callable[..., None],
    email_sender: Callable[..., None],
) -> ChannelResult:
    if channel == "telegram":
        return _run_telegram(target, message, settings, telegram_sender)

    try:
        if not target.email_to:
            return ChannelResult(
                channel,
                False,
                "email_to is not configured",
            )
        email_sender(
            to=list(target.email_to),
            subject=subject,
            body=message,
            settings=settings,
        )
    except NotificationError as exc:
        logger.warning(
            "notification channel failed channel=%s error=%s",
            channel,
            exc.message,
        )
        return ChannelResult(channel, False, exc.message)
    except Exception as exc:  # noqa: BLE001 - isolamento por canal
        logger.exception(
            "notification channel crashed channel=%s error=%s",
            channel,
            type(exc).__name__,
        )
        return ChannelResult(channel, False, "unexpected delivery error")
    return ChannelResult(channel, True)


def notify_application(
    application_id: str,
    message: str,
    *,
    action_type: NotificationChannel | None = None,
    subject: str | None = None,
    alert_id: str | None = None,
    email_to: Sequence[str] | None = None,
    telegram_chat_ids: Sequence[str] | None = None,
    settings: NotificationSettings | None = None,
    telegram_sender: Callable[..., None] = send_telegram,
    email_sender: Callable[..., None] = send_email,
) -> DispatchResult:
    """Dispara os canais resolvidos para a aplicação, isolando falhas."""
    app_settings = settings or default_settings
    app_key = str(application_id).strip().lower()
    email_subject = subject or "Alerta LINX"

    if not (message or "").strip():
        return DispatchResult(
            application_id=app_key,
            delivered=False,
            results=[],
        )

    target = resolve_notification_target(app_key, action_type, app_settings)

    if email_to:
        target = replace(
            target,
            email_to=tuple(address for address in email_to if address.strip()),
        )
    if telegram_chat_ids:
        cleaned = tuple(
            chat_id for chat_id in telegram_chat_ids if chat_id.strip()
        )
        if cleaned:
            target = replace(
                target,
                telegram_chat_id=cleaned[0],
                telegram_chat_ids=cleaned,
            )

    if target.blocked_reason is not None:
        logger.warning(
            "notification channel blocked application_id=%s reason=%s",
            app_key,
            target.blocked_reason,
        )
        return DispatchResult(
            application_id=app_key,
            delivered=False,
            results=[
                ChannelResult(
                    target.channels[0],
                    False,
                    target.blocked_reason,
                )
            ],
        )

    if not target.channels:
        app_config = app_settings.notification_apps.get(app_key)
        logger.warning(
            "no notification channels configured application_id=%s "
            "allow_list=%s",
            app_key,
            app_config.channels if app_config is not None else None,
        )
        return DispatchResult(application_id=app_key, delivered=False)

    results: list[ChannelResult] = []
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = {
            channel: executor.submit(
                _run_channel,
                channel,
                target,
                message,
                email_subject,
                app_settings,
                telegram_sender,
                email_sender,
            )
            for channel in target.channels
        }
        for channel in target.channels:
            result = futures[channel].result()
            results.append(result)
            logger.info(
                "notification channel finished application_id=%s "
                "alert_id=%s channel=%s ok=%s",
                app_key,
                alert_id,
                channel,
                result.ok,
            )

    delivered = any(result.ok for result in results)
    return DispatchResult(
        application_id=app_key,
        delivered=delivered,
        results=results,
    )
