"""Credencial interna derivada por aplicação (#367).

Substitui o antigo token global de tenant por um segredo determinístico por
aplicação:

``APP_SERVICE_TOKEN = base64url(HMAC-SHA256(pepper, app_id))``

O container do tenant recebe apenas o token da própria aplicação (e o
``APP_ID``); um token da aplicação A nunca coincide com o da aplicação B,
mesmo que ambas usem o mesmo pepper.
"""

import base64
import hashlib
import hmac

APP_SERVICE_TOKEN_PEPPER_ENV = "APP_SERVICE_TOKEN_PEPPER"


def derive_app_service_token(app_id: str, pepper: str) -> str:
    """Deriva o token interno da aplicação a partir do ``app_id``.

    ``pepper`` é o segredo compartilhado (``APP_SERVICE_TOKEN_PEPPER``) e
    ``app_id`` é a mensagem. O resultado é base64url sem padding, adequado
    para variável de ambiente.
    """
    cleaned_app_id = (app_id or "").strip()
    if not cleaned_app_id:
        raise ValueError("app_id is required to derive the app token")
    if not pepper:
        raise ValueError("APP_SERVICE_TOKEN_PEPPER is required")

    digest = hmac.new(
        pepper.encode("utf-8"),
        cleaned_app_id.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def app_service_token_matches(
    provided_token: str,
    app_id: str,
    pepper: str,
) -> bool:
    """Compara em tempo constante ``provided_token`` com o derivado do app."""
    if not provided_token or not pepper:
        return False
    try:
        expected = derive_app_service_token(app_id, pepper)
    except ValueError:
        return False
    return hmac.compare_digest(
        provided_token.encode("utf-8"), expected.encode("utf-8")
    )
