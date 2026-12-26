"""Match orphan payments (no order link) to orders.

Uses only the payment's amount and capture time and the orders' amounts, times
and accounting. It never reads the original source record stored on the payment
(that record contains the answer); a test enforces this.
"""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Order, Payment

WINDOW = timedelta(days=5)


@dataclass(frozen=True)
class OrderRec:
    id: int
    amount: int
    created_at: datetime
    linked: int  # paise already attributed to this order by linked payments


@dataclass(frozen=True)
class Orphan:
    id: int
    amount: int
    captured_at: datetime
    method: str | None


class OrderIndex:
    """Orders sorted by creation time, for fast time-window lookups."""

    def __init__(self, orders: list[OrderRec]):
        self.orders = sorted(orders, key=lambda o: o.created_at)
        self.times = [o.created_at for o in self.orders]

    def candidates(self, captured_at: datetime) -> list[OrderRec]:
        lo = bisect_left(self.times, captured_at - WINDOW)
        hi = bisect_right(self.times, captured_at)  # an order precedes its payment
        return self.orders[lo:hi]


def load_index(session: Session) -> OrderIndex:
    linked = {oid: int(total) for oid, total in session.execute(
        select(Payment.order_id, func.sum(Payment.amount_paise))
        .where(Payment.order_id.is_not(None), Payment.status == "captured")
        .group_by(Payment.order_id)
    ).all()}
    rows = session.execute(
        select(Order.id, Order.amount_paise, Order.created_at)
        .where(Order.amount_paise > 0)
    ).all()
    return OrderIndex([OrderRec(i, a, c, linked.get(i, 0)) for i, a, c in rows])


def load_orphans(session: Session) -> list[Orphan]:
    rows = session.execute(
        select(Payment.id, Payment.amount_paise, Payment.captured_at, Payment.method)
        .where(Payment.status == "captured", Payment.order_id.is_(None),
               Payment.captured_at.is_not(None))
    ).all()
    return [Orphan(*r) for r in rows]


def _nearest(hits: list[OrderRec], captured_at: datetime) -> int | None:
    best = min(hits, key=lambda o: captured_at - o.created_at, default=None)
    return best.id if best else None


def match_exact_amount(orphan: Orphan, index: OrderIndex) -> int | None:
    """The payment equals the whole order amount. Fails on split payments."""
    hits = [o for o in index.candidates(orphan.captured_at) if o.amount == orphan.amount]
    return _nearest(hits, orphan.captured_at)


def match_by_balance(orphan: Orphan, index: OrderIndex) -> int | None:
    """The payment equals what is still unpaid on the order."""
    hits = [o for o in index.candidates(orphan.captured_at)
            if o.amount - o.linked == orphan.amount]
    return _nearest(hits, orphan.captured_at)

TOLERANCE = 0.25


def match_balance_tolerant(orphan: Orphan, index: OrderIndex) -> int | None:
    """Like match_by_balance, but lets the order total be off by up to 25%."""
    hits = [o for o in index.candidates(orphan.captured_at)
            if abs(o.amount - o.linked - orphan.amount) <= TOLERANCE * o.amount]
    return _nearest(hits, orphan.captured_at)
MATCHERS = {"exact_amount": match_exact_amount, "balance": match_by_balance,
            "balance_tolerant": match_balance_tolerant}