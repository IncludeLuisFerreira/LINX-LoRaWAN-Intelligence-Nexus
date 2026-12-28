"""CLI de retenção da trilha de auditoria (#450).

Uso: ``python -m control_api.audit_purge`` (agende via cron/K8s CronJob).
Remove em lotes eventos com mais de ``AUDIT_LOG_RETENTION_DAYS`` (365 por
omissão), sob advisory lock do PostgreSQL.
"""

from __future__ import annotations

import logging

from linx_shared.logging import configure_logging

from control_api.services.audit_service import purge_expired_audit_logs

logger = logging.getLogger(__name__)


def main() -> int:
    configure_logging("control-api-audit-purge", fallback_to_text=True)
    removed = purge_expired_audit_logs()
    logger.info("audit.purge.completed removed=%s", removed)
    return removed


if __name__ == "__main__":
    main()
