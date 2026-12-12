"""Testes de scripts/backup.sh (issue #107).

Usa stubs de pg_dump/pg_restore/aws no PATH: não exige banco, rede ou AWS.
"""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "backup.sh"


class BackupScriptTest(unittest.TestCase):
    def _stub(self, bindir: Path, name: str, body: str) -> None:
        path = bindir / name
        path.write_text("#!/usr/bin/env bash\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def test_fails_without_database_url(self):
        with tempfile.TemporaryDirectory():
            env = {"PATH": os.environ["PATH"], "BACKUP_S3_BUCKET": "b"}
            result = subprocess.run(
                ["bash", str(SCRIPT)], env=env, capture_output=True, text=True
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DATABASE_URL", result.stderr)

    def test_fails_without_bucket(self):
        with tempfile.TemporaryDirectory():
            env = {
                "PATH": os.environ["PATH"],
                "DATABASE_URL": "postgresql://u:p@h/db",
            }
            result = subprocess.run(
                ["bash", str(SCRIPT)], env=env, capture_output=True, text=True
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BACKUP_S3_BUCKET", result.stderr)

    def test_normalizes_sqlalchemy_url_and_uploads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bindir, logs = root / "bin", root / "logs"
            bindir.mkdir()
            logs.mkdir()
            self._stub(
                bindir,
                "pg_dump",
                f'printf "%s\\n" "$@" > {logs}/pg_dump.args\n'
                'while [ $# -gt 0 ]; do\n'
                '  case "$1" in\n'
                '    --file) printf "dump" > "$2"; shift ;;\n'
                "  esac\n"
                "  shift\n"
                "done\n",
            )
            self._stub(
                bindir,
                "pg_restore",
                f'printf "%s\\n" "$@" > {logs}/pg_restore.args\n',
            )
            self._stub(bindir, "aws", f'printf "%s\\n" "$@" > {logs}/aws.args\n')
            env = {
                "PATH": f"{bindir}:{os.environ['PATH']}",
                "DATABASE_URL": "postgresql+psycopg://u:p@db:5432/linx",
                "BACKUP_S3_BUCKET": "linx-backups-test",
                "BACKUP_S3_PREFIX": "postgres",
            }
            result = subprocess.run(
                ["bash", str(SCRIPT)], env=env, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            dump_args = (logs / "pg_dump.args").read_text()
            self.assertIn("postgresql://u:p@db:5432/linx", dump_args)
            self.assertNotIn("+psycopg", dump_args)
            aws_args = (logs / "aws.args").read_text()
            self.assertIn("s3://linx-backups-test/postgres/linx-", aws_args)
            self.assertIn("AES256", aws_args)

    def test_plain_postgres_scheme_is_normalized(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bindir, logs = root / "bin", root / "logs"
            bindir.mkdir()
            logs.mkdir()
            self._stub(
                bindir,
                "pg_dump",
                f'printf "%s\\n" "$@" > {logs}/pg_dump.args\n'
                'while [ $# -gt 0 ]; do\n'
                '  case "$1" in\n'
                '    --file) printf "dump" > "$2"; shift ;;\n'
                "  esac\n"
                "  shift\n"
                "done\n",
            )
            self._stub(bindir, "pg_restore", ":")
            self._stub(bindir, "aws", ":")
            env = {
                "PATH": f"{bindir}:{os.environ['PATH']}",
                "DATABASE_URL": "postgres://u:p@db:5432/linx",
                "BACKUP_S3_BUCKET": "b",
            }
            result = subprocess.run(
                ["bash", str(SCRIPT)], env=env, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(
                "postgresql://u:p@db:5432/linx",
                (logs / "pg_dump.args").read_text(),
            )


if __name__ == "__main__":
    unittest.main()
