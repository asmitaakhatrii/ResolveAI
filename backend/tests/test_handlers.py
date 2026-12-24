from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.handlers import DependencyMissing, handle_event
from app.models import Order, Payment, Refund, WebhookEvent

NOW = 1_514_800_000  # 2018-01-01 09:46:40 UTC


def _ev(event_type, kind, entity, eid="e1"):
    return WebhookEvent(source="razorpay", external_id=eid, event_type=event_type,
                        payload={"event": event_type,
                                 "payload": {kind: {"entity": entity}}})


def _order(i=1):
    return {"id": f"order_{i}", "amount": 50000, "currency": "INR",
            "status": "paid", "created_at": NOW}


def _payment(i=1):
    return {"id": f"pay_{i}", "order_id": f"order_{i}", "amount": 50000,
            "method": "card", "fee": 1000, "tax": 180, "created_at": NOW}


def _refund(i=1):
    return {"id": f"rfnd_{i}", "payment_id": f"pay_{i}", "amount": 20000,
            "created_at": NOW}


def _apply(session, *events):
    for event in events:
        handle_event(session, event)
        session.commit()


def _count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


def test_captured_payment_is_created(session):
    _apply(session, _ev("payment.captured", "payment", _payment()))
    p = session.scalar(select(Payment))
    assert (p.external_id, p.amount_paise, p.fee_paise, p.gst_paise,
            p.status, p.method) == ("pay_1", 50000, 1000, 180, "captured", "card")
    assert p.captured_at == datetime(2018, 1, 1, 9, 46, 40)
    assert p.order_id is None  # its order has not been seen yet


def test_payment_links_to_an_existing_order(session):
    _apply(session, _ev("order.paid", "order", _order()),
           _ev("payment.captured", "payment", _payment(), eid="e2"))
    order = session.scalar(select(Order))
    assert session.scalar(select(Payment)).order_id == order.id


def test_order_event_links_an_earlier_payment(session):
    _apply(session, _ev("payment.captured", "payment", _payment()))
    assert session.scalar(select(Payment)).order_id is None
    _apply(session, _ev("order.paid", "order", _order(), eid="e2"))
    order = session.scalar(select(Order))
    session.refresh(session.scalar(select(Payment)))
    assert session.scalar(select(Payment)).order_id == order.id


def test_refund_before_its_payment_raises(session):
    with pytest.raises(DependencyMissing):
        handle_event(session, _ev("refund.processed", "refund", _refund()))
    session.rollback()
    assert _count(session, Refund) == 0


def test_refund_after_its_payment_is_stored(session):
    _apply(session, _ev("payment.captured", "payment", _payment()),
           _ev("refund.processed", "refund", _refund(), eid="e2"))
    payment, refund = session.scalar(select(Payment)), session.scalar(select(Refund))
    assert (refund.amount_paise, refund.status) == (20000, "processed")
    assert refund.payment_id == payment.id


def test_stale_failed_event_does_not_downgrade_a_captured_payment(session):
    _apply(session, _ev("payment.captured", "payment", _payment()),
           _ev("payment.failed", "payment", _payment(), eid="e2"))
    p = session.scalar(select(Payment))
    assert p.status == "captured" and p.fee_paise == 1000


def test_failed_then_captured_upgrades_the_payment(session):
    _apply(session, _ev("payment.failed", "payment", _payment()),
           _ev("payment.captured", "payment", _payment(), eid="e2"))
    p = session.scalar(select(Payment))
    assert p.status == "captured" and p.captured_at is not None


def test_replaying_the_same_event_changes_nothing(session):
    event = _ev("payment.captured", "payment", _payment())
    _apply(session, event, event)
    assert _count(session, Payment) == 1


def test_unknown_event_type_is_ignored(session):
    _apply(session, _ev("subscription.charged", "subscription", {"id": "sub_1"}))
    assert _count(session, Payment) == _count(session, Order) == 0