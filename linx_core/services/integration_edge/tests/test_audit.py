import json as json_module

import httpx

from integration_edge.audit import AuditQueue


class PostRecorder:
    def __init__(self, exc: Exception | None = None, status_code: int = 202):
        self.calls: list[dict] = []
        self.exc = exc
        self.status_code = status_code

    async def post(
        self, url, json=None, content=None, headers=None, timeout=None
    ):
        payload = (
            json
            if json is not None
            else json_module.loads((content or b"[]").decode("utf-8"))
        )
        self.calls.append(
            {
                "url": url,
                "json": payload,
                "content": content,
                "headers": headers,
            }
        )
        if self.exc is not None:
            raise self.exc
        return httpx.Response(
            self.status_code, json={"ingested": len(payload or [])}
        )


def _entry(status_code: int = 200) -> dict:
    return {
        "method": "GET",
        "path": "/api/v1/ext/v1/apps/x",
        "status_code": status_code,
        "latency_ms": 5,
        "client_ip": "1.2.3.4",
        "user_agent": "test",
        "request_id": "11111111-1111-1111-1111-111111111111",
    }


def test_batch_sent():
    queue = AuditQueue(max_size=10, batch_size=10)
    queue.enqueue(_entry(200))
    queue.enqueue(_entry(404))
    client = PostRecorder()

    import asyncio

    sent = asyncio.run(queue.flush(client=client))

    assert sent == 2
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"].endswith("/internal/v1/api-request-logs")
    assert "X-Edge-Service-Token" not in call["headers"]
    assert call["headers"]["X-Linx-Edge-Signature"]
    assert call["headers"]["X-Linx-Edge-Timestamp"]
    assert [item["status_code"] for item in call["json"]] == [200, 404]
    assert len(queue) == 0


def test_failure_does_not_break_response():
    queue = AuditQueue(max_size=10, batch_size=10)
    queue.enqueue(_entry())
    client = PostRecorder(exc=httpx.ConnectError("down"))

    import asyncio

    sent = asyncio.run(queue.flush(client=client))

    assert sent == 0


def test_non_2xx_flush_does_not_raise():
    queue = AuditQueue(max_size=10, batch_size=10)
    queue.enqueue(_entry())
    client = PostRecorder(status_code=500)

    import asyncio

    assert asyncio.run(queue.flush(client=client)) == 0


def test_queue_is_bounded():
    queue = AuditQueue(max_size=2, batch_size=10)
    queue.enqueue(_entry(200))
    queue.enqueue(_entry(201))
    queue.enqueue(_entry(202))

    client = PostRecorder()

    import asyncio

    asyncio.run(queue.flush(client=client))
    statuses = [item["status_code"] for item in client.calls[0]["json"]]
    assert statuses == [201, 202]
