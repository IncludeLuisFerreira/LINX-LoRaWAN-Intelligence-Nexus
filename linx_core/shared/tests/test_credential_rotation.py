from datetime import datetime, timedelta, timezone

import pytest

from linx_shared.core.mqtt import derive_mqtt_tenant_password
from linx_shared.core.rabbitmq import (
    build_tenant_rabbit_url,
    derive_tenant_password,
)
from linx_shared.security.credential_rotation import (
    CREDENTIAL_APP_SERVICE_TOKEN,
    CREDENTIAL_MQTT,
    CREDENTIAL_RABBITMQ,
    CredentialKeyringError,
    credential_role_name,
    credential_username,
    derive_credential,
    parse_dynsec_response,
    parse_rabbitmq_url,
    parse_secret_keyring,
    resolve_keyring_secret,
    token_fingerprint,
    verify_app_service_token_rotation,
)
from linx_shared.security.secrets import (
    app_service_token_matches,
    derive_app_service_token,
)

APP = "3d7f1a8e-3f4b-4f0a-9b7c-2e1d9a8b7c6d"
SECRET = "vector-secret"

# Vetores literais congelados (byte-a-byte). v1 nunca pode mudar.
RABBIT_V1 = "T45dEXV0e_8U2BcGE6_x5ZDr9vq5rKVoi2Z5AF1D"
RABBIT_V2 = "1gl-ovj8zLmStVFLPY8bmCxgtHJ7A_SylnFqVaMu"
MQTT_V1 = "0c10ary9QZ9SFqP8p5JU7RrdWaEV-gLWEBiz6yAS"
MQTT_V2 = "XtXwmZM5ka6hkbVoyB-tG6bYbRI7_CiEt91tCMDr"
TOKEN_V1 = "T45dEXV0e_8U2BcGE6_x5ZDr9vq5rKVoi2Z5AF1Du6E"
TOKEN_V2 = "8VPaYB2jkaxq_SldTA59Z_ri2SVAPLmk-CMO_hRbxVg"


def test_v1_vectors_are_frozen_per_type():
    assert derive_tenant_password(APP, SECRET, version=1) == RABBIT_V1
    assert derive_mqtt_tenant_password(APP, SECRET, version=1) == MQTT_V1
    assert derive_app_service_token(APP, SECRET, version=1) == TOKEN_V1
    # default continua sendo v1 (compatibilidade).
    assert derive_tenant_password(APP, SECRET) == RABBIT_V1
    assert derive_mqtt_tenant_password(APP, SECRET) == MQTT_V1
    assert derive_app_service_token(APP, SECRET) == TOKEN_V1


def test_v2_vectors_are_frozen_per_type():
    assert derive_tenant_password(APP, SECRET, version=2) == RABBIT_V2
    assert derive_mqtt_tenant_password(APP, SECRET, version=2) == MQTT_V2
    assert derive_app_service_token(APP, SECRET, version=2) == TOKEN_V2


def test_v2_vectors_use_domain_per_type_and_lengths():
    assert derive_credential(CREDENTIAL_RABBITMQ, APP, SECRET, 2) == RABBIT_V2
    assert derive_credential(CREDENTIAL_MQTT, APP, SECRET, 2) == MQTT_V2
    assert (
        derive_credential(CREDENTIAL_APP_SERVICE_TOKEN, APP, SECRET, 2)
        == TOKEN_V2
    )
    assert len(RABBIT_V2) == 40
    assert len(MQTT_V2) == 40
    assert len(TOKEN_V2) == 43
    assert len({RABBIT_V2, MQTT_V2, TOKEN_V2}) == 3


def test_username_and_role_versions_keep_legacy_v1():
    assert credential_username(CREDENTIAL_RABBITMQ, "app-1", 1) == (
        "tenant.app-1"
    )
    assert credential_username(CREDENTIAL_RABBITMQ, "app-1", 2) == (
        "tenant.app-1.v2"
    )
    assert credential_username(CREDENTIAL_MQTT, "app-1", 1) == (
        "linx_tenant.app-1"
    )
    assert credential_username(CREDENTIAL_MQTT, "app-1", 3) == (
        "linx_tenant.app-1.v3"
    )
    assert credential_role_name(CREDENTIAL_MQTT, "app-1", 1) == (
        "tenant-app-1"
    )
    assert credential_role_name(CREDENTIAL_MQTT, "app-1", 3) == (
        "tenant-app-1.v3"
    )


def test_build_tenant_rabbit_url_versioned_uses_versioned_user_and_password():
    url = build_tenant_rabbit_url(
        APP, SECRET, host="rabbitmq:5672", vhost="/", version=2
    )
    assert url == f"amqp://tenant.{APP}.v2:{RABBIT_V2}@rabbitmq:5672/%2F"
    parsed = parse_rabbitmq_url(url)
    assert parsed.username == f"tenant.{APP}.v2"
    assert parsed.password == RABBIT_V2
    assert parsed.host == "rabbitmq"
    assert parsed.port == 5672
    assert parsed.vhost == "/"


