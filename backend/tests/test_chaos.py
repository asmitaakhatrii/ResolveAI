import random

from sqlalchemy import delete, func, select

from app.handlers import handle_event
from app.ingestion import store_event
from app.models import Order, Payment, Refund, WebhookEvent
from app.stream import DEAD_STREAM, GROUP, RETRY_ZSET, STREAM, enqueue
from app.worker import Worker

NOW = 1_514_800_000


def make_events(n=30):
    events = []

    def add(eid, etype, kind, entity):
        events.append((eid, etype, {"event": etype, "payload": {kind: {"entity": entity}}}))

    for i in range(n):
        oid, pid = f"order_{i}", f"pay_{i}"
        payment = {"id": pid, "order_id": oid, "amount": 10000 + i, "method": "card",
                   "fee": 200 + i, "tax": 36, "created_at": NOW + i}
        add(f"e_order_{i}", "order.paid", "order",
            {"id": oid, "amount": 10000 + i, "currency": "INR",
             "status": "paid", "created_at": NOW + i})
        add(f"e_pay_{i}", "payment.captured", "payment", payment)
        if i % 3 == 0:  # a refund, which can arrive before its payment
            add(f"e_refund_{i}", "refund.processed", "refund",
                {"id": f"rfnd_{i}", "payment_id": pid, "amount": 5000,
                 "created_at": NOW + i})
        if i % 5 == 0:  # a stale failure for a payment that was in fact captured
            add(f"e_stale_{i}", "payment.failed", "payment", payment)
        if i % 7 == 0:  # a payment that really failed
            add(f"e_fail_{i}", "payment.failed", "payment", {**payment, "id": f"payf_{i}"})
    return events


def _store(session, events):
    ids = {}
    for eid, etype, payload in events:
        store_event(session, "razorpay", eid, etype, payload)
        session.commit()
        ids[eid] = session.scalar(
            select(WebhookEvent.id).where(WebhookEvent.external_id == eid))
    return ids


def _drain(r, worker, limit=300):
    for _ in range(limit):
        handled = worker.process_once(block_ms=20)
        if (handled == 0 and r.zcard(RETRY_ZSET) == 0
                and r.xpending(STREAM, GROUP)["pending"] == 0):
            return
    raise AssertionError("queue did not drain")


def _snapshot(session):
    session.rollback()  # a fresh view of what the worker committed
    order_names = {o.id: o.external_id for o in session.scalars(select(Order))}
    payments = {p.id: p for p in session.scalars(select(Payment))}
    return {
        "orders": sorted((o.external_id, o.amount_paise, o.status)
                         for o in session.scalars(select(Order))),
        "payments": sorted((p.external_id, p.amount_paise, p.fee_paise, p.gst_paise,
                            p.status, p.method, order_names.get(p.order_id))
                           for p in payments.values()),
        "refunds": sorted((rf.external_id, payments[rf.payment_id].external_id,
                           rf.amount_paise, rf.status)
                          for rf in session.scalars(select(Refund))),
    }


def _reset(session, r):
    for model in (Refund, Payment, Order, WebhookEvent):
        session.execute(delete(model))
    session.commit()
    r.flushdb()


def test_shuffled_and_duplicated_events_converge_to_the_clean_state(session, r):
    events = make_events()

    # Clean run: every event once, in order.
    ids = _store(session, events)
    worker = Worker(r, handler=handle_event, backoff=(0,))
    for eid, _t, _p in events:
        enqueue(r, ids[eid])
    _drain(r, worker)
    clean = _snapshot(session)
    assert len(clean["orders"]) == 30
    assert len(clean["payments"]) == 35
    assert len(clean["refunds"]) == 10
    assert all(row[4] == "captured" for row in clean["payments"]
               if row[0].startswith("pay_"))
    assert all(row[4] == "failed" for row in clean["payments"]
               if row[0].startswith("payf_"))
    assert all(row[6] is not None for row in clean["payments"])  # all linked

    # Chaos run: every event delivered 1 to 3 times, in random order.
    _reset(session, r)
    rng = random.Random(1234)
    ids = _store(session, events)
    deliveries = [ids[eid] for eid, _t, _p in events for _ in range(rng.randint(1, 3))]
    rng.shuffle(deliveries)
    worker = Worker(r, handler=handle_event, backoff=(0,))
    for row_id in deliveries:
        enqueue(r, row_id)
    _drain(r, worker)

    assert _snapshot(session) == clean
    assert r.xlen(DEAD_STREAM) == 0
    unprocessed = session.scalar(select(func.count()).select_from(WebhookEvent)
                                 .where(WebhookEvent.processed_at.is_(None)))
    assert unprocessed == 0