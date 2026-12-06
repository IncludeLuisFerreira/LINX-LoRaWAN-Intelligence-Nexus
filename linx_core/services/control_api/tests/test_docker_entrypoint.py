"""Smoke test do bootstrap da imagem (#336).

O entrypoint roda as migrations antes do uvicorn. Um `alembic upgrade head`
transitório (ex.: `identity_api` ainda migrando) precisa ser tentado de novo,
nunca tratado como sucesso.
"""

import os
import subprocess
from pathlib import Path

ENTRYPOINT = Path(__file__).resolve().parents[1] / "docker-entrypoint.sh"


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content)
    path.chmod(0o755)


def test_entrypoint_retries_failed_migration_then_starts_uvicorn(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "calls.log"
    state_file = tmp_path / "alembic_attempts"

    _write_executable(
        bin_dir / "python",
        f"""#!/bin/sh
echo "$@" >> "{log_file}"
case "$*" in
  *alembic*)
    attempts=0
    [ -f "{state_file}" ] && attempts=$(cat "{state_file}")
    attempts=$((attempts + 1))
    echo "$attempts" > "{state_file}"
    [ "$attempts" -ge 2 ]
    ;;
  *uvicorn*) exit 0 ;;
  *) exit 0 ;;
esac
""",
    )
    # O entrypoint dorme 3s entre tentativas; o teste não precisa esperar.
    _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"

    result = subprocess.run(
        ["sh", str(ENTRYPOINT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    calls = log_file.read_text().splitlines()
    assert sum("alembic" in call for call in calls) == 2
    assert sum("uvicorn" in call for call in calls) == 1


def test_entrypoint_aborts_when_migrations_never_succeed(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "calls.log"

    _write_executable(
        bin_dir / "python",
        f"""#!/bin/sh
echo "$@" >> "{log_file}"
case "$*" in
  *alembic*) exit 1 ;;
  *uvicorn*) exit 0 ;;
  *) exit 0 ;;
esac
""",
    )
    _write_executable(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"

    result = subprocess.run(
        ["sh", str(ENTRYPOINT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode != 0
    calls = log_file.read_text().splitlines()
    assert not any("uvicorn" in call for call in calls)
