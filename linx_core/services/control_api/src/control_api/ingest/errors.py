"""Erros de normalização de uplink (#376)."""


class NormalizationError(ValueError):
    """Payload do provedor não pôde ser normalizado no evento canônico."""
