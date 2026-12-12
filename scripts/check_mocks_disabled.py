#!/usr/bin/env python3
"""Guarda de CI: impede VITE_ENABLE_MOCKS truthy em build de produção.

Varre o repositório inteiro (não apenas o frontend) atrás de arquivos de
ambiente, Dockerfile, docker-compose, nginx e YAML (inclui
``.github/workflows``). Cobre ``--build-arg VITE_ENABLE_MOCKS=true`` em
workflows, aceita ``=`` ou ``:``, ignora linhas comentadas e rejeita valores
truthy (``true``/``1``/``yes``).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SKIP_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    "dist",
    "build",
    "coverage",
    "__pycache__",
}
FILE_PATTERNS = (
    re.compile(r"^\.env"),
    re.compile(r"^Dockerfile"),
    re.compile(r"^docker-compose.*\.ya?ml$"),
    re.compile(r"^nginx"),
    # YAML cobre `.github/workflows/*.yml|*.yaml` (build-args e env) e
    # docker-compose. O valor truthy pode vir seguido de outro argumento,
    # como em `--build-arg VITE_ENABLE_MOCKS=true .`.
    re.compile(r".*\.ya?ml$"),
)
TRUTHY = re.compile(
    # Fronteira à esquerda evita casar prefixos como NON_VITE_ENABLE_MOCKS e
    # sufixos ligados por hífen como FOO-VITE_ENABLE_MOCKS.
    r"(?<![A-Za-z0-9_-])[\"']?VITE_ENABLE_MOCKS[\"']?\s*[:=]\s*[\"']?"
    # Separadores aceitos após o valor cobrem `--build-arg ...=true .`,
    # comentários e YAML flow map (`{VITE_ENABLE_MOCKS: true, x: y}`).
    r"(true|1|yes)[\"']?(?=$|[\s#,\];}])",
    re.IGNORECASE,
)


# Aspas só abrem token em fronteira (início, ``=``/``:``, espaço, ``,``,
# ``[``/``{``), evitando que apóstrofo no meio de palavra (``don't``) vire
# string. O espaço está incluído no conjunto.
QUOTE_BOUNDARY = frozenset("=: [{,")


def strip_comment(line: str) -> str:
    """Remove comentário inline preservando ``#`` dentro de aspas/escapado.

    Só corta em ``#`` fora de aspas simples/duplas e não escapado como ``\\#``.
    Aspas só abrem em fronteira de token; escapes (``\\"``/``\\'``) são
    tratados. Assim ``FOO="a#b" VITE_ENABLE_MOCKS=true`` e
    ``FOO=a\\#b VITE_ENABLE_MOCKS=true`` são mantidos.
    """
    quote = ""
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = ""
            continue
        is_boundary = index == 0 or line[index - 1] in QUOTE_BOUNDARY
        if char in ("'", '"') and is_boundary:
            quote = char
            continue
        if char == "#":
            return line[:index]
    return line


def is_candidate(path: Path) -> bool:
    name = path.name
    return any(pattern.search(name) for pattern in FILE_PATTERNS)


def scan(root: Path) -> list[str]:
    findings: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or not is_candidate(path):
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for number, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            # Descarta comentário inline antes do match (quote-aware):
            # `foo: bar # ... true` não dispara, mas `#` em aspas é mantido.
            content = strip_comment(stripped)
            if TRUTHY.search(content):
                findings.append(f"{path.relative_to(root)}:{number}: {stripped}")
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()

    findings = scan(args.root.resolve())
    if findings:
        print("\n".join(findings), file=sys.stderr)
        print(
            "VITE_ENABLE_MOCKS=true não pode ser habilitado em build de " "produção.",
            file=sys.stderr,
        )
        return 1
    print("OK: nenhum VITE_ENABLE_MOCKS truthy nos arquivos de deploy.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
