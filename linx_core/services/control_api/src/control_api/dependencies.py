from functools import lru_cache
from threading import Lock

from control_api.chirpstack import ChirpStackClient
from control_api.config import settings
from control_api.sync import RuleSyncService

_chirpstack_client_lock = Lock()


@lru_cache
def _build_rule_sync_service() -> RuleSyncService:
    return RuleSyncService()


def get_rule_sync_service() -> RuleSyncService:
    return _build_rule_sync_service()


@lru_cache
def _build_chirpstack_client() -> ChirpStackClient:
    return ChirpStackClient(
        settings.chirpstack_host,
        settings.chirpstack_api_token,
        use_tls=settings.chirpstack_use_tls,
        ca_cert=settings.chirpstack_ca_cert,
    )


def get_chirpstack_client() -> ChirpStackClient:
    if _build_chirpstack_client.cache_info().currsize:
        return _build_chirpstack_client()
    with _chirpstack_client_lock:
        return _build_chirpstack_client()


def close_chirpstack_client() -> None:
    with _chirpstack_client_lock:
        if _build_chirpstack_client.cache_info().currsize:
            _build_chirpstack_client().close()
            _build_chirpstack_client.cache_clear()
