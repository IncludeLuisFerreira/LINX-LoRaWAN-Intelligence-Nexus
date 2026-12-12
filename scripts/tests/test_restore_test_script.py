"""Testes de scripts/restore-test.sh (issue #107)."""

import os
import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "restore-test.sh"


class RestoreTestScriptTest(unittest.TestCase):
    def test_syntax(self):
        result = subprocess.run(["bash", "-n", str(SCRIPT)])
        self.assertEqual(result.returncode, 0)

    def test_fails_without_source(self):
        env = {
            "PATH": os.environ["PATH"],
            "RESTORE_DATABASE_URL": "postgresql://u:p@h:5432/postgres",
        }
        result = subprocess.run(
            ["bash", str(SCRIPT)], env=env, capture_output=True, text=True
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BACKUP_SOURCE", result.stderr)

    def test_fails_without_target(self):
        env = {"PATH": os.environ["PATH"]}
        result = subprocess.run(
            ["bash", str(SCRIPT), "/tmp/x.dump"],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("RESTORE_DATABASE_URL", result.stderr)


if __name__ == "__main__":
    unittest.main()
