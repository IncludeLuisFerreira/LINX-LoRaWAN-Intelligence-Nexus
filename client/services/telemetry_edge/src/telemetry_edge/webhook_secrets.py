"""Envelope encryption de segredos de webhook (#448).

O blob guardado em ``webhook_endpoints.secret`` é versionado:

``v2|<provider>|<key_id>|<wrapped_dek>|<nonce>|<ciphertext>``

Cada segredo usa um DEK AES-256 único, envolvido por AWS KMS
(``GenerateDataKey``/``Decrypt``) ou, apenas quando explicitamente permitido
em dev/test, por uma chave local. O AES-256-GCM usa AAD
``<app_id>:<webhook_id>:<secret_version>``, então copiar o ciphertext para
outro endpoint/app/versão falha na autenticação.

Linhas legadas (plaintext UTF-8, sem prefixo) e envelopes antigos ``v1|...``
continuam legíveis para migração lazy. Nunca logue plaintext nem ciphertext.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from linx_shared.security.secrets import (
    SecretEncryptionError,
    decrypt_secret,
    load_secret_encryption_key,
)

ENVELOPE_VERSION = "v2"
PROVIDER_KMS = "kms"
PROVIDER_LOCAL = "local"
NONCE_SIZE = 12
DEK_SIZE = 32
DEFAULT_ROTATION_WINDOW_SECONDS = 86400


class WebhookSecretError(SecretEncryptionError):
    """Falha ao proteger/recuperar o segredo de um webhook."""


class SecretKeyProvider(Protocol):
    name: str

    def wrap_dek(self, key_id: str | None) -> tuple[bytes, bytes, str]:
        """Gera DEK e devolve ``(plaintext_dek, wrapped_dek, key_id)``."""

    def unwrap_dek(self, wrapped_dek: bytes, key_id: str) -> bytes:
        """Recupera o DEK a partir do blob envolvido."""


class KmsApi(Protocol):
    def generate_data_key(self, **kwargs: Any) -> dict[str, Any]: ...

    def decrypt(self, **kwargs: Any) -> dict[str, Any]: ...


class KmsKeyProvider:
    """Envolve DEK com AWS KMS; qualquer erro é fail-closed."""

    name = PROVIDER_KMS

    def __init__(self, key_id: str, client: KmsApi | None = None) -> None:
        if not (key_id or "").strip():
            raise WebhookSecretError("KMS key id is required")
        self._key_id = key_id.strip()
        self._client = client

    def _kms(self) -> KmsApi:
        if self._client is None:
            try:
                import boto3  # type: ignore[import-not-found]
            except ImportError as exc:  # pragma: no cover - ambiente real
                raise WebhookSecretError(
                    "boto3 é obrigatório para KMS de segredo de webhook"
                ) from exc
            self._client = boto3.client("kms")
        return self._client

    def wrap_dek(self, key_id: str | None = None) -> tuple[bytes, bytes, str]:
        target = key_id or self._key_id
        try:
            response = self._kms().generate_data_key(
                KeyId=target, KeySpec="AES_256"
            )
            plaintext = bytes(response["Plaintext"])
            wrapped = bytes(response["CiphertextBlob"])
        except Exception as exc:  # noqa: BLE001
            raise WebhookSecretError(
                "não foi possível gerar DEK no KMS"
            ) from exc
        if len(plaintext) != DEK_SIZE:
            raise WebhookSecretError("KMS retornou DEK com tamanho inválido")
        return plaintext, wrapped, target

    def unwrap_dek(self, wrapped_dek: bytes, key_id: str) -> bytes:
        try:
            response = self._kms().decrypt(
                KeyId=key_id, CiphertextBlob=wrapped_dek
            )
            plaintext = bytes(response["Plaintext"])
        except Exception as exc:  # noqa: BLE001
            raise WebhookSecretError(
                "não foi possível descriptografar DEK no KMS"
            ) from exc
        if len(plaintext) != DEK_SIZE:
            raise WebhookSecretError("KMS retornou DEK com tamanho inválido")
        return plaintext


class LocalKeyProvider:
    """Fallback local explícito (dev/test), nunca usado se KMS configurado."""

    name = PROVIDER_LOCAL

    def __init__(self, key: bytes, key_id: str = "local") -> None:
        if len(key) != 32:
            raise WebhookSecretError("chave local deve ter 32 bytes")
        self._key = key
        self._key_id = key_id

    @property
    def key_id(self) -> str:
        return f"{self._key_id}:{hashlib.sha256(self._key).hexdigest()[:16]}"

    def wrap_dek(self, key_id: str | None = None) -> tuple[bytes, bytes, str]:
        dek = os.urandom(DEK_SIZE)
        nonce = secrets.token_bytes(NONCE_SIZE)
        wrapped = nonce + AESGCM(self._key).encrypt(nonce, dek, None)
        return dek, wrapped, key_id or self.key_id

    def unwrap_dek(self, wrapped_dek: bytes, key_id: str) -> bytes:
        try:
            nonce = wrapped_dek[:NONCE_SIZE]
            ciphertext = wrapped_dek[NONCE_SIZE:]
            return AESGCM(self._key).decrypt(nonce, ciphertext, None)
        except (InvalidTag, ValueError):
            raise WebhookSecretError(
                "falha ao desembrulhar DEK local"
            ) from None


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _aad(app_id: str, webhook_id: str, version: int) -> bytes:
    return f"{app_id}:{webhook_id}:{version}".encode("utf-8")


@dataclass(frozen=True)
class EncryptedSecret:
    blob: bytes
    provider: str
    key_id: str
    version: int


class SecretCipher:
    """Cifra/decifra segredos de webhook com provider único e fail-closed."""

    def __init__(
        self,
        provider: SecretKeyProvider,
        *,
        legacy_local_key: bytes | None = None,
    ) -> None:
        self._provider = provider
        self._legacy_local_key = legacy_local_key
        if provider.name == PROVIDER_LOCAL:
            self._legacy_local_key = getattr(
                provider, "_key", legacy_local_key
            )

    @property
    def provider_name(self) -> str:
        return self._provider.name

    def encrypt(
        self,
        plaintext: bytes,
        *,
        app_id: str,
        webhook_id: str,
        version: int = 1,
    ) -> EncryptedSecret:
        if not isinstance(plaintext, (bytes, bytearray)):
            raise WebhookSecretError("secret plaintext must be bytes")
        dek, wrapped, key_id = self._provider.wrap_dek(None)
        nonce = secrets.token_bytes(NONCE_SIZE)
        try:
            ciphertext = AESGCM(dek).encrypt(
                nonce,
                bytes(plaintext),
                _aad(app_id, webhook_id, version),
            )
        finally:
            dek = b""
        envelope = (
            f"{ENVELOPE_VERSION}|{self._provider.name}|{key_id}|"
            f"{_b64e(wrapped)}|{_b64e(nonce)}|{_b64e(ciphertext)}"
        )
        return EncryptedSecret(
            blob=envelope.encode("utf-8"),
            provider=self._provider.name,
            key_id=key_id,
            version=version,
        )

    def decrypt(
        self,
        blob: bytes,
        *,
        app_id: str,
        webhook_id: str,
        version: int = 1,
        key_id: str | None = None,
        provider: str | None = None,
    ) -> bytes:
        if not isinstance(blob, (bytes, bytearray)):
            raise WebhookSecretError("secret blob must be bytes")
        data = bytes(blob)
        if data.startswith(b"v2|"):
            return self._decrypt_v2(
                data.decode("utf-8"),
                app_id=app_id,
                webhook_id=webhook_id,
                version=version,
            )
        if data.startswith(b"v1|"):
            if self._legacy_local_key is None:
                raise WebhookSecretError(
                    "chave local legada ausente para envelope v1"
                )
            try:
                return decrypt_secret(
                    data.decode("utf-8"), self._legacy_local_key
                ).encode("utf-8")
            except SecretEncryptionError as exc:
                raise WebhookSecretError(str(exc)) from exc
        # Linha legada: plaintext UTF-8 gravado antes do envelope v2.
        return data

    def _decrypt_v2(
        self,
        envelope: str,
        *,
        app_id: str,
        webhook_id: str,
        version: int,
    ) -> bytes:
        parts = envelope.split("|")
        if len(parts) != 6:
            raise WebhookSecretError("envelope de segredo inválido")
        (
            version_tag,
            stored_provider,
            stored_key_id,
            wrapped_t,
            nonce_t,
            ct_t,
        ) = parts
        if version_tag != ENVELOPE_VERSION:
            raise WebhookSecretError("versão de envelope não suportada")
        if stored_provider != self._provider.name:
            raise WebhookSecretError(
                "provider do envelope não corresponde ao configurado"
            )
        try:
            wrapped = _b64d(wrapped_t)
            nonce = _b64d(nonce_t)
            ciphertext = _b64d(ct_t)
        except (binascii.Error, ValueError, UnicodeEncodeError):
            raise WebhookSecretError(
                "envelope de segredo corrompido"
            ) from None
        dek = self._provider.unwrap_dek(wrapped, stored_key_id)
        try:
            return AESGCM(dek).decrypt(
                nonce, ciphertext, _aad(app_id, webhook_id, version)
            )
        except (InvalidTag, ValueError):
            raise WebhookSecretError(
                "falha ao descriptografar segredo (AAD/chave inválidos)"
            ) from None
        finally:
            dek = b""

    def is_legacy(self, blob: bytes) -> bool:
        data = bytes(blob)
        return not (data.startswith(b"v2|") or data.startswith(b"v1|"))


def build_secret_cipher(settings: Any) -> SecretCipher:
    """Constrói o cipher a partir das settings; falha fechado.

    - ``WEBHOOK_SECRET_KMS_KEY_ID`` definido => somente KMS. Qualquer
      indisponibilidade ou ausência de CMK impede o uso (sem fallback).
    - Sem KMS => fallback local só se ``WEBHOOK_SECRET_ALLOW_LOCAL_FALLBACK``
      for explicitamente verdadeiro e ``LINX_ENCRYPTION_KEY`` existir.
    """
    kms_key_id = (
        getattr(settings, "webhook_secret_kms_key_id", "") or ""
    ).strip()
    legacy_key: bytes | None = None
    raw_legacy = (getattr(settings, "linx_encryption_key", "") or "").strip()
    if raw_legacy:
        try:
            legacy_key = load_secret_encryption_key(raw_legacy)
        except SecretEncryptionError:
            legacy_key = None
    if kms_key_id:
        kms_client = getattr(settings, "webhook_secret_kms_client", None)
        return SecretCipher(
            KmsKeyProvider(kms_key_id, client=kms_client),
            legacy_local_key=legacy_key,
        )
    allow_local = bool(
        getattr(settings, "webhook_secret_allow_local_fallback", False)
    )
    if not allow_local:
        raise WebhookSecretError(
            "KMS de segredo de webhook não configurado; fallback local "
            "exige WEBHOOK_SECRET_ALLOW_LOCAL_FALLBACK=true (dev/test)"
        )
    raw_key = (getattr(settings, "linx_encryption_key", "") or "").strip()
    if not raw_key:
        raise WebhookSecretError(
            "LINX_ENCRYPTION_KEY é obrigatória no fallback local explícito"
        )
    local_key = load_secret_encryption_key(raw_key)
    return SecretCipher(
        LocalKeyProvider(local_key), legacy_local_key=local_key
    )


def generate_webhook_secret() -> str:
    return f"whsec_{secrets.token_urlsafe(32)}"


def rotation_expires_at(
    now: datetime | None = None,
    window_seconds: int = DEFAULT_ROTATION_WINDOW_SECONDS,
) -> datetime:
    reference = now or datetime.now(timezone.utc)
    return reference + timedelta(seconds=max(int(window_seconds), 1))
