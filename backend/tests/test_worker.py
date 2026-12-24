import pytest
from sqlalchemy import select

from app.ingestion import store_event
from app.models import WebhookEvent
from app.stream import DEAD_STREAM, GROUP, RETRY_ZSET, STREAM, enqueue, ensure_group
from app.worker import Worker


def _make_event(session, external_id="evt_1") -> int:
    store_event(session, "razorpay", external_id, "payment.captured", {"x": 1})
    session.commit()
    return session.scalar(select(WebhookEvent.id)
                          .where(WebhookEvent.external_id == external_id))


def _processed_at(session, event_id):
    session.rollback()
    return session.get(WebhookEvent, event_id).processed_at


def _pending(r) -> int:
    return r.xpending(STREAM, GROUP)["pending"]


class Counting:
    def __init__(self, fail_times=0):
        self.calls = 0
        self.fail_times = fail_times

    def __call__(self, session, event):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("boom")


def _worker(r, handler, **kw):
    return Worker(r, handler=handler, **kw)


def test_happy_path(session, r):
    event_id = _make_event(session)
    handler = Counting()
    enqueue(r, event_id)
    assert _worker(r, handler).process_once(block_ms=50) == 1
    assert handler.calls == 1
    assert _processed_at(session, event_id) is not None
    assert _pending(r) == 0
    assert r.zcard(RETRY_ZSET) == 0


def test_failure_is_retried_then_succeeds(session, r):
    event_id = _make_event(session)
    handler = Counting(fail_times=1)
    worker = _worker(r, handler, backoff=(0,))
    enqueue(r, event_id)

    worker.process_once(block_ms=50)           # fails, scheduled for retry
    assert _processed_at(session, event_id) is None
    assert r.zcard(RETRY_ZSET) == 1

    worker.process_once(block_ms=50)           # retry is promoted and succeeds
    assert handler.calls == 2
    assert _processed_at(session, event_id) is not None
    assert r.zcard(RETRY_ZSET) == 0
    assert _pending(r) == 0


def test_exhausted_retries_go_to_dead_letter(session, r):
    event_id = _make_event(session)
    handler = Counting(fail_times=99)
    worker = _worker(r, handler, backoff=(0,), max_attempts=3)
    enqueue(r, event_id)

    for _ in range(10):
        worker.process_once(block_ms=50)

    assert handler.calls == 3
    assert r.xlen(DEAD_STREAM) == 1
    entry = r.xrange(DEAD_STREAM)[0][1]
    assert entry["event_id"] == str(event_id) and "boom" in entry["error"]
    assert _processed_at(session, event_id) is None
    assert r.zcard(RETRY_ZSET) == 0
    assert _pending(r) == 0


def test_already_processed_event_is_a_noop(session, r):
    event_id = _make_event(session)
    handler = Counting()
    worker = _worker(r, handler)
    enqueue(r, event_id)
    worker.process_once(block_ms=50)
    enqueue(r, event_id)                       # duplicate delivery
    worker.process_once(block_ms=50)
    assert handler.calls == 1
    assert _pending(r) == 0


def test_message_from_a_crashed_worker_is_reclaimed(session, r):
    event_id = _make_event(session)
    handler = Counting()
    ensure_group(r)
    enqueue(r, event_id)
    # A worker reads the message and dies without acknowledging it.
    r.xreadgroup(GROUP, "dead-worker", {STREAM: ">"}, count=1)
    assert _pending(r) == 1

    survivor = _worker(r, handler, consumer="survivor", claim_idle_ms=0)
    survivor.process_once(block_ms=50)
    assert handler.calls == 1
    assert _processed_at(session, event_id) is not None
    assert _pending(r) == 0