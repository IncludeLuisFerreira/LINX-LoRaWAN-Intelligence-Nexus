import shutil
import tempfile
import unittest
from pathlib import Path

from scripts.check_mqtt_ingress_k8s import validate

REPO = Path(__file__).resolve().parents[2]


def _copy_repo_subset(dst: Path) -> None:
    shutil.copytree(REPO / "infra/kubernetes", dst / "infra/kubernetes")
    shutil.copytree(
        REPO / "infra/configuration/chirpstack-gateway-bridge",
        dst / "infra/configuration/chirpstack-gateway-bridge",
    )
    shutil.copy2(REPO / ".gitignore", dst / ".gitignore")


class MqttIngressK8sTests(unittest.TestCase):
    def test_repository_is_valid(self):
        self.assertEqual(validate(REPO), [])

    def test_rejects_redis_without_chirpstack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_repo_subset(root)
            path = root / "infra/kubernetes/base/network-policies-allowlist.yaml"
            path.write_text(path.read_text().replace("- app: chirpstack\n            ports:\n              protocol: TCP\n              port: 6379", ""))
            # mutation robusta: remove policy allow-ingress-redis inteira
            import yaml
            docs = [d for d in yaml.safe_load_all(path.read_text()) if d]
            docs = [d for d in docs if d["metadata"]["name"] != "allow-ingress-redis"]
            path.write_text(yaml.safe_dump_all(docs, sort_keys=False))
            self.assertTrue(any("np_redis_sem_chirpstack" in v for v in validate(root)))

    def test_rejects_truncated_basicstation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_repo_subset(root)
            path = root / "infra/kubernetes/base/chirpstack-gateway-bridge.yaml"
            text = path.read_text()
            path.write_text(text.replace("multi_sf", "multi"))
            self.assertTrue(any("basicstation" in v for v in validate(root)))

    def test_rejects_shared_secret_and_missing_gitignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_repo_subset(root)
            boot = root / "infra/kubernetes/base/rabbitmq-routing-bootstrap.yaml"
            text = boot.read_text().replace(
                "rabbitmq-bootstrap-secrets", "linx-secrets"
            )
            boot.write_text(text)
            gi = root / ".gitignore"
            gi.write_text(gi.read_text().replace(
                "infra/kubernetes/routing-secrets.env\n", ""
            ))
            violations = validate(root)
            self.assertTrue(any("bootstrap_secret_refs" in v for v in violations))
            self.assertTrue(any("gitignore_secret" in v for v in violations))

    def test_rejects_default_deny_in_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _copy_repo_subset(root)
            kust = root / "infra/kubernetes/base/kustomization.yaml"
            kust.write_text(kust.read_text() + "  - network-policies-default-deny.yaml\n")
            self.assertTrue(any("np_default_deny_no_base" in v for v in validate(root)))


if __name__ == "__main__":
    unittest.main()
