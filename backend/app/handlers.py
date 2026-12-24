"""Turn webhook events into rows.

Every handler is an idempotent upsert keyed on the external id, so a redelivered
event changes nothing. Status never moves backwards: a stale event for a record
that has already progressed is ignored.
"""
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import Order, Payment, Refund, WebhookEvent


class DependencyMissing(Exception):
    """The event needs a record that has not arrived yet. The worker retries it."""


PAYMENT_RANK = {"created": 0, "failed": 1, "captured": 2}


def _ts(epoch) -> datetime:
    return datetime.fromtimestamp(int(epoch), timezone.utc).replace(tzinfo=None)


def _entity(event: WebhookEvent, kind: str) -> dict:
    return event.payload["payload"][kind]["entity"]


def _handle_order_paid(session: Session, event: WebhookEvent) -> None:
    e = _entity(event, "order")
    values = dict(amount_paise=e["amount"], currency=e.get("currency", "INR"),
                  status="paid", created_at=_ts(e["created_at"]), raw=e)
    order = session.scalar(select(Order).where(Order.external_id == e["id"]))
    if order is None:
        order = Order(external_id=e["id"], **values)
        session.add(order)
    else:
        for key, value in values.items():
            setattr(order, key, value)
    session.flush()  # we need order.id below

    # Payments that arrived before their order carry the order id only in raw.
    session.execute(text(
        "UPDATE payments SET order_id = :oid WHERE order_id IS NULL "
        "AND JSON_UNQUOTE(JSON_EXTRACT(raw, '$.order_id')) = :ext"
    ), {"oid": order.id, "ext": e["id"]})


def _handle_payment(session: Session, event: WebhookEvent, status: str) -> None:
    e = _entity(event, "payment")
    order = None
    if e.get("order_id"):
        order = session.scalar(select(Order).where(Order.external_id == e["order_id"]))
    values = dict(
        amount_paise=e["amount"], fee_paise=e.get("fee") or 0,
        gst_paise=e.get("tax") or 0, status=status, method=e.get("method"),
        captured_at=_ts(e["created_at"]) if status == "captured" else None, raw=e)

    payment = session.scalar(select(Payment).where(Payment.external_id == e["id"]))
    if payment is None:
        session.add(Payment(external_id=e["id"],
                            order_id=order.id if order else None, **values))
    elif PAYMENT_RANK[status] >= PAYMENT_RANK.get(payment.status, 0):
        for key, value in values.items():
            setattr(payment, key, value)
        if order is not None:
            payment.order_id = order.id
    # else: a stale event for a payment that already moved further. Ignore it.


def _handle_refund_processed(session: Session, event: WebhookEvent) -> None:
    e = _entity(event, "refund")
    payment = session.scalar(select(Payment).where(Payment.external_id == e["payment_id"]))
    if payment is None:
        raise DependencyMissing(f"payment {e['payment_id']} has not arrived yet")
    values = dict(payment_id=payment.id, amount_paise=e["amount"], status="processed",
                  created_at=_ts(e["created_at"]), raw=e)
    refund = session.scalar(select(Refund).where(Refund.external_id == e["id"]))
    if refund is None:
        session.add(Refund(external_id=e["id"], **values))
    else:
        for key, value in values.items():
            setattr(refund, key, value)


HANDLERS = {
    "order.paid": _handle_order_paid,
    "payment.captured": lambda s, ev: _handle_payment(s, ev, "captured"),
    "payment.failed": lambda s, ev: _handle_payment(s, ev, "failed"),
    "refund.processed": _handle_refund_processed,
}


def handle_event(session: Session, event: WebhookEvent) -> None:
    handler = HANDLERS.get(event.event_type)
    if handler is None:
        return  # unknown types are stored and acknowledged, not processed
    handler(session, event)