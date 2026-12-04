from functools import lru_cache

from controle_api.sync import RuleSyncService


@lru_cache
def _build_rule_sync_service() -> RuleSyncService:
    return RuleSyncService()


def get_rule_sync_service() -> RuleSyncService:
    return _build_rule_sync_service()
