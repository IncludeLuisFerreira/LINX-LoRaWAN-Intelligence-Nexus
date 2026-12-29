"""Validações estáticas de observabilidade (Fluent Bit/EMF/IAM) — #455."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


class ObservabilityConfigTests(unittest.TestCase):
    def _fluent_bit(self) -> str:
        return (
            REPO_ROOT / "infra" / "kubernetes" / "base" / "fluent-bit.yaml"
        ).read_text(encoding="utf-8")

    def test_fluent_bit_preserva_aws_do_emf_no_parser_json(self) -> None:
        config = self._fluent_bit()
        match = re.search(
            r"\[FILTER\][^\[]*Name\s+parser[^\[]*Parser\s+json"
            r"[^\[]*Reserve_Data\s+On",
            config,
            re.DOTALL,
        )
        self.assertIsNotNone(
            match,
            "parser JSON precisa de Reserve_Data On para manter `_aws`/campos "
            "originais no topo do evento EMF",
        )
        self.assertIn("_aws", config)
        self.assertNotRegex(config, r"(?i)remove_key\s+.*_aws")

    def test_namespace_unico_linx_application_e_p95_no_alarm(self) -> None:
        emf = (
            REPO_ROOT
            / "linx_core"
            / "shared"
            / "src"
            / "linx_shared"
            / "observability"
            / "emf.py"
        ).read_text(encoding="utf-8")
        self.assertIn('NAMESPACE = "LINX/Application"', emf)
        observability_tf = (
            REPO_ROOT / "infra" / "terraform" / "observability.tf"
        ).read_text(encoding="utf-8")
        self.assertNotIn("LINX/" + "Platform", observability_tf)
        self.assertIn('extended_statistic  = "p95"', observability_tf)
        cloudwatch_docs = (
            REPO_ROOT / "docs" / "devops" / "cloudwatch.md"
        ).read_text(encoding="utf-8")
        self.assertNotIn("LINX/" + "Platform", cloudwatch_docs)
        self.assertIn("LINX/Application", cloudwatch_docs)

    def test_iam_consulta_somente_get_metric_data(self) -> None:
        iam = (REPO_ROOT / "infra" / "terraform" / "iam.tf").read_text(
            encoding="utf-8"
        )
        self.assertIn('"cloudwatch:GetMetricData"', iam)
        for forbidden in (
            "cloudwatch:DescribeAlarms",
            "cloudwatch:ListMetrics",
            "cloudwatch:GetMetricStatistics",
            "cloudwatch:PutMetricAlarm",
        ):
            self.assertNotIn(forbidden, iam)


if __name__ == "__main__":
    unittest.main()
