#!/usr/bin/env python3
"""Aplica (idempotente) políticas de retenção/compressão no TimescaleDB (#449).

Uso:
    python scripts/apply_retention_policy.py --plan standard \
        --dsn postgresql://...
    TENANT_PLAN=pro python scripts/apply_retention_policy.py --dsn ...

O plano é validado por whitelist fechada; ausente ou desconhecido usa o
fallback conservador (defaults de ``DEFAULT_PLAN_POLICY`` ou overrides
``--retention-days``/``--compression-days``). O script não faz purge de
webhooks; o worker do telemetry_edge é o dono do purge contínuo.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (
    ROOT / "linx_core" / "shared" / "src",
    ROOT / "client" / "services" / "telemetry_edge" / "src",
):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from linx_shared.retention_plan import (  # noqa: E402
    DEFAULT_PLAN_POLICY,
    normalize_plan,
    policy_for_plan,
)

from telemetry_edge.schema import apply_retention_policy  # noqa: E402


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("deve ser >= 1")
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Aplica policies de retenção/compressão no TimescaleDB."
    )
    parser.add_argument(
        "--dsn",
        default=os.getenv("TELEMETRY_STORE_URL")
        or os.getenv("DATABASE_URL")
        or "",
        help="DSN asyncpg; default TELEMETRY_STORE_URL/DATABASE_URL",
    )
    parser.add_argument(
        "--schema", default=os.getenv("STORE_SCHEMA", "public")
    )
    parser.add_argument(
        "--plan",
        default=os.getenv("TENANT_PLAN", ""),
        help=(
            "Slug whitelisted (free/standard/pro); "
            "vazio/desconhecido -> fallback"
        ),
    )
    parser.add_argument("--retention-days", type=_positive_int, default=None)
    parser.add_argument("--compression-days", type=_positive_int, default=None)
    return parser


def resolve_policy(
    plan: str | None,
    *,
    retention_days: int | None = None,
    compression_days: int | None = None,
):
    normalized = normalize_plan(plan)
    if plan and normalized is None:
        print(
            f"aviso: plano desconhecido {plan!r}; usando fallback conservador",
            file=sys.stderr,
        )
    policy = policy_for_plan(normalized, fallback=DEFAULT_PLAN_POLICY)
    return (
        retention_days or policy.telemetry_retention_days,
        compression_days or policy.telemetry_compression_days,
        normalized,
    )


async def _run(args: argparse.Namespace) -> int:
    if not (args.dsn or "").strip():
        print(
            "erro: informe --dsn ou TELEMETRY_STORE_URL/DATABASE_URL",
            file=sys.stderr,
        )
        return 2
    retention_days, compression_days, normalized = resolve_policy(
        args.plan,
        retention_days=args.retention_days,
        compression_days=args.compression_days,
    )
    compression_job, retention_job = await apply_retention_policy(
        args.dsn,
        schema=args.schema,
        retention_days=retention_days,
        compression_days=compression_days,
    )
    print(
        f"policy aplicada: schema={args.schema} "
        f"plan={normalized or 'default'} "
        f"retention_days={retention_days} "
        f"compression_days={compression_days} "
        f"jobs=({compression_job},{retention_job})"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
