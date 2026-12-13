"""Dispatcher de normalização de uplinks para o evento canônico (#376)."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import ValidationError
from linx_shared.schemas.canonical_event import CanonicalUplinkEvent

from control_api.ingest.errors import NormalizationError
from control_api.ingest.providers import (
    chirpstack,
    everynet,
    generic,
    ttn,
)

_NORMALIZERS = {
    "chirpstack": chirpstack.normalize,
    "ttn": ttn.normalize,
    "everynet": everynet.normalize,
    "generic_ingest": generic.normalize,
}


def normalize(
    provider_type: str,
    raw: dict[str, Any],
    app_id: uuid.UUID,
    network_connection_id: uuid.UUID,
) -> CanonicalUplinkEvent:
    """Normaliza o payload bruto do provedor no único evento canônico."""
    if not isinstance(raw, dict):
        raise NormalizationError("payload must be a JSON object")
    normalizer = _NORMALIZERS.get(provider_type)
    if normalizer is None:
        raise NormalizationError(
            f"unsupported provider_type: {provider_type}"
        )
    try:
        return normalizer(raw, app_id, network_connection_id)
    except NormalizationError:
        raise
    except (ValidationError, ValueError, TypeError) as exc:
        raise NormalizationError(str(exc)) from exc
