import json

import pytest
import redis
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.main import app
from app.models import WebhookEvent
from app.stream import STREAM, redis_client
from app.webhooks import sign
from app.worker import Worker

SECRET = "test_secret"
BODY = json.dumps({"event": "payment.captured", "payload": {}}).encode()


@pytest.fixture
def client(monkeypatch, session, r):
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", SECRET)
    return TestClient(app)


def _post(client, event_id="evt_1"):
    return client.post("/webhooks/razorpay", content=BODY, headers={
        "content-type": "application/json",
        "x-razorpay-event-id": event_id,
        "x-razorpay-signature": sign(BODY, SECRET),
    })


def _count(session) -> int:
    return session.scalar(select(func.count()).select_from(WebhookEvent))


def test_accepted_event_is_enqueued(client, session, r):
    assert _post(client).json() == {"status": "accepted"}
    assert r.xlen(STREAM) == 1


def test_queue_outage_returns_503_and_retry_repairs_it(client, session, r):
    class BrokenRedis:
        def xadd(self, *args, **kwargs):
            raise redis.ConnectionError("down")

    app.dependency_overrides[redis_client] = lambda: BrokenRedis()
    try:
        assert _post(client).status_code == 503
    finally:
        app.dependency_overrides.clear()
    assert _count(session) == 1        # saved, even though it could not be queued
    assert r.xlen(STREAM) == 0

    assert _post(client).json() == {"status": "duplicate"}   # Razorpay's retry
    assert r.xlen(STREAM) == 1         # the retry repaired the missing enqueue


def test_duplicate_delivery_is_handled_exactly_once(client, session, r):
    assert _post(client).status_code == 200
    assert _post(client).status_code == 200
    assert r.xlen(STREAM) == 2         # enqueued twice
    assert _count(session) == 1        # stored once

    calls = []
    worker = Worker(r, handler=lambda s, e: calls.append(e.id))
    for _ in range(5):
        if worker.process_once(block_ms=50) == 0:
            break
    assert len(calls) == 1             # but handled once