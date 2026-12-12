"""Fakes compartilhados dos testes do integration-edge."""

from __future__ import annotations

import httpx
from linx_shared.api_keys import generate_api_key, key_prefix_from_key

from integration_edge.cache import CredentialCache

APP_A = "11111111-1111-1111-1111-111111111111"
APP_B = "22222222-2222-2222-2222-222222222222"
CREDENTIAL_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


def credential(
    app_id: str = APP_A,
    credential_id: str = CREDENTIAL_A,
    scopes: list[str] | None = None,
) -> dict:
    return {
        "credential_id": credential_id,
        "application_id": app_id,
        "scopes": scopes if scopes is not None else ["apps:read"],
        "expires_at": None,
    }


def seed_credential(redis_client, key: str, cred: dict) -> None:
    CredentialCache(client=redis_client).set(key_prefix_from_key(key), cred)


def new_key_and_credential(
    redis_client,
    app_id: str = APP_A,
    scopes: list[str] | None = None,
) -> tuple[str, dict]:
    key = generate_api_key()
    cred = credential(app_id=app_id, scopes=scopes)
    seed_credential(redis_client, key, cred)
    return key, cred


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        chunks: list[bytes] | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers = httpx.Headers(
            headers or {"content-type": "application/json"}
        )
        self._chunks = chunks if chunks is not None else [b'{"ok": true}']
        self.closed = False
        self.started = False

    async def aiter_raw(self):
        self.started = True
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


class FakeUpstreamClient:
    """Cliente httpx fake que registra o que o proxy enviaria."""

    def __init__(self, response: FakeResponse | None = None) -> None:
        self.response = response or FakeResponse()
        self.requests: list[httpx.Request] = []
        self.stream_flags: list[bool] = []

    def build_request(
        self, method, url, headers=None, content=None, timeout=None
    ):
        request = httpx.Request(method, url, headers=headers, content=content)
        self.requests.append(request)
        return request

    async def send(self, request, stream: bool = False):
        self.stream_flags.append(stream)
        return self.response

    async def post(self, url, **kwargs):  # pragma: no cover - não usado
        raise AssertionError("auth deveria usar o cache nos testes de proxy")


class FailingUpstreamClient(FakeUpstreamClient):
    async def send(self, request, stream: bool = False):
        self.requests.append(request)
        raise httpx.ConnectError("upstream down")
