from sqlalchemy import func, select

from app.ingestion import store_event
from app.models import WebhookEvent


def _count(session) -> int:
    return session.scalar(select(func.count()).select_from(WebhookEvent))


def test_new_event_is_stored(session):
    assert store_event(session, "razorpay", "evt_1", "payment.captured", {"a": 1}) is True
    session.commit()
    assert _count(session) == 1


def test_duplicate_event_is_ignored(session):
    assert store_event(session, "razorpay", "evt_1", "payment.captured", {"a": 1}) is True
    assert store_event(session, "razorpay", "evt_1", "payment.captured", {"a": 1}) is False
    session.commit()
    assert _count(session) == 1


def test_same_id_different_type_is_stored(session):
    store_event(session, "razorpay", "evt_1", "payment.captured", {})
    store_event(session, "razorpay", "evt_1", "refund.created", {})
    session.commit()
    assert _count(session) == 2


def test_replay_50_times_gives_one_row(session):
    results = [store_event(session, "razorpay", "evt_9", "payment.failed", {})
               for _ in range(50)]
    session.commit()
    assert results.count(True) == 1
    assert _count(session) == 1