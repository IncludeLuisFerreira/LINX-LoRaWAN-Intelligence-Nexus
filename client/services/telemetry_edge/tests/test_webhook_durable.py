"""Testes de fila durável, reaper, DLQ, retry, replay e segredos (#448)."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
import redis.asyncio as redis_asyncio
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from linx_shared.security.secrets import encrypt_secret

from telemetry_edge.webhook_admin import SecretRotationConflict
from telemetry_edge.webhook_delivery import (
    DeliveryRecord,
    WebhookDeliveryService,
    sign_payload,
    verify_signature,
)
from telemetry_edge.webhook_dispatch import (
    WebhookDispatcher,
    WebhookWorker,
)
from telemetry_edge.webhook_queue import (
    METRICS,
    QueueEnvelope,
    RedisWebhookQueue,
    consumers_key,
    lease_key,
    make_envelope,
    processing_key,
    queue_key,
    reset_metrics,
    retry_key,
)
from telemetry_edge.webhook_retry import (
    RedisRetryQueue,
    RetryEntry,
)
from telemetry_edge.webhook_secrets import (
    WebhookSecretError,
    build_secret_cipher,
)


def _redis_candidates() -> list[str]:
    values = []
    for var in ("TELEMETRY_TEST_REDIS_URL", "REDIS_TEST_URL", "REDIS_URL"):
        raw = (os.getenv(var) or "").strip()
        if raw:
            values.append(raw)
    values.extend(["redis://localhost:6379/0", "redis://localhost:53125/0"])
    return values


async def _redis_client():
    for url in _redis_candidates():
        client = redis_asyncio.Redis.from_url(
            url, decode_responses=True, socket_connect_timeout=1
        )
        try:
            await client.ping()
            return client, url
        except Exception:
            await client.aclose()
    pytest.skip("Redis indisponível para testes de fila durável")


@pytest.fixture
async def redis_client():
    client, _ = await _redis_client()
    await client.flushdb()
    reset_metrics()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _queue(client, clock: FakeClock, **overrides) -> RedisWebhookQueue:
    params = dict(
        max_length=100,
        dlq_max_length=100,
        max_age_seconds=3600,
        lease_ttl_seconds=10,
        consumer_ttl_seconds=10,
        max_attempts=3,
        now_factory=clock,
    )
    params.update(overrides)
    return RedisWebhookQueue(client, **params)  # type: ignore[arg-type]


def _envelope(app_id: str, event: dict, clock: FakeClock) -> QueueEnvelope:
    return make_envelope(app_id, event, now=clock.now)


async def test_claim_lease_ack_atomic_and_token_guard(redis_client):
    clock = FakeClock()
    q = _queue(redis_client, clock)
    app = "app-a"
    await q.register_consumer(app, "c1")
    await q.enqueue(
        _envelope(app, {"event_type": "up", "dev_eui": "abc"}, clock)
    )
    env = await q.claim(app, "c1", "tok-1")
    assert env is not None
    lease = await q.lease_info(app, env.delivery_id)
    assert lease["token"] == "tok-1"
    assert lease["attempt"] == "1"
    assert lease["state"] == "inflight"
    # Processing guarda o envelope imutável, sem alterar o original.
    processing = await redis_client.lrange(processing_key(app, "c1"), 0, -1)
    assert len(processing) == 1
    assert (
        QueueEnvelope.from_json(processing[0]).delivery_id == env.delivery_id
    )
    # Token errado não remove.
    assert await q.ack(app, "c1", env.delivery_id, "wrong") is False
    assert await redis_client.llen(processing_key(app, "c1")) == 1
    assert await q.ack(app, "c1", env.delivery_id, "tok-1") is True
    assert await redis_client.llen(processing_key(app, "c1")) == 0
    assert await redis_client.exists(lease_key(app, env.delivery_id)) == 0


async def test_reaper_never_removes_renewed_lease(redis_client):
    clock = FakeClock()
    q = _queue(redis_client, clock, lease_ttl_seconds=10)
    app = "app-a"
    await q.enqueue(_envelope(app, {"event_type": "up"}, clock))
    env = await q.claim(app, "c1", "tok")
    clock.advance(8)
    assert await q.extend_lease(app, env.delivery_id, "tok") is True
    clock.advance(5)  # 13s desde claim, mas 5s desde renovação
    requeued, dead = await q.reap(app, "c1")
    assert (requeued, dead) == (0, 0)
    assert await redis_client.llen(processing_key(app, "c1")) == 1
    lease = await q.lease_info(app, env.delivery_id)
    assert lease["token"] == "tok"
    assert lease["state"] == "inflight"
    assert float(lease["expires_at"]) == pytest.approx(clock.now + 5)
    # Token errado não renova nem ressuscita após expirar.
    assert await q.extend_lease(app, env.delivery_id, "bad") is False
    clock.advance(6)
    requeued, dead = await q.reap(app, "c1")
    assert (requeued, dead) == (1, 0)
    lease = await q.lease_info(app, env.delivery_id)
    assert lease["state"] == "queued"
    assert await q.extend_lease(app, env.delivery_id, "tok") is False


async def test_lease_missing_treated_expired_and_requeued(redis_client):
    clock = FakeClock()
    q = _queue(redis_client, clock)
    app = "app-a"
    await q.enqueue(_envelope(app, {"event_type": "up"}, clock))
    env = await q.claim(app, "c1", "tok")
    assert env is not None
    await redis_client.delete(lease_key(app, env.delivery_id))
    requeued, dead = await q.reap(app, "c1")
    assert (requeued, dead) == (1, 0)
    again = await q.claim(app, "c1", "tok2")
    assert again is not None
    assert again.delivery_id == env.delivery_id
    assert int((await q.lease_info(app, env.delivery_id))["attempt"]) >= 1


async def test_crash_post_claim_pre_ack_reclaims_and_max_attempts_to_dlq(
    redis_client,
):
    clock = FakeClock()
    q = _queue(redis_client, clock, lease_ttl_seconds=5, max_attempts=2)
    app = "app-a"
    envelope = _envelope(app, {"event_type": "up", "n": 1}, clock)
    await q.enqueue(envelope)
    first = await q.claim(app, "c1", "t1")
    assert first.delivery_id == envelope.delivery_id
    # Crash pós-pop/pré-ack: nada de ack, lease expira.
    clock.advance(6)
    await q.reap(app, "c1")
    second = await q.claim(app, "c2", "t2")
    assert second is not None
    assert second.to_json() == envelope.to_json()
    assert (await q.lease_info(app, second.delivery_id))["attempt"] == "2"
    clock.advance(6)
    requeued, dead = await q.reap(app, "c2")
    assert (requeued, dead) == (0, 1)
    entries = await q.dlq_entries(app)
    assert len(entries) == 1
    assert entries[0]["delivery_id"] == envelope.delivery_id
    assert entries[0]["dead_reason"] == "max_attempts"
    assert METRICS.dead_lettered >= 1


async def test_worker_crash_does_not_ack_and_reaper_redelivers(redis_client):
    clock = FakeClock()
    q = _queue(redis_client, clock, lease_ttl_seconds=5)
    app_uuid = uuid4()
    app = str(app_uuid)
    endpoint = WebhookEndpoint(
        id=uuid4(),
        application_id=app_uuid,
        url="https://example.test/hook",
        secret=b"secret",
        events=["up"],
        enabled=True,
    )
    calls: list[tuple[str, dict]] = []

    class Repo:
        async def list_enabled(self, application_id):
            return [endpoint]

    class BrokenDelivery:
        fail = True

        async def deliver(self, endpoint, event_id, event_type, payload):
            if self.fail:
                raise RuntimeError("db down")
            calls.append((str(event_id), payload))
            return DeliveryRecord(
                id=1,
                webhook_id=endpoint.id,
                application_id=endpoint.application_id,
                event_id=event_id,
                event_type=event_type,
                status="success",
                attempts=1,
            )

    # dispatcher isola exceção do endpoint, mas worker não deve dar ack se o
    # dispatcher propagar erro (simula crash pós-pop/pré-dispatch).
    class FailingDispatcher:
        async def dispatch(self, app_id, event, **kwargs):
            raise RuntimeError("crash during dispatch")

    worker = WebhookWorker(
        None, FailingDispatcher(), queue=q, app_id=app, consumer_id="c1"
    )
    await q.enqueue(_envelope(app, {"event_type": "up"}, clock))
    assert await worker.run_once() == 0
    assert await redis_client.llen(processing_key(app, "c1")) == 1
    clock.advance(6)
    await q.reap(app, "c1")
    assert await redis_client.llen(queue_key(app)) == 1

    delivery = BrokenDelivery()
    delivery.fail = False
    dispatcher = WebhookDispatcher(Repo(), delivery)
    worker2 = WebhookWorker(
        None, dispatcher, queue=q, app_id=app, consumer_id="c2"
    )
    assert await worker2.run_once() == 1
    assert len(calls) == 1
    assert await redis_client.llen(processing_key(app, "c2")) == 0
    assert await redis_client.llen(queue_key(app)) == 0


async def test_worker_renews_lease_during_long_dispatch(redis_client):
    clock = FakeClock()
    q = _queue(redis_client, clock, lease_ttl_seconds=5)
    app = "app-a"
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowDispatcher:
        async def dispatch(self, app_id, event, **kwargs):
            started.set()
            await release.wait()
            return 1

    worker = WebhookWorker(
        None,
        SlowDispatcher(),
        queue=q,
        app_id=app,
        consumer_id="c-long",
        lease_extend_interval=0.05,
    )
    await q.enqueue(_envelope(app, {"event_type": "up"}, clock))
    task = asyncio.create_task(worker.run_once())
    await started.wait()
    await asyncio.sleep(0.15)
    # Avança o relógio fake além do lease original, mas a renovação já ocorreu.
    clock.advance(3)
    await asyncio.sleep(0.05)
    lease = await q.lease_info(
        app,
        (
            (await redis_client.lrange(queue_key(app), 0, -1) or [None])[0]
            if False
            else (
                await redis_client.lrange(processing_key(app, "c-long"), 0, 1)
            )[0]
            and QueueEnvelope.from_json(
                (
                    await redis_client.lrange(
                        processing_key(app, "c-long"), 0, 1
                    )
                )[0]
            ).delivery_id
        ),
    )
    assert float(lease["expires_at"]) > clock.now
    release.set()
    assert await task == 1
    assert await redis_client.llen(queue_key(app)) == 0


async def test_consumer_gc_keeps_inflight_lease_and_reclaims_expired(
    redis_client,
):
    clock = FakeClock()
    q = _queue(
        redis_client, clock, lease_ttl_seconds=10, consumer_ttl_seconds=5
    )
    app = "app-a"
    # Consumer morto com heartbeat antigo e dois itens em processing.
    await q.register_consumer(app, "dead")
    await redis_client.hset(consumers_key(app), "dead", clock.now - 100)
    await q.enqueue(
        _envelope(app, {"event_type": "up", "n": 1, "dev_eui": "d1"}, clock)
    )
    await q.enqueue(
        _envelope(app, {"event_type": "up", "n": 2, "dev_eui": "d2"}, clock)
    )
    await q.claim(app, "dead", "tok1")
    second = await q.claim(app, "dead", "tok2")
    # Renova lease do segundo (em voo); primeiro expira.
    clock.advance(6)
    assert await q.extend_lease(app, second.delivery_id, "tok2") is True
    clock.advance(5)  # first expirou (11s), second renovado (5s)
    requeued, dead = await q.reap_all(app)
    assert requeued == 1 and dead == 0
    assert "dead" not in await redis_client.hgetall(consumers_key(app))
    # Lease em voo preservada; item continua em processing.
    lease = await q.lease_info(app, second.delivery_id)
    assert lease["token"] == "tok2" and lease["state"] == "inflight"
    assert await redis_client.llen(processing_key(app, "dead")) == 1
    # Após expirar, o item em voo é recuperado mesmo com consumer fora do
    # registry (lista órfã).
    clock.advance(11)
    requeued, dead = await q.reap_all(app)
    assert requeued == 1 and dead == 0
    assert await redis_client.llen(queue_key(app)) == 2


async def test_per_app_isolation_caps_and_max_age_dlq(redis_client):
    clock = FakeClock()
    q = _queue(
        redis_client,
        clock,
        max_length=2,
        dlq_max_length=2,
        max_age_seconds=100,
    )
    app_a, app_b = "app-a", "app-b"
    for n in range(3):
        await q.enqueue(_envelope(app_a, {"event_type": "up", "n": n}, clock))
    await q.enqueue(_envelope(app_b, {"event_type": "up", "n": 99}, clock))
    assert await redis_client.llen(queue_key(app_a)) == 2
    assert await redis_client.llen(queue_key(app_b)) == 1
    assert METRICS.trimmed >= 1
    # Idade máxima: expirado vai para DLQ sem entregar, isolado por app.
    clock.advance(101)
    assert await q.claim(app_a, "c", "t") is None
    assert await redis_client.llen(queue_key(app_a)) == 1
    assert len(await q.dlq_entries(app_a)) == 1
    assert await q.dlq_entries(app_b) == []
    # DLQ cap mantém as entradas mais novas.
    for n in range(4):
        await q.push_dlq(app_a, {"delivery_id": str(n)}, "manual")
    entries = await q.dlq_entries(app_a)
    assert len(entries) == 2
    assert [e["delivery_id"] for e in entries] == ["2", "3"]


async def test_retry_claim_atomic_per_app_and_dlq_same_lua(redis_client):
    app_a_uuid = uuid4()
    app_a, app_b = str(app_a_uuid), "app-b"
    endpoint = WebhookEndpoint(
        id=uuid4(),
        application_id=app_a_uuid,
        url="https://example.test/hook",
        secret=b"secret",
        events=["up"],
        enabled=True,
    )
    now = datetime.now(timezone.utc)
    qa = RedisRetryQueue(redis_client, app_id=app_a, max_attempts=2)
    qb = RedisRetryQueue(redis_client, app_id=app_b, max_attempts=2)
    entry = RetryEntry.from_delivery(
        endpoint, uuid4(), "up", {"n": 1}, now - timedelta(seconds=1)
    )
    await qa.schedule(entry)
    assert await redis_client.zcard(retry_key(app_a)) == 1
    assert await redis_client.zcard(retry_key(app_b)) == 0
    assert await qb.pop_due(now, 10, app_id=app_b) == []
    results = await asyncio.gather(
        qa.pop_due(now, 10, app_id=app_a),
        qa.pop_due(now, 10, app_id=app_a),
    )
    claimed = [item for batch in results for item in batch]
    assert len(claimed) == 1
    assert claimed[0].event_id == entry.event_id
    # attempts >= max_attempts vai para DLQ na mesma Lua.
    dead_entry = RetryEntry.from_delivery(
        endpoint,
        uuid4(),
        "up",
        {"n": 2},
        now - timedelta(seconds=1),
        attempts=2,
    )
    await qa.schedule(dead_entry)
    assert await qa.pop_due(now, 10, app_id=app_a) == []
    dlq = RedisWebhookQueue(redis_client)
    entries = await dlq.dlq_entries(app_a)
    assert len(entries) == 1
    assert entries[0]["entry"]["event_id"] == str(dead_entry.event_id)
    assert entries[0]["dead_reason"] == "max_attempts"
    assert await dlq.dlq_entries(app_b) == []


async def test_two_workers_claim_distinct_items(redis_client):
    clock = FakeClock()
    q = _queue(redis_client, clock)
    app = "app-a"
    for n in range(2):
        await q.enqueue(
            _envelope(
                app,
                {"event_type": "up", "n": n, "dev_eui": f"dev-{n}"},
                clock,
            )
        )
    a, b = await asyncio.gather(
        q.claim(app, "c1", "t1"), q.claim(app, "c2", "t2")
    )
    assert a is not None and b is not None
    assert a.delivery_id != b.delivery_id
    assert await q.claim(app, "c3", "t3") is None


# --- KMS / envelope encryption ------------------------------------------


class FakeKms:
    def __init__(self) -> None:
        self.fail = False
        self.generated = 0
        self.decrypted = 0
        self.keys: dict[bytes, bytes] = {}

    def generate_data_key(self, *, KeyId: str, KeySpec: str):
        if self.fail:
            raise RuntimeError("kms unavailable")
        assert (
            KeySpec == "AES_256" and KeyId == "arn:aws:kms:us-east-2:1:key/x"
        )
        self.generated += 1
        plaintext = os.urandom(32)
        wrapped = b"wrapped:" + os.urandom(12)
        self.keys[wrapped] = plaintext
        return {"Plaintext": plaintext, "CiphertextBlob": wrapped}

    def decrypt(self, *, KeyId: str, CiphertextBlob: bytes):
        if self.fail:
            raise RuntimeError("kms unavailable")
        self.decrypted += 1
        return {"Plaintext": self.keys[CiphertextBlob]}


class FakeSettings:
    def __init__(self, **kwargs):
        self.webhook_secret_kms_key_id = ""
        self.webhook_secret_allow_local_fallback = False
        self.linx_encryption_key = ""
        self.webhook_secret_kms_client = None
        self.__dict__.update(kwargs)


def test_kms_envelope_dek_per_secret_aad_and_roundtrip():
    kms = FakeKms()
    settings = FakeSettings(
        webhook_secret_kms_key_id="arn:aws:kms:us-east-2:1:key/x",
        webhook_secret_allow_local_fallback=True,
        webhook_secret_kms_client=kms,
    )
    cipher = build_secret_cipher(settings)
    webhook_id = str(uuid4())
    first = cipher.encrypt(
        b"whsec_one", app_id="app-a", webhook_id=webhook_id, version=1
    )
    second = cipher.encrypt(
        b"whsec_one", app_id="app-a", webhook_id=webhook_id, version=1
    )
    assert first.blob != second.blob  # DEK/nonce únicos por segredo
    assert kms.generated == 2
    assert first.provider == "kms"
    assert (
        cipher.decrypt(
            first.blob, app_id="app-a", webhook_id=webhook_id, version=1
        )
        == b"whsec_one"
    )
    assert kms.decrypted >= 1
    # AAD amarrada a app/webhook/versão: tamper falha.
    with pytest.raises(WebhookSecretError):
        cipher.decrypt(
            first.blob, app_id="app-b", webhook_id=webhook_id, version=1
        )
    with pytest.raises(WebhookSecretError):
        cipher.decrypt(
            first.blob, app_id="app-a", webhook_id=webhook_id, version=2
        )
    with pytest.raises(WebhookSecretError):
        cipher.decrypt(
            first.blob,
            app_id="app-a",
            webhook_id=str(uuid4()),
            version=1,
        )


def test_kms_fail_closed_no_silent_local_fallback():
    kms = FakeKms()
    kms.fail = True
    settings = FakeSettings(
        webhook_secret_kms_key_id="arn:aws:kms:us-east-2:1:key/x",
        webhook_secret_allow_local_fallback=True,
        linx_encryption_key="01" * 32,
        webhook_secret_kms_client=kms,
    )
    cipher = build_secret_cipher(settings)
    assert cipher.provider_name == "kms"
    with pytest.raises(WebhookSecretError):
        cipher.encrypt(b"x", app_id="a", webhook_id="b", version=1)
    # Sem KMS e sem fallback explícito também falha fechado.
    with pytest.raises(WebhookSecretError):
        build_secret_cipher(FakeSettings())


def test_legacy_plaintext_v1_and_explicit_local_fallback():
    key_hex = "11" * 32
    settings = FakeSettings(
        webhook_secret_allow_local_fallback=True,
        linx_encryption_key=key_hex,
    )
    cipher = build_secret_cipher(settings)
    assert cipher.provider_name == "local"
    blob = cipher.encrypt(
        b"whsec_local", app_id="app-a", webhook_id="w1", version=1
    ).blob
    assert (
        cipher.decrypt(blob, app_id="app-a", webhook_id="w1", version=1)
        == b"whsec_local"
    )
    # Legado plaintext continua legível e marcado para re-encriptação lazy.
    assert cipher.is_legacy(b"old-plaintext") is True
    assert (
        cipher.decrypt(
            b"old-plaintext", app_id="app-a", webhook_id="w1", version=1
        )
        == b"old-plaintext"
    )
    # Envelope v1 antigo (chave local compartilhada) também é lido.
    local_key = bytes.fromhex(key_hex)
    legacy_v1 = encrypt_secret("old-v1-secret", local_key).encode()
    assert cipher.is_legacy(legacy_v1) is False
    assert (
        cipher.decrypt(legacy_v1, app_id="app-a", webhook_id="w1", version=1)
        == b"old-v1-secret"
    )


def test_dual_signature_rotation_and_skew():
    now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
    ts = int(now.timestamp())
    body = b'{"event_type":"up"}'
    header = sign_payload(
        b"new-secret",
        ts,
        body,
        key_id="kms-key-1",
        previous_secret=b"old-secret",
    )
    assert header.startswith(f"t={ts},key_id=kms-key-1,v1=")
    assert ",v2=" in header
    assert verify_signature(
        [b"new-secret", b"old-secret"], body, header, now=now
    )
    assert verify_signature(
        b"new-secret", body, header, now=now, key_id="kms-key-1"
    )
    assert not verify_signature(b"wrong", body, header, now=now)
    # v2 sozinho também valida (receptor com segredo anterior durante janela).
    parts = dict(p.split("=", 1) for p in header.split(","))
    v2_header = f"t={parts['t']},key_id={parts['key_id']},v1={parts['v2']}"
    assert verify_signature(b"old-secret", body, v2_header, now=now)
    # Skew > 300s rejeitado.
    assert not verify_signature(
        b"new-secret", body, header, now=now + timedelta(seconds=301)
    )
    assert verify_signature(
        b"new-secret", body, header, now=now + timedelta(seconds=299)
    )


async def test_delivery_headers_attempt_and_expired_previous_secret():
    endpoint = WebhookEndpoint(
        id=uuid4(),
        application_id=uuid4(),
        url="https://example.test/hook",
        secret=b"new-secret",
        events=["up"],
        enabled=True,
    )
    endpoint.secret_key_id = "kms-key-1"
    endpoint.previous_secret = b"old-secret"
    now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
    endpoint.previous_secret_expires_at = now + timedelta(hours=1)
    records: dict = {}

    class Repo:
        async def find(self, webhook_id, event_id):
            return records.get((webhook_id, event_id))

        async def save(self, record):
            if record.id is None:
                record.id = len(records) + 1
            records[(record.webhook_id, record.event_id)] = record
            return record

    seen = []
    statuses = [503, 200]

    def handler(request):
        seen.append(request)
        return __import__("httpx").Response(statuses.pop(0), request=request)

    service = WebhookDeliveryService(
        Repo(),
        transport=__import__("httpx").MockTransport(handler),
        now_factory=lambda: now,
    )
    event_id = uuid4()
    try:
        first = await service.deliver(endpoint, event_id, "up", {"a": 1})
        assert first.status == "failed"
        first_retry_at = first.next_attempt_at
        assert seen[0].headers["X-Linx-Attempt"] == "1"
        assert "v2=" in seen[0].headers["X-Linx-Signature"]
        assert seen[0].headers["X-Linx-Delivery-Id"] == (
            seen[0].headers["X-Linx-Delivery"]
        )
        second = await service.deliver(
            endpoint,
            event_id,
            "up",
            {"a": 1},
            now=first_retry_at,
        )
        assert second.status == "success"
        assert seen[1].headers["X-Linx-Attempt"] == "2"
        assert seen[1].headers["X-Linx-Delivery-Id"] == (
            seen[0].headers["X-Linx-Delivery-Id"]
        )
        # Após expirar a janela, v2 deixa de ser enviado.
        endpoint.previous_secret_expires_at = first_retry_at
        seen2 = []

        def handler2(request):
            seen2.append(request)
            return __import__("httpx").Response(200, request=request)

        service2 = WebhookDeliveryService(
            Repo(),
            transport=__import__("httpx").MockTransport(handler2),
            now_factory=lambda: first_retry_at + timedelta(seconds=1),
        )
        await service2.deliver(
            endpoint,
            uuid4(),
            "up",
            {"a": 2},
            now=first_retry_at + timedelta(seconds=1),
        )
        assert "v2=" not in seen2[0].headers["X-Linx-Signature"]
    finally:
        await service.close()
        await (
            service2.close() if "service2" in locals() else asyncio.sleep(0)
        )


# --- Postgres / migração / rotação / replay ------------------------------


async def _pg_dsn():
    import asyncpg

    candidates = []
    for var in (
        "TELEMETRY_TEST_DATABASE_URL",
        "TELEMETRY_STORE_URL",
        "DATABASE_URL",
    ):
        raw = (os.getenv(var) or "").strip()
        if raw:
            candidates.append(raw)
    candidates.extend(
        [
            "postgresql://linx:ci-db-pass@localhost:55433/linx",
            "postgresql://linx:ci-db-pass@localhost:55432/linx",
            "postgresql://linx:ci-db-pass@localhost:5432/linx",
        ]
    )
    for dsn in candidates:
        try:
            conn = await asyncpg.connect(dsn, timeout=2)
            await conn.close()
            return dsn
        except Exception:
            continue
    pytest.skip("Postgres indisponível para testes de migração")


@pytest.fixture
async def pg_repo():
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from telemetry_edge import webhook_admin as admin_mod
    from telemetry_edge import webhook_dispatch as dispatch_mod
    from telemetry_edge.schema import ensure_webhook_schema
    from telemetry_edge.webhook_admin import SqlAlchemyWebhookAdminRepository
    from telemetry_edge.webhook_dispatch import (
        SqlAlchemyWebhookRepository,
        _async_database_url,
    )

    dsn = await _pg_dsn()
    schema = f"webhook_durable_{uuid4().hex[:10]}"
    admin_engine = create_async_engine(_async_database_url(dsn))
    async with admin_engine.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        await ensure_webhook_schema(dsn, schema=schema)
        orig_admin = admin_mod.create_async_engine
        orig_dispatch = dispatch_mod.create_async_engine

        def scoped(orig):
            def factory(url, **kwargs):
                connect_args = dict(kwargs.pop("connect_args", None) or {})
                ss = dict(connect_args.get("server_settings") or {})
                ss["search_path"] = schema
                connect_args["server_settings"] = ss
                return orig(url, connect_args=connect_args, **kwargs)

            return factory

        admin_mod.create_async_engine = scoped(orig_admin)
        dispatch_mod.create_async_engine = scoped(orig_dispatch)
        settings = FakeSettings(
            webhook_secret_kms_key_id="arn:aws:kms:us-east-2:1:key/x",
            webhook_secret_allow_local_fallback=True,
            webhook_secret_kms_client=FakeKms(),
            webhook_secret_rotation_window_seconds=3600,
            webhook_replay_max_per_window=100,
            webhook_replay_window_seconds=3600,
        )
        admin_repo = SqlAlchemyWebhookAdminRepository(dsn, settings=settings)
        dispatch_repo = SqlAlchemyWebhookRepository(dsn, settings=settings)
        await admin_repo.connect()
        await dispatch_repo.connect()
        data_engine = create_async_engine(
            _async_database_url(dsn),
            connect_args={"server_settings": {"search_path": schema}},
        )
        try:
            yield admin_repo, dispatch_repo, data_engine, schema, settings
        finally:
            await admin_repo.close()
            await dispatch_repo.close()
            await data_engine.dispose()
            admin_mod.create_async_engine = orig_admin
            dispatch_mod.create_async_engine = orig_dispatch
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            )
        await admin_engine.dispose()


async def test_migration_online_legacy_lazy_and_partial_rows(pg_repo):
    admin_repo, _, data_engine, _, _ = pg_repo
    from sqlalchemy import text

    app_id = uuid4()
    created = await admin_repo.create_endpoint(
        application_id=app_id,
        url="https://example.test/hook",
        secret=b"whsec_initial",
        events=["up"],
        enabled=True,
    )
    async with data_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT secret, secret_key_id, secret_provider, "
                    "secret_version FROM webhook_endpoints WHERE id = :id"
                ),
                {"id": created.id},
            )
        ).one()
    assert row.secret.startswith(b"v2|kms|")
    assert b"whsec_initial" not in row.secret
    assert row.secret_key_id and row.secret_provider == "kms"
    assert row.secret_version == 1
    loaded = await admin_repo.get_endpoint(app_id, created.id)
    assert loaded is not None and loaded.secret == b"whsec_initial"

    # Linha legada plaintext (pré-migração) e linha parcialmente migrada
    # (envelope v2 já gravado, mas colunas novas ainda NULL) são dual-read.
    legacy_id, partial_id = uuid4(), uuid4()
    async with data_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO webhook_endpoints "
                "(id, application_id, url, secret, events, enabled) VALUES "
                "(:id1, :app, 'https://example.test/legacy', "
                "'legacy-secret', '[\"up\"]'::jsonb, true), "
                "(:id2, :app, 'https://example.test/partial', "
                "'legacy-partial', '[\"up\"]'::jsonb, true)"
            ),
            {"id1": legacy_id, "id2": partial_id, "app": app_id},
        )
        # Envelope v2 da partial, mas secret_key_id/version ainda NULL.
        from telemetry_edge.webhook_secrets import build_secret_cipher

        partial_cipher = build_secret_cipher(pg_repo[4])
        partial_blob = partial_cipher.encrypt(
            b"partial-secret",
            app_id=str(app_id),
            webhook_id=str(partial_id),
            version=1,
        ).blob
        await conn.execute(
            text("UPDATE webhook_endpoints SET secret = :s WHERE id = :id"),
            {"s": partial_blob, "id": partial_id},
        )
    legacy = await admin_repo.get_endpoint(app_id, legacy_id)
    assert legacy.secret == b"legacy-secret"
    partial = await admin_repo.get_endpoint(app_id, partial_id)
    assert partial.secret == b"partial-secret"
    async with data_engine.connect() as conn:
        rows = {
            r.id: r
            for r in (
                await conn.execute(
                    text(
                        "SELECT id, secret, secret_key_id FROM "
                        "webhook_endpoints WHERE id IN (:a, :b)"
                    ),
                    {"a": legacy_id, "b": partial_id},
                )
            ).all()
        }
    assert rows[legacy_id].secret.startswith(b"v2|kms|")
    assert rows[legacy_id].secret_key_id is not None
    assert rows[partial_id].secret.startswith(b"v2|kms|")
    assert rows[partial_id].secret_key_id is not None


async def test_rotation_dual_secret_window_conflict_and_expiry(pg_repo):
    admin_repo, _, data_engine, _, settings = pg_repo
    from sqlalchemy import text

    app_id = uuid4()
    created = await admin_repo.create_endpoint(
        application_id=app_id,
        url="https://example.test/hook",
        secret=b"whsec_v1",
        events=["up"],
        enabled=True,
    )
    t0 = datetime.now(timezone.utc) + timedelta(minutes=1)
    rotated = await admin_repo.rotate_endpoint_secret(
        app_id, created.id, now=t0, window_seconds=3600
    )
    assert rotated is not None
    endpoint, new_secret = rotated
    assert new_secret.startswith("whsec_") and new_secret != "whsec_v1"
    assert endpoint.secret == new_secret.encode()
    assert endpoint.previous_secret == b"whsec_v1"
    assert endpoint.previous_secret_expires_at == t0 + timedelta(seconds=3600)
    # Segunda rotação dentro da janela é conflito.
    with pytest.raises(SecretRotationConflict):
        await admin_repo.rotate_endpoint_secret(
            app_id,
            created.id,
            now=t0 + timedelta(minutes=5),
            window_seconds=3600,
        )
    # Isolamento por app: app B não rotaciona webhook de A.
    assert (
        await admin_repo.rotate_endpoint_secret(
            uuid4(), created.id, now=t0, window_seconds=3600
        )
        is None
    )
    async with data_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT secret_version, previous_secret, "
                    "previous_secret_expires_at, previous_secret_key_id "
                    "FROM webhook_endpoints WHERE id = :id"
                ),
                {"id": created.id},
            )
        ).one()
    assert row.secret_version == 2
    assert row.previous_secret.startswith(b"v2|kms|")
    assert b"whsec_v1" not in row.previous_secret
    assert row.previous_secret_key_id
    # Após expirar, previous_secret é limpo no acesso e nova rotação permitida.
    expired = t0 + timedelta(seconds=3601)
    loaded = await admin_repo.get_endpoint(app_id, created.id)
    assert loaded is not None and loaded.previous_secret is not None
    # Simula leitura após expiração via _endpoint_from_row com now explícito.
    from telemetry_edge.webhook_dispatch import WebhookEndpointModel

    session_factory = admin_repo._require_sessions()
    async with session_factory() as session:
        row_obj = await session.get(WebhookEndpointModel, created.id)
        ep = await admin_repo._endpoint_from_row(row_obj, session, now=expired)
        assert ep.previous_secret is None
    rotated2 = await admin_repo.rotate_endpoint_secret(
        app_id, created.id, now=expired, window_seconds=3600
    )
    assert rotated2 is not None
    assert rotated2[0].secret_version == 3


async def test_replay_immutability_history_isolation_and_idempotency(pg_repo):
    admin_repo, _, _, _, _ = pg_repo

    app_a, app_b = uuid4(), uuid4()
    ep = await admin_repo.create_endpoint(
        application_id=app_a,
        url="https://example.test/hook",
        secret=b"whsec_a",
        events=["up"],
        enabled=True,
    )
    ep_b = await admin_repo.create_endpoint(
        application_id=app_b,
        url="https://example.test/other",
        secret=b"whsec_b",
        events=["up"],
        enabled=True,
    )
    event_id = uuid4()
    original = DeliveryRecord(
        id=None,
        webhook_id=ep.id,
        application_id=app_a,
        event_id=event_id,
        event_type="up",
        status="dead",
        attempts=8,
        last_error="HTTP 500",
        payload={"app_id": str(app_a), "event_type": "up", "dev_eui": "x"},
    )
    # Insere original via repositório de delivery (mesmo DB).
    dispatch_repo = pg_repo[1]
    original = await dispatch_repo.save(original)
    replay = await admin_repo.create_replay_delivery(
        original=original,
        payload={**original.payload, "envelope_id": str(event_id)},
        idempotency_key="idem-1",
    )
    assert replay.id != original.id
    assert replay.replay_of_id == original.id
    assert replay.replay_id is not None
    assert replay.status == "pending" and replay.attempts == 0
    # Original permanece dead/imutável; histórico mostra ambos.
    same_original = await admin_repo.get_delivery_by_id(
        app_a, ep.id, original.id
    )
    assert same_original.status == "dead" and same_original.attempts == 8
    history = await admin_repo.list_deliveries(app_a, ep.id, skip=0, limit=10)
    assert {d.id for d in history} == {original.id, replay.id}
    assert (
        await admin_repo.find_replay_by_idempotency_key(app_a, ep.id, "idem-1")
    ).id == replay.id
    # Isolamento de app: não enxerga entrega/webhook de A.
    assert (
        await admin_repo.get_delivery_by_id(app_b, ep.id, original.id) is None
    )
    assert (
        await admin_repo.find_replay_by_idempotency_key(app_b, ep.id, "idem-1")
        is None
    )
    assert (
        await admin_repo.get_delivery_by_id(app_a, ep_b.id, original.id)
        is None
    )
    assert (
        await admin_repo.count_replays_since(
            app_a, datetime.now(timezone.utc) - timedelta(hours=1)
        )
        == 1
    )
    assert (
        await admin_repo.count_replays_since(
            app_b, datetime.now(timezone.utc) - timedelta(hours=1)
        )
        == 0
    )


async def test_admin_routes_rotate_replay_auth_and_queue(pg_repo, monkeypatch):
    import socket

    import httpx
    from linx_shared.security.egress import (
        resolve_outbound_target_async as real_resolve_outbound_target_async,
    )

    from telemetry_edge import webhook_admin as webhook_admin_module
    from telemetry_edge.config import ConsumerSettings
    from telemetry_edge.main import create_app
    from tests.tokens import token_for

    async def fake_resolve(url: str):
        return await real_resolve_outbound_target_async(
            url,
            resolver=lambda *_args: [
                (socket.AF_INET, 0, 0, "", ("93.184.216.34", 443))
            ],
        )

    monkeypatch.setattr(
        webhook_admin_module, "resolve_outbound_target_async", fake_resolve
    )
    admin_repo, dispatch_repo, _, _, settings = pg_repo
    app_id = uuid4()
    app_settings = ConsumerSettings(
        _env_file=None,
        app_id=str(app_id),
        rabbit_url="amqp://tenant:secret@localhost:5672/%2f",
        db_password="tenant-db-pass",
        app_service_token=token_for(str(app_id)),
        control_api_url="http://control-api.test",
        webhook_secret_kms_key_id="arn:aws:kms:us-east-2:1:key/x",
        webhook_secret_allow_local_fallback=True,
        webhook_secret_kms_client=FakeKms(),
        webhook_secret_rotation_window_seconds=3600,
        webhook_replay_max_per_window=2,
    )
    app = create_app(app_settings, with_lifespan=False)
    app.state.webhook_admin_repository = admin_repo
    app.state.webhook_repository = dispatch_repo
    enqueued: list[QueueEnvelope] = []

    class FakeQueue:
        async def enqueue(self, envelope):
            enqueued.append(envelope)
            return 0

        async def dlq_entries(self, app_id):
            return [
                {"delivery_id": "d1", "webhook_id": str(ep.id)},
                {"delivery_id": "d2", "webhook_id": "other"},
            ]

    queue = FakeQueue()
    app.state.webhook_queue = queue
    headers = {
        "X-Edge-Service-Token": token_for(str(app_id)),
        "X-Linx-App-Id": str(app_id),
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://tenant-edge.test",
    ) as client:
        created = await client.post(
            "/internal/v1/webhooks",
            headers=headers,
            json={"url": "https://example.test/hook"},
        )
        assert created.status_code == 201
        body = created.json()
        ep_id = body["id"]
        # rotate sem auth / app errado
        assert (
            await client.post(f"/internal/v1/webhooks/{ep_id}/rotate-secret")
        ).status_code == 401
        other_headers = {
            "X-Edge-Service-Token": token_for(str(uuid4())),
            "X-Linx-App-Id": str(uuid4()),
        }
        assert (
            await client.post(
                f"/internal/v1/webhooks/{ep_id}/rotate-secret",
                headers=other_headers,
            )
        ).status_code == 404
        rot = await client.post(
            f"/internal/v1/webhooks/{ep_id}/rotate-secret", headers=headers
        )
        assert rot.status_code == 200, rot.text
        assert rot.headers["cache-control"] == "no-store"
        assert rot.json()["secret"].startswith("whsec_")
        rot2 = await client.post(
            f"/internal/v1/webhooks/{ep_id}/rotate-secret", headers=headers
        )
        assert rot2.status_code == 409
        # Cria delivery dead e replayed.
        ep = await admin_repo.get_endpoint(app_id, UUID(ep_id))
        original = await dispatch_repo.save(
            DeliveryRecord(
                id=None,
                webhook_id=ep.id,
                application_id=app_id,
                event_id=uuid4(),
                event_type="up",
                status="dead",
                attempts=8,
                payload={"app_id": str(app_id), "event_type": "up"},
            )
        )
        url = f"/internal/v1/webhooks/{ep_id}/deliveries/{original.id}/replay"
        assert (await client.post(url)).status_code == 401
        replay1 = await client.post(
            url, headers={**headers, "Idempotency-Key": "k1"}
        )
        assert replay1.status_code == 202, replay1.text
        replay_body = replay1.json()
        assert replay_body["replay_id"]
        assert replay_body["delivery"]["status"] == "pending"
        assert len(enqueued) == 1
        assert enqueued[0].webhook_id == ep_id
        assert enqueued[0].app_id == str(app_id)
        assert enqueued[0].payload["envelope_id"] == str(original.event_id)
        # idempotência devolve o mesmo replay sem reenfileirar
        replay1b = await client.post(
            url, headers={**headers, "Idempotency-Key": "k1"}
        )
        assert replay1b.status_code == 202
        assert (
            replay1b.json()["delivery"]["id"] == replay_body["delivery"]["id"]
        )
        assert replay1b.json()["idempotent_replay"] is True
        assert len(enqueued) == 1
        # replay de delivery não-dead é 409
        pending_id = replay_body["delivery"]["id"]
        conflict = await client.post(
            f"/internal/v1/webhooks/{ep_id}/deliveries/{pending_id}/replay",
            headers=headers,
        )
        assert conflict.status_code == 409
        # outra app não acessa DLQ
        dlq = await client.get(
            f"/internal/v1/webhooks/{ep_id}/dlq", headers=headers
        )
        assert dlq.status_code == 200
        assert [e["delivery_id"] for e in dlq.json()] == ["d1"]
        assert (
            await client.get(
                f"/internal/v1/webhooks/{ep_id}/dlq",
                headers=other_headers,
            )
        ).status_code == 404


# --- Gate 2: falhas propagadas, TTL/teto, replay, DLQ --------------------


async def test_worker_dispatch_raises_no_ack_and_reclaims(redis_client):
    clock = FakeClock()
    q = _queue(redis_client, clock, lease_ttl_seconds=5)
    app_uuid = uuid4()
    app = str(app_uuid)
    endpoint = WebhookEndpoint(
        id=uuid4(),
        application_id=app_uuid,
        url="https://example.test/hook",
        secret=b"secret",
        events=["up"],
        enabled=True,
    )

    class Repo:
        async def list_enabled(self, application_id):
            return [endpoint]

    class FlakyDelivery:
        broken = True
        calls = 0

        async def deliver(self, endpoint, event_id, event_type, payload):
            self.calls += 1
            if self.broken:
                raise RuntimeError("DB down")
            return DeliveryRecord(
                id=1,
                webhook_id=endpoint.id,
                application_id=endpoint.application_id,
                event_id=event_id,
                event_type=event_type,
                status="success",
                attempts=1,
            )

    delivery = FlakyDelivery()
    dispatcher = WebhookDispatcher(Repo(), delivery)
    worker = WebhookWorker(
        None, dispatcher, queue=q, app_id=app, consumer_id="c1"
    )
    await q.enqueue(
        _envelope(app, {"event_type": "up", "dev_eui": "d1"}, clock)
    )
    assert await worker.run_once() == 0
    assert delivery.calls == 1
    assert await redis_client.llen(processing_key(app, "c1")) == 1
    assert await redis_client.llen(queue_key(app)) == 0
    # Lease expira; reaper devolve e nova tentativa entrega e dá ACK.
    clock.advance(6)
    await q.reap_all(app)
    delivery.broken = False
    worker2 = WebhookWorker(
        None, dispatcher, queue=q, app_id=app, consumer_id="c2"
    )
    assert await worker2.run_once() == 1
    assert delivery.calls == 2
    assert await redis_client.llen(processing_key(app, "c1")) == 0
    assert await redis_client.llen(processing_key(app, "c2")) == 0


async def test_worker_retry_schedule_failure_no_ack_then_recovers(
    redis_client,
):
    clock = FakeClock()
    q = _queue(redis_client, clock, lease_ttl_seconds=5)
    app_uuid = uuid4()
    app = str(app_uuid)
    endpoint = WebhookEndpoint(
        id=uuid4(),
        application_id=app_uuid,
        url="https://example.test/hook",
        secret=b"secret",
        events=["up"],
        enabled=True,
    )

    class Repo:
        async def list_enabled(self, application_id):
            return [endpoint]

    class FailingDelivery:
        async def deliver(self, endpoint, event_id, event_type, payload):
            return DeliveryRecord(
                id=1,
                webhook_id=endpoint.id,
                application_id=endpoint.application_id,
                event_id=event_id,
                event_type=event_type,
                status="failed",
                attempts=1,
                next_attempt_at=(
                    clock.now + timedelta(seconds=5)
                    if False
                    else datetime.now(timezone.utc) + timedelta(seconds=5)
                ),
            )

    class BrokenRetryQueue:
        fail = True
        scheduled: list[RetryEntry] = []

        async def schedule(self, entry):
            if self.fail:
                raise RuntimeError("redis retry down")
            self.scheduled.append(entry)

    retry_queue = BrokenRetryQueue()
    dispatcher = WebhookDispatcher(Repo(), FailingDelivery(), retry_queue)
    worker = WebhookWorker(
        None, dispatcher, queue=q, app_id=app, consumer_id="c1"
    )
    await q.enqueue(
        _envelope(app, {"event_type": "up", "dev_eui": "d1"}, clock)
    )
    assert await worker.run_once() == 0
    assert retry_queue.scheduled == []
    assert await redis_client.llen(processing_key(app, "c1")) == 1
    clock.advance(6)
    await q.reap_all(app)
    retry_queue.fail = False
    worker2 = WebhookWorker(
        None, dispatcher, queue=q, app_id=app, consumer_id="c2"
    )
    # A entrega failed é reprocessada e agora o retry durável é persistido.
    assert await worker2.run_once() == 1
    assert len(retry_queue.scheduled) == 1
    assert await redis_client.llen(processing_key(app, "c2")) == 0


async def test_lease_ttl_and_reaper_requeue_respects_max_length(
    redis_client,
):
    clock = FakeClock()
    q = _queue(
        redis_client,
        clock,
        lease_ttl_seconds=10,
        max_length=2,
    )
    app = "app-a"
    await q.enqueue(
        _envelope(app, {"event_type": "up", "dev_eui": "d0"}, clock)
    )
    env = await q.claim(app, "c1", "tok")
    pttl = await redis_client.pttl(lease_key(app, env.delivery_id))
    assert 0 < pttl <= 10_000
    assert await q.extend_lease(app, env.delivery_id, "tok") is True
    pttl2 = await redis_client.pttl(lease_key(app, env.delivery_id))
    assert 0 < pttl2 <= 10_000
    # Enche fila até o teto enquanto o lease está em voo.
    for n in range(1, 3):
        await q.enqueue(
            _envelope(app, {"event_type": "up", "dev_eui": f"d{n}"}, clock)
        )
    assert await redis_client.llen(queue_key(app)) == 2
    before_trim = METRICS.trimmed
    clock.advance(11)
    requeued, dead = await q.reap(app, "c1")
    assert (requeued, dead) == (1, 0)
    assert await redis_client.llen(queue_key(app)) == 2
    assert METRICS.trimmed == before_trim + 1
    assert await redis_client.pttl(lease_key(app, env.delivery_id)) > 0


async def test_dispatch_dead_letter_failure_no_ack(redis_client):
    clock = FakeClock()
    q = _queue(redis_client, clock, lease_ttl_seconds=5)
    app_uuid = uuid4()
    app = str(app_uuid)
    endpoint = WebhookEndpoint(
        id=uuid4(),
        application_id=app_uuid,
        url="https://example.test/hook",
        secret=b"secret",
        events=["up"],
        enabled=True,
    )

    class Repo:
        async def list_enabled(self, application_id):
            return [endpoint]

    class PermanentDelivery:
        async def deliver(self, endpoint, event_id, event_type, payload):
            return DeliveryRecord(
                id=1,
                webhook_id=endpoint.id,
                application_id=endpoint.application_id,
                event_id=event_id,
                event_type=event_type,
                status="dead",
                attempts=1,
            )

    class BrokenDlqQueue:
        async def push_dlq(self, app_id, entry, reason):
            raise RuntimeError("dlq down")

    dispatcher = WebhookDispatcher(
        Repo(), PermanentDelivery(), BrokenDlqQueue()
    )
    worker = WebhookWorker(
        None, dispatcher, queue=q, app_id=app, consumer_id="c1"
    )
    await q.enqueue(
        _envelope(app, {"event_type": "up", "dev_eui": "d1"}, clock)
    )
    assert await worker.run_once() == 0
    assert await redis_client.llen(processing_key(app, "c1")) == 1


async def test_replay_queue_unavailable_and_failure_compensates(pg_repo):
    import httpx

    from telemetry_edge.config import ConsumerSettings
    from telemetry_edge.main import create_app
    from tests.tokens import token_for

    admin_repo, dispatch_repo, _, _, _ = pg_repo
    app_id = uuid4()
    settings = ConsumerSettings(
        _env_file=None,
        app_id=str(app_id),
        rabbit_url="amqp://tenant:secret@localhost:5672/%2f",
        db_password="tenant-db-pass",
        app_service_token=token_for(str(app_id)),
        control_api_url="http://control-api.test",
        webhook_secret_kms_key_id="arn:aws:kms:us-east-2:1:key/x",
        webhook_secret_allow_local_fallback=True,
        webhook_secret_kms_client=FakeKms(),
        webhook_replay_max_per_window=10,
    )
    app = create_app(settings, with_lifespan=False)
    app.state.webhook_admin_repository = admin_repo
    app.state.webhook_repository = dispatch_repo
    ep = await admin_repo.create_endpoint(
        application_id=app_id,
        url="https://example.test/hook",
        secret=b"whsec_a",
        events=["up"],
        enabled=True,
    )
    original = await dispatch_repo.save(
        DeliveryRecord(
            id=None,
            webhook_id=ep.id,
            application_id=app_id,
            event_id=uuid4(),
            event_type="up",
            status="dead",
            attempts=8,
            payload={"app_id": str(app_id), "event_type": "up"},
        )
    )
    headers = {
        "X-Edge-Service-Token": token_for(str(app_id)),
        "X-Linx-App-Id": str(app_id),
    }
    url = f"/internal/v1/webhooks/{ep.id}/deliveries/{original.id}/replay"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://tenant-edge.test",
    ) as client:
        # Sem fila: 503 e nenhum delivery órfão criado.
        app.state.webhook_queue = None
        app.state.fanout = None
        assert (await client.post(url, headers=headers)).status_code == 503
        rows = await admin_repo.list_deliveries(
            app_id, ep.id, skip=0, limit=10
        )
        assert len(rows) == 1

        class FailingQueue:
            async def enqueue(self, envelope):
                raise RuntimeError("redis down")

            async def dlq_entries(self, app_id):
                return []

        app.state.webhook_queue = FailingQueue()
        assert (await client.post(url, headers=headers)).status_code == 503
        rows = await admin_repo.list_deliveries(
            app_id, ep.id, skip=0, limit=10
        )
        assert len(rows) == 1


async def test_replay_idempotency_concurrent_race(pg_repo, monkeypatch):
    import socket

    import httpx
    from linx_shared.security.egress import (
        resolve_outbound_target_async as real_resolve,
    )

    from telemetry_edge import webhook_admin as admin_mod
    from telemetry_edge.config import ConsumerSettings
    from telemetry_edge.main import create_app
    from tests.tokens import token_for

    async def fake_resolve(url):
        return await real_resolve(
            url,
            resolver=lambda *_args: [
                (socket.AF_INET, 0, 0, "", ("93.184.216.34", 443))
            ],
        )

    monkeypatch.setattr(
        admin_mod, "resolve_outbound_target_async", fake_resolve
    )
    admin_repo, dispatch_repo, _, _, _ = pg_repo
    app_id = uuid4()
    settings = ConsumerSettings(
        _env_file=None,
        app_id=str(app_id),
        rabbit_url="amqp://tenant:secret@localhost:5672/%2f",
        db_password="tenant-db-pass",
        app_service_token=token_for(str(app_id)),
        control_api_url="http://control-api.test",
        webhook_secret_kms_key_id="arn:aws:kms:us-east-2:1:key/x",
        webhook_secret_allow_local_fallback=True,
        webhook_secret_kms_client=FakeKms(),
        webhook_replay_max_per_window=10,
    )
    app = create_app(settings, with_lifespan=False)
    app.state.webhook_admin_repository = admin_repo
    app.state.webhook_repository = dispatch_repo
    enqueued: list[QueueEnvelope] = []

    class FakeQueue:
        async def enqueue(self, envelope):
            enqueued.append(envelope)
            return 0

        async def dlq_entries(self, app_id):
            return []

    app.state.webhook_queue = FakeQueue()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://tenant-edge.test",
    ) as setup_client:
        headers = {
            "X-Edge-Service-Token": token_for(str(app_id)),
            "X-Linx-App-Id": str(app_id),
        }
        created = await setup_client.post(
            "/internal/v1/webhooks",
            headers=headers,
            json={"url": "https://example.test/hook"},
        )
        ep_id = created.json()["id"]
        ep = await admin_repo.get_endpoint(app_id, UUID(ep_id))
        original = await dispatch_repo.save(
            DeliveryRecord(
                id=None,
                webhook_id=ep.id,
                application_id=app_id,
                event_id=uuid4(),
                event_type="up",
                status="dead",
                attempts=8,
                payload={"app_id": str(app_id), "event_type": "up"},
            )
        )
        url = f"/internal/v1/webhooks/{ep_id}/deliveries/{original.id}/replay"
        req_headers = {**headers, "Idempotency-Key": "race-key"}

        async def call():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://tenant-edge.test",
            ) as c:
                return await c.post(url, headers=req_headers)

        r1, r2 = await asyncio.gather(call(), call())
    assert r1.status_code == 202, r1.text
    assert r2.status_code == 202, r2.text
    assert r1.json()["delivery"]["id"] == r2.json()["delivery"]["id"]
    assert len(enqueued) == 1
    replay_flags = sorted(
        [r1.json()["idempotent_replay"], r2.json()["idempotent_replay"]]
    )
    assert replay_flags == [False, True]


async def test_dlq_scoping_nested_shape_and_missing_owner(pg_repo):
    import httpx

    from telemetry_edge.config import ConsumerSettings
    from telemetry_edge.main import create_app
    from tests.tokens import token_for

    admin_repo, _, _, _, _ = pg_repo
    app_id = uuid4()
    settings = ConsumerSettings(
        _env_file=None,
        app_id=str(app_id),
        rabbit_url="amqp://tenant:secret@localhost:5672/%2f",
        db_password="tenant-db-pass",
        app_service_token=token_for(str(app_id)),
        control_api_url="http://control-api.test",
        webhook_secret_kms_key_id="arn:aws:kms:us-east-2:1:key/x",
        webhook_secret_allow_local_fallback=True,
        webhook_secret_kms_client=FakeKms(),
    )
    app = create_app(settings, with_lifespan=False)
    app.state.webhook_admin_repository = admin_repo
    target = await admin_repo.create_endpoint(
        application_id=app_id,
        url="https://example.test/a",
        secret=b"a",
        events=["up"],
        enabled=True,
    )
    other = await admin_repo.create_endpoint(
        application_id=app_id,
        url="https://example.test/b",
        secret=b"b",
        events=["up"],
        enabled=True,
    )
    target_id, other_id = str(target.id), str(other.id)

    class FakeQueue:
        async def dlq_entries(self, app_id):
            return [
                {"delivery_id": "flat-target", "webhook_id": target_id},
                {"delivery_id": "flat-other", "webhook_id": other_id},
                {"delivery_id": "missing-owner", "payload": {}},
                {
                    "entry": {
                        "webhook_id": target_id,
                        "event_id": "nested-target",
                        "payload": {"a": 1},
                    },
                    "dead_reason": "max_attempts",
                    "failed_at": 123,
                },
                {
                    "entry": {
                        "webhook_id": other_id,
                        "event_id": "nested-other",
                    },
                    "dead_reason": "max_attempts",
                },
            ]

    app.state.webhook_queue = FakeQueue()
    headers = {
        "X-Edge-Service-Token": token_for(str(app_id)),
        "X-Linx-App-Id": str(app_id),
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://tenant-edge.test",
    ) as client:
        response = await client.get(
            f"/internal/v1/webhooks/{target.id}/dlq", headers=headers
        )
    assert response.status_code == 200
    items = response.json()
    assert [i.get("delivery_id") or i.get("event_id") for i in items] == [
        "flat-target",
        "nested-target",
    ]
    assert all(i["webhook_id"] == target_id for i in items)
    assert items[1]["dead_reason"] == "max_attempts"
    assert items[1]["payload"] == {"a": 1}
