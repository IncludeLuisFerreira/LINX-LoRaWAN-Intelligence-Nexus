#!/usr/bin/env python3
"""Testes da guarda de mocks com fixtures temporárias."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "scripts" / "check_mocks_disabled.py"


def run_guard(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GUARD), "--root", str(root)],
        text=True,
        capture_output=True,
        check=False,
    )


def write(root: Path, relative: str, content: str) -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


def expect_fail(root: Path, label: str) -> None:
    result = run_guard(root)
    if result.returncode == 0:
        raise AssertionError(f"guarda deveria falhar: {label}")
    print(f"OK (falha esperada): {label}")


def expect_pass(root: Path, label: str) -> None:
    result = run_guard(root)
    if result.returncode != 0:
        raise AssertionError(f"guarda deveria passar: {label}\n{result.stderr}")
    print(f"OK (passa): {label}")


def main() -> int:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)

        write(root, ".env.example", "VITE_ENABLE_MOCKS=false\n")
        write(root, ".env", "VITE_ENABLE_MOCKS=false\n")
        write(
            root,
            "client/.env.production",
            "VITE_ENABLE_MOCKS = 'false' # build real\n",
        )
        write(
            root,
            "client/docker-compose.yml",
            'services:\n  web:\n    environment:\n      VITE_ENABLE_MOCKS: "false"\n',
        )
        write(root, "Dockerfile", "ENV VITE_ENABLE_MOCKS=false\n")
        write(
            root,
            "client/nginx.conf",
            "# VITE_ENABLE_MOCKS=true não conta (comentado)\n",
        )
        expect_pass(root, "valores falsy e linha comentada")

        write(root, ".env", "VITE_ENABLE_MOCKS=true\n")
        expect_fail(root, ".env com =true")
        write(root, ".env", "VITE_ENABLE_MOCKS=false\n")

        write(root, "client/.env.production", "VITE_ENABLE_MOCKS = 1\n")
        expect_fail(root, "client/.env* com = 1")
        write(
            root,
            "client/.env.production",
            "VITE_ENABLE_MOCKS=false\n",
        )

        write(
            root,
            "client/docker-compose.prod.yml",
            'services:\n  web:\n    environment:\n      - VITE_ENABLE_MOCKS: "YES"\n',
        )
        expect_fail(root, 'docker-compose com : "YES"')
        write(
            root,
            "client/docker-compose.prod.yml",
            'services:\n  web:\n    environment:\n      - VITE_ENABLE_MOCKS: "false"\n',
        )

        write(root, "Dockerfile", "ENV VITE_ENABLE_MOCKS= True\n")
        expect_fail(root, "Dockerfile com ENV = True")
        write(root, "Dockerfile", "ENV VITE_ENABLE_MOCKS=false\n")

        write(root, "client/nginx.conf", "add_header X-Mocks true;\n")
        expect_pass(root, "arquivo nginx sem a variável")

        write(
            root,
            ".github/workflows/deploy.yml",
            "run: docker build --build-arg VITE_ENABLE_MOCKS=true .\n",
        )
        expect_fail(root, "workflow com --build-arg =true")
        write(
            root,
            ".github/workflows/deploy.yml",
            "run: docker build --build-arg VITE_ENABLE_MOCKS=false .\n",
        )
        expect_pass(root, "workflow com --build-arg =false")

        write(root, "deploy/config.yaml", "VITE_ENABLE_MOCKS: true\n")
        expect_fail(root, "YAML com VITE_ENABLE_MOCKS: true")
        write(root, "deploy/config.yaml", "VITE_ENABLE_MOCKS: false\n")
        expect_pass(root, "YAML com VITE_ENABLE_MOCKS: false")

        write(
            root,
            "client/.env.production",
            "FOO: bar # VITE_ENABLE_MOCKS: true\n",
        )
        expect_pass(root, "comentário inline com valor truthy")
        write(root, "client/.env.production", "VITE_ENABLE_MOCKS=false\n")

        write(root, ".env", "NON_VITE_ENABLE_MOCKS=true\n")
        expect_pass(root, "prefixo NON_VITE_ENABLE_MOCKS não casa")
        write(root, ".env", "VITE_ENABLE_MOCKS=false\n")

        write(
            root,
            "deploy/config.yaml",
            "{VITE_ENABLE_MOCKS: true, outro: x}\n",
        )
        expect_fail(root, "YAML flow map com true")
        write(
            root,
            "deploy/config.yaml",
            "{VITE_ENABLE_MOCKS: false, outro: x}\n",
        )
        expect_pass(root, "YAML flow map com false")

        write(
            root,
            ".env",
            'FOO="a#b" VITE_ENABLE_MOCKS=true\n',
        )
        expect_fail(root, "'#' dentro de aspas não esconde a variável")
        write(root, ".env", "VITE_ENABLE_MOCKS=false\n")

        write(
            root,
            ".env",
            "FOO='a#b' VITE_ENABLE_MOCKS: yes\n",
        )
        expect_fail(root, "aspas simples com '#' e ':' truthy")
        write(root, ".env", "VITE_ENABLE_MOCKS=false\n")

        write(
            root,
            ".env",
            'FOO="a\\"#b" VITE_ENABLE_MOCKS=true\n',
        )
        expect_fail(root, "escape de aspa dupla mantém '#' literal")
        write(root, ".env", "VITE_ENABLE_MOCKS=false\n")

        write(
            root,
            ".env",
            "KEY=don't # VITE_ENABLE_MOCKS=true\n",
        )
        expect_pass(root, "apóstrofo no meio da palavra não abre aspa")
        write(root, ".env", "VITE_ENABLE_MOCKS=false\n")

        write(
            root,
            ".env",
            "FOO=a\\#b VITE_ENABLE_MOCKS=true\n",
        )
        expect_fail(root, "'#' escapado fora de aspas é literal")
        write(root, ".env", "VITE_ENABLE_MOCKS=false\n")

        write(root, "deploy/config.yaml", '"VITE_ENABLE_MOCKS": true\n')
        expect_fail(root, "chave YAML citada com true")
        write(root, "deploy/config.yaml", "VITE_ENABLE_MOCKS: false\n")

        write(root, ".env", "FOO-VITE_ENABLE_MOCKS=true\n")
        expect_pass(root, "sufixo ligado por hífen não casa")
        write(root, ".env", "VITE_ENABLE_MOCKS=false\n")

    print("OK: guarda de mocks rejeita as fixtures negativas.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