def test_parse_keyring_json_and_pairs():
    assert parse_secret_keyring('{"1":"a","2":"b"}') == {1: "a", 2: "b"}
    assert parse_secret_keyring("1=one; v2:two\n3=three") == {
        1: "one",
        2: "two",
        3: "three",
    }
    assert parse_secret_keyring("") == {}
    with pytest.raises(CredentialKeyringError):
        parse_secret_keyring("sem-igual")
    with pytest.raises(CredentialKeyringError):
        parse_secret_keyring('{"x":"a"}')
    with pytest.raises(CredentialKeyringError):
        parse_secret_keyring('{"2":""}')


def test_resolve_keyring_secret_uses_fallback_only_for_v0_v1():
    entries = {2: "new"}
    assert resolve_keyring_secret(entries, 1, fallback_secret="old") == "old"
    assert resolve_keyring_secret(entries, 0, fallback_secret="old") == "old"
    assert resolve_keyring_secret(entries, 2, fallback_secret="old") == "new"
    with pytest.raises(CredentialKeyringError):
        resolve_keyring_secret(entries, 3, fallback_secret="old")
    with pytest.raises(CredentialKeyringError):
        resolve_keyring_secret({}, 1, fallback_secret="")


def test_keyring_errors_never_echo_secret_values(caplog):
    secret = "super-secret-keyring-value-0123456789"
    with pytest.raises(CredentialKeyringError) as exc_info:
        parse_secret_keyring(f"entrada-invalida-{secret}")
    assert secret not in str(exc_info.value)
    with pytest.raises(CredentialKeyringError) as exc_info:
        parse_secret_keyring('{"' + secret + '":"x"}')
    assert secret not in str(exc_info.value)
    with pytest.raises(CredentialKeyringError) as exc_info:
        resolve_keyring_secret({2: "outro"}, 3, fallback_secret=secret)
    assert secret not in str(exc_info.value)
    assert secret not in caplog.text


def test_parse_rabbitmq_url_rejects_malformed_without_blurring():
    for bad in (
        "",
        "http://user:pass@host/",
        "amqp://host/",
        "amqp://user@host/",
        "amqp://user:pass@/",
        "amqp://user:pass@host:notaport/",
    ):
        with pytest.raises(ValueError):
            parse_rabbitmq_url(bad)
    parsed = parse_rabbitmq_url("amqps://u:p%40x@host:5671/linx")
    assert parsed.password == "p@x"
    assert parsed.vhost == "linx"
    assert parsed.scheme == "amqps"


def test_parse_dynsec_response_rejects_unknown_errors():
    parse_dynsec_response({})
    parse_dynsec_response({"error": "Client already exists"})
    parse_dynsec_response({"error": "Role does not exist"})
    with pytest.raises(ValueError, match="createClient: Not authorized"):
        parse_dynsec_response(
            {"error": "Not authorized"}, command="createClient"
        )


def test_app_token_grace_accepts_previous_until_grace_until():
    now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
    old_token = derive_app_service_token(APP, "old-pepper", version=1)
    new_token = derive_app_service_token(APP, "new-pepper", version=2)
    grace = now + timedelta(minutes=10)

    assert verify_app_service_token_rotation(
        new_token,
        APP,
        current_pepper="new-pepper",
        current_version=2,
        previous_pepper="old-pepper",
        previous_version=1,
        grace_until=grace,
        now=now,
    )
    assert verify_app_service_token_rotation(
        old_token,
        APP,
        current_pepper="new-pepper",
        current_version=2,
        previous_pepper="old-pepper",
        previous_version=1,
        grace_until=grace,
        now=now,
    )
    assert not verify_app_service_token_rotation(
        old_token,
        APP,
        current_pepper="new-pepper",
        current_version=2,
        previous_pepper="old-pepper",
        previous_version=1,
        grace_until=grace,
        now=grace,
    )
    assert not verify_app_service_token_rotation(
        old_token,
        APP,
        current_pepper="new-pepper",
        current_version=2,
        previous_pepper="old-pepper",
        previous_version=1,
        grace_until=grace,
        now=grace + timedelta(seconds=1),
    )


def test_app_service_token_matches_versioned():
    token_v2 = derive_app_service_token(APP, "p", version=2)
    assert app_service_token_matches(token_v2, APP, "p", version=2)
    assert not app_service_token_matches(token_v2, APP, "p", version=1)


def test_token_fingerprint_is_stable_sha256():
    assert token_fingerprint("abc") == token_fingerprint("abc")
    assert token_fingerprint("abc") != token_fingerprint("abd")
    assert len(token_fingerprint("abc")) == 64
