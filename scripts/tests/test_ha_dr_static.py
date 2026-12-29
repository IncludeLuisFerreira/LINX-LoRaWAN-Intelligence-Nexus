"""Testes estáticos HA/DR (#454): manifests K8s, Terraform sem apply, scripts e ADRs."""

import os
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "infra" / "kubernetes" / "base"
TF = ROOT / "infra" / "terraform"


def _docs(path: Path):
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def _all_base_docs():
    docs = []
    for path in sorted(BASE.glob("*.yaml")):
        if path.name in {"kustomization.yaml"}:
            continue
        docs.extend((path.name, d) for d in _docs(path))
    return docs


def _find(docs, kind, name):
    for _fn, d in docs:
        if isinstance(d, dict) and d.get("kind") == kind:
            if d.get("metadata", {}).get("name") == name:
                return d
    return None


class KubernetesHaDrManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = _all_base_docs()

    def test_postgres_statefulset_removed_and_kustomization_clean(self):
        self.assertIsNone(_find(self.docs, "StatefulSet", "postgres"))
        self.assertFalse((BASE / "postgres.yaml").exists())
        k = yaml.safe_load((BASE / "kustomization.yaml").read_text())
        self.assertNotIn("postgres.yaml", k["resources"])
        self.assertIn("storageclass-ebs-gp3.yaml", k["resources"])
        self.assertIn("pdbs.yaml", k["resources"])

    def test_no_postgres0_in_manifests_or_examples(self):
        for path in list(BASE.glob("*.yaml")) + list((ROOT / "infra" / "kubernetes").glob("*.example.env")):
            self.assertNotIn("postgres-0", path.read_text(), str(path))

    def test_storageclass_ebs_gp3(self):
        sc = _find(self.docs, "StorageClass", "ebs-gp3")
        self.assertIsNotNone(sc)
        self.assertEqual(sc["provisioner"], "ebs.csi.aws.com")
        self.assertEqual(sc["volumeBindingMode"], "WaitForFirstConsumer")
        self.assertEqual(sc["reclaimPolicy"], "Retain")
        self.assertEqual(sc["parameters"]["encrypted"], "true")

    def test_rabbitmq_quorum_ha(self):
        sts = _find(self.docs, "StatefulSet", "rabbitmq")
        self.assertIsNotNone(sts)
        self.assertEqual(sts["spec"]["replicas"], 3)
        self.assertEqual(sts["spec"]["template"]["spec"]["topologySpreadConstraints"][0]["topologyKey"], "topology.kubernetes.io/zone")
        self.assertEqual(sts["spec"]["volumeClaimTemplates"][0]["spec"]["storageClassName"], "ebs-gp3")
        cfg = _find(self.docs, "ConfigMap", "rabbitmq-config")
        self.assertIn("default_queue_type = quorum", cfg["data"]["rabbitmq.conf"])
        self.assertIn("rabbitmq_peer_discovery_k8s", cfg["data"]["enabled_plugins"])
        self.assertIn("rabbit_peer_discovery_k8s", cfg["data"]["rabbitmq.conf"])
        self.assertIn("check_if_node_is_quorum_critical", yaml.safe_dump(sts))
        pdb = _find(self.docs, "PodDisruptionBudget", "rabbitmq")
        self.assertIsNotNone(pdb)
        self.assertEqual(pdb["spec"]["minAvailable"], 2)

    def test_redis_sentinel_ha_auth_tls(self):
        redis = _find(self.docs, "StatefulSet", "redis")
        sentinel = _find(self.docs, "StatefulSet", "redis-sentinel")
        self.assertEqual(redis["spec"]["replicas"], 3)
        self.assertEqual(sentinel["spec"]["replicas"], 3)
        self.assertEqual(redis["spec"]["volumeClaimTemplates"][0]["spec"]["storageClassName"], "ebs-gp3")
        cfg = _find(self.docs, "ConfigMap", "redis-config")
        scripts = cfg["data"]["redis-entrypoint.sh"] + cfg["data"]["redis-sentinel-entrypoint.sh"]
        for needle in ["--appendonly yes", "--appendfsync everysec", "--maxmemory-policy noeviction", "--tls-port 6379", "--requirepass", "--masterauth", "sentinel monitor mymaster", "tls-port 26379", "--tls-replication yes", "\ntls-replication yes", "sentinel resolve-hostnames yes"]:
            self.assertIn(needle, scripts)
        self.assertEqual(_find(self.docs, "PodDisruptionBudget", "redis")["spec"]["minAvailable"], 2)
        self.assertEqual(_find(self.docs, "PodDisruptionBudget", "redis-sentinel")["spec"]["minAvailable"], 2)

    def test_redis_cutover_isolated_in_overlay(self):
        k = yaml.safe_load((BASE / "kustomization.yaml").read_text())
        self.assertIn("redis-legacy.yaml", k["resources"])
        self.assertNotIn("redis.yaml", k["resources"])
        legacy = (BASE / "redis-legacy.yaml").read_text()
        self.assertIn("name: redis-legacy", legacy)
        self.assertIn("name: redis", legacy)
        overlay = ROOT / "infra" / "kubernetes" / "overlays" / "ha-redis"
        self.assertTrue((overlay / "kustomization.yaml").exists())
        self.assertTrue((overlay / "redis.yaml").exists())
        self.assertIn("../../base", (overlay / "kustomization.yaml").read_text())
        self.assertIn("redis.yaml", (overlay / "kustomization.yaml").read_text())

    def test_critical_workloads_replicas_pdb_spread(self):
        critical = {
            "control-api": 2,
            "api-gateway": 2,
            "routing": 2,
            "identity-api": 2,
            "integration-edge": 2,
            "frontend": 2,
            "jobs-worker": 3,
            "jobs-status-worker": 2,
        }
        for app, min_reps in critical.items():
            dep = _find(self.docs, "Deployment", app)
            self.assertIsNotNone(dep, app)
            self.assertGreaterEqual(dep["spec"]["replicas"], min_reps, app)
            self.assertTrue(dep["spec"]["template"]["spec"].get("topologySpreadConstraints"), app)
            pdb = _find(self.docs, "PodDisruptionBudget", app)
            self.assertIsNotNone(pdb, app)
            self.assertGreaterEqual(pdb["spec"]["minAvailable"], 1, app)

    def test_postgres_backup_cronjob_preserved(self):
        cj = _find(self.docs, "CronJob", "postgres-backup")
        self.assertIsNotNone(cj)
        self.assertEqual(cj["spec"]["schedule"], "0 3 * * *")

    def test_rds_egress_network_policy(self):
        np = _find(self.docs, "NetworkPolicy", "allow-egress-rds")
        self.assertIsNotNone(np)
        self.assertIn("10.0.0.0/16", yaml.safe_dump(np))


class TerraformHaDrStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.all_tf = "\n".join(p.read_text() for p in sorted(TF.glob("*.tf")))

    def test_network_3az_private_nat(self):
        self.assertIn('resource "aws_subnet" "public_c"', self.all_tf)
        self.assertIn('cidrsubnet("10.0.0.0/16", 8, 11 + count.index)', self.all_tf)
        self.assertIn('resource "aws_nat_gateway" "nat"', self.all_tf)
        self.assertIn("aws_route_table_association", self.all_tf)

    def test_rds_multi_az_pitr_private(self):
        import re
        rds = re.sub(r"\s+", " ", (TF / "rds.tf").read_text())
        for needle in [
            "multi_az = true",
            "publicly_accessible = false",
            "deletion_protection = true",
            "skip_final_snapshot = false",
            "storage_encrypted = true",
            "backup_retention_period = var.rds_backup_retention_period",
            'name = "linx-rds"',
            "aws_db_subnet_group",
        ]:
            self.assertIn(needle, rds)
        variables = (TF / "variables.tf").read_text()
        self.assertIn("var.rds_backup_retention_period >= 7", variables)

    def test_asg_workers_multi_az(self):
        compute = (TF / "compute.tf").read_text()
        self.assertIn('resource "aws_launch_template" "worker"', compute)
        self.assertIn('resource "aws_autoscaling_group" "worker"', compute)
        self.assertIn("aws_subnet.public_c.id", compute)

    def test_iam_ebs_csi_and_s3_restore(self):
        iam = (TF / "iam.tf").read_text()
        self.assertIn('resource "aws_iam_policy" "ebs_csi"', iam)
        self.assertIn('name        = "linx-ebs-csi"', iam)
        self.assertIn('resource "aws_iam_role_policy_attachment" "k3s_ebs_csi"', iam)
        self.assertIn("ec2:CreateVolume", iam)
        for action in [
            "ec2:DescribeInstances",
            "ec2:DescribeTags",
            "ec2:DescribeVolumeStatus",
            "ec2:CreateTags",
            "ec2:DeleteTags",
            "ec2:DisableFastSnapshotRestores",
            "kms:ReEncryptFrom",
            "kms:ReEncryptTo",
        ]:
            self.assertIn(action, iam)
        self.assertIn("PostgresRestoreS3", iam)
        self.assertIn("s3:GetObject", iam)

    def test_rds_password_gate_blocks_empty(self):
        variables = (TF / "variables.tf").read_text()
        self.assertIn("length(trimspace(var.rds_password)) >= 12", variables)
        self.assertIn("Gate ADR 0005", variables)
        rds = (TF / "rds.tf").read_text()
        self.assertIn("lifecycle", rds)
        self.assertIn("precondition", rds)
        self.assertIn("length(trimspace(var.rds_password)) >= 12", rds)

    def test_tftest_ha_dr_exists(self):
        self.assertTrue((TF / "tests" / "ha_dr.tftest.hcl").exists())
        self.assertIn("multi_az == true", "".join(p.read_text() for p in (TF / "tests").glob("*.tftest.hcl")))


