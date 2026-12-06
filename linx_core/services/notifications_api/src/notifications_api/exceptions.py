class NotificationError(RuntimeError):
    """Erro base de notificação, sempre associado a um canal."""

    def __init__(self, channel: str, message: str) -> None:
        self.channel = channel
        self.message = message
        super().__init__(f"{channel}: {message}")


class NotificationConfigurationError(NotificationError):
    """Configuração insuficiente para o canal (token, destino, SMTP etc.)."""


class NotificationDeliveryError(NotificationError):
    """Falha ao entregar a mensagem no provedor externo."""
