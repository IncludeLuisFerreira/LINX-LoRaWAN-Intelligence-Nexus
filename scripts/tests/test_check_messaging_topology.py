import tempfile
import unittest
from pathlib import Path

from scripts.check_messaging_topology import validate

BASE_OK = """
services:
  rabbitmq:
    image: rabbitmq:3-management-alpine
networks:
  linx-network:
    external: true
    name: ${LINX_NETWORK:-linx-network}
"""


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class ValidateTests(unittest.TestCase):
    def test_accepts_single_broker_in_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "infra/docker-compose.base.yml", BASE_OK)
            _write(root, "deploy/docker-compose.yml", "services:\n  db: {}\n")
            self.assertEqual(validate(root), [])

    def test_rejects_two_broker_definitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "infra/docker-compose.base.yml", BASE_OK)
            _write(
                root,
                "deploy/docker-compose.yml",
                "services:\n  rabbitmq:\n    image: rabbitmq:3-management\n",
            )
            self.assertTrue(
                any("rabbitmq_duplicata" in v for v in validate(root))
            )

    def test_rejects_broker_outside_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                root,
                "linx_core/docker-compose.yml",
                "services:\n"
                "  rabbitmq:\n"
                "    image: rabbitmq:3-management-alpine\n",
            )
            self.assertTrue(
                any("rabbitmq_not_in_base" in v for v in validate(root))
            )

    def test_rejects_default_credentials_in_app_compose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "infra/docker-compose.base.yml", BASE_OK)
            _write(
                root,
                "deploy/docker-compose.yml",
                "services:\n"
                "  routing:\n"
                "    environment:\n"
                "      - RABBIT_URL=amqp://${RABBITMQ_DEFAULT_USER}:x@rabbitmq:5672/\n",
            )
            self.assertTrue(
                any(
                    "rabbitmq_credencial_default" in v
                    for v in validate(root)
                )
            )

    def test_accepts_override_with_compose_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "infra/docker-compose.base.yml", BASE_OK)
            _write(
                root,
                "tests/integration/telemetry/docker-compose.override.yml",
                "services:\n"
                "  rabbitmq:\n"
                "    ports: !override\n"
                '      - "127.0.0.1:5673:5672"\n',
            )
            self.assertEqual(validate(root), [])

class RepositoryTest(unittest.TestCase):
    def test_repository_has_single_broker(self):
        root = Path(__file__).resolve().parents[2]
        self.assertEqual(validate(root), [])

if __name__ == "__main__":
    unittest.main()


MINIMAL_MQTT_COMPOSE = """
services:
  mosquitto:
    image: eclipse-mosquitto:2
    ports: ["127.0.0.1:${MQTT_HOST_PORT:-8883}:8883"]
    depends_on:
      mosquitto-init: {condition: service_completed_successfully}
      mosquitto-dynsec-init: {condition: service_completed_successfully}
    networks: [linx-network]
  mosquitto-init:
    image: eclipse-mosquitto:2
  mosquitto-dynsec-init:
    image: eclipse-mosquitto:2
  chirpstack:
    image: chirpstack/chirpstack:4
    environment:
      - MQTT_BROKER_HOST=mosquitto
    depends_on: [mosquitto]
  chirpstack-gateway-bridge:
    image: chirpstack/chirpstack-gateway-bridge:4
    environment:
      - INTEGRATION__MQTT__AUTH__GENERIC__PASSWORD=${MQTT_CHIRPSTACK_PASSWORD}
    depends_on: [mosquitto]
"""

VALID_MOSQUITTO_CONF = """
listener 8883
allow_anonymous false
"""


class MqttIngressTopologyTests(unittest.TestCase):
    def _root(self, tmp: str, compose: str, conf: str) -> Path:
        root = Path(tmp)
        _write(root, "infra/docker-compose.base.yml", BASE_OK)
        _write(root, "infra/docker-compose.yml", compose)
        _write(root, "infra/configuration/mosquitto/config/mosquitto.conf", conf)
        return root

    def test_accepts_tls_ingress_topology(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp, MINIMAL_MQTT_COMPOSE, VALID_MOSQUITTO_CONF)
            self.assertEqual(validate(root), [])

    def test_rejects_plaintext_1883(self):
        with tempfile.TemporaryDirectory() as tmp:
            compose = MINIMAL_MQTT_COMPOSE.replace(
                '"127.0.0.1:${MQTT_HOST_PORT:-8883}:8883"',
                '"127.0.0.1:1883:1883"',
            )
            root = self._root(tmp, compose, VALID_MOSQUITTO_CONF)
            self.assertTrue(
                any("mqtt_plaintext" in v or "mqtt_porta_tls" in v for v in validate(root))
            )

    def test_rejects_missing_bridge(self):
        with tempfile.TemporaryDirectory() as tmp:
            compose = MINIMAL_MQTT_COMPOSE.replace(
                "  chirpstack-gateway-bridge:\n"
                "    image: chirpstack/chirpstack-gateway-bridge:4\n"
                "    environment:\n"
                "      - INTEGRATION__MQTT__AUTH__GENERIC__PASSWORD=${MQTT_CHIRPSTACK_PASSWORD}\n"
                "    depends_on: [mosquitto]\n",
                "",
            )
            root = self._root(tmp, compose, VALID_MOSQUITTO_CONF)
            self.assertTrue(
                any("mqtt_servico_ausente" in v for v in validate(root))
            )