class DocsScriptsTest(unittest.TestCase):
    def test_adr_0005_blocked(self):
        adr = (ROOT / "docs" / "adr" / "0005-postgres-ha-dr-rds.md").read_text()
        self.assertIn("Proposto/BLOQUEADO", adr)

    def test_runbooks_exist(self):
        for rel in [
            "docs/devops/ha-dr-runbook.md",
            "docs/devops/failover-runbook.md",
            "docs/devops/az-bound-storage-runbook.md",
            "docs/devops/backup-restore.md",
        ]:
            self.assertTrue((ROOT / rel).exists(), rel)

    def test_ha_scripts_syntax_and_safe_defaults(self):
        scripts = [
            "scripts/ha-rds-evidence.sh",
            "scripts/ha-rds-failover-test.sh",
            "scripts/ha-rds-pitr-test.sh",
            "scripts/ha-rabbitmq-quorum-test.sh",
            "scripts/ha-redis-sentinel-test.sh",
            "scripts/ha-az-failure-test.sh",
            "infra/scripts/gen-redis-certs.sh",
        ]
        for rel in scripts:
            path = ROOT / rel
            self.assertTrue(path.exists(), rel)
            result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        # scripts destrutivos exigem confirmação explícita e mostram dry-run sem ela
        for rel, marker in [
            ("scripts/ha-rds-failover-test.sh", "CONFIRM_FAILOVER"),
            ("scripts/ha-rds-pitr-test.sh", "CONFIRM_PITR_RESTORE"),
            ("scripts/ha-rabbitmq-quorum-test.sh", "CONFIRM_RABBITMQ_FAILOVER"),
            ("scripts/ha-redis-sentinel-test.sh", "CONFIRM_SENTINEL_FAILOVER"),
            ("scripts/ha-az-failure-test.sh", "CONFIRM_AZ_FAILURE"),
        ]:
            text = (ROOT / rel).read_text()
            self.assertIn(marker, text, rel)
        env = {"PATH": os.environ["PATH"]}
        dry = subprocess.run(
            ["bash", str(ROOT / "scripts/ha-rds-failover-test.sh")],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(dry.returncode, 0)
        self.assertIn("DRY-RUN", dry.stdout)

    def test_ha_scripts_cover_failover_assertions(self):
        failover = (ROOT / "scripts/ha-rds-failover-test.sh").read_text()
        for needle in ["saw_disruption", "RECOVERY_MARKER", "psql_db", "SELECT count(*)"]:
            self.assertIn(needle, failover)
        pitr = (ROOT / "scripts/ha-rds-pitr-test.sh").read_text()
        for needle in [
            "PITR_SOURCE_URL",
            "PITR_VALIDATE_URL",
            "--db-instance-class",
            "--db-subnet-group-name",
            "--vpc-security-group-ids",
            "--multi-az",
            "--no-multi-az",
            "committed_at",
            "MAX_RPO_SECONDS",
            "AFTER_MARKER",
        ]:
            self.assertIn(needle, pitr)
        redis = (ROOT / "scripts/ha-redis-sentinel-test.sh").read_text()
        for needle in ["resolve_redis_pod", "sentinel_master_host", "appendonly", "ha:sentinel:pre", "DB1", "DB2"]:
            self.assertIn(needle, redis)
        self.assertNotIn("head -n1", redis)
        rabbit = (ROOT / "scripts/ha-rabbitmq-quorum-test.sh").read_text()
        for needle in ["quorum status", "type=quorum", "replica_count=3", "confirm_delivery", "publish_confirm", "consume_marker", "x-queue-type"]:
            self.assertIn(needle, rabbit)
        self.assertNotRegex(rabbit, r"quorum_status[^\n]*\|\|\s*true")
        az = (ROOT / "scripts/ha-az-failure-test.sh").read_text()
        self.assertIn("terminate-instance-in-auto-scaling-group", az)
        self.assertIn("no-should-decrement-desired-capacity", az)
        self.assertNotIn("stop-instances", az)
        self.assertIn("get pdb", az)
        self.assertIn("PVCs EBS Pending", az)


if __name__ == "__main__":
    unittest.main()
