import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
JWT_ASSIGNMENT = re.compile(r"^JWT_PRIVATE_KEY=", re.MULTILINE)


def test_jwt_private_key_is_not_in_shared_env_files():
    assert not JWT_ASSIGNMENT.search(
        (REPO_ROOT / "linx_core/.env.example").read_text()
    )
    assert not JWT_ASSIGNMENT.search(
        (REPO_ROOT / "infra/kubernetes/linx-secrets.example.env").read_text()
    )
    assert JWT_ASSIGNMENT.search(
        (REPO_ROOT / "linx_core/identity_api.env.example").read_text()
    )
    assert JWT_ASSIGNMENT.search(
        (
            REPO_ROOT / "infra/kubernetes/linx-jwt-secret.example.env"
        ).read_text()
    )


def test_identity_manifest_scopes_jwt_secret_to_main_container():
    manifest = (
        REPO_ROOT / "infra/kubernetes/base/identity-api.yaml"
    ).read_text()

    assert manifest.count("name: linx-jwt-secret") == 1
    assert manifest.index("name: linx-jwt-secret") > manifest.index(
        "containers:"
    )
    assert manifest.index("name: linx-jwt-secret") < manifest.index(
        "readinessProbe:"
    )


def test_compose_only_identity_api_reads_dedicated_env_file():
    compose = (REPO_ROOT / "linx_core/docker-compose.yml").read_text()

    assert compose.count("identity_api.env") == 1
