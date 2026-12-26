"""Legitimate order-total adjustments (discounts, shipping, rounding).

These are not faults and get no labels. They make an order's total differ from the
sum of its payments, as real orders do. The original total is kept in orders.raw
so every rebuild can restore it.
"""
import random

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.models import Order

BATCH = 5000


def restore_order_amounts(session: Session) -> None:
    session.execute(text(
        "UPDATE orders SET "
        "amount_paise = CAST(JSON_UNQUOTE(JSON_EXTRACT(raw, '$._adjusted_from')) "
        "AS UNSIGNED), "
        "raw = JSON_REMOVE(raw, '$._adjusted_from') "
        "WHERE JSON_EXTRACT(raw, '$._adjusted_from') IS NOT NULL"
    ))


def inject_order_adjustments(session: Session, rng: random.Random, rate: float) -> int:
    if rate <= 0:
        return 0
    rows = session.execute(
        select(Order.id, Order.amount_paise, Order.raw)
        .where(Order.amount_paise > 0).order_by(Order.id)
    ).all()
    if not rows:
        return 0
    chosen = rng.sample(rows, min(len(rows), max(1, round(len(rows) * rate))))

    updates = []
    for oid, amount, raw in chosen:
        delta = max(1, int(amount * rng.uniform(0.02, 0.20)))
        new_amount = max(1, amount + rng.choice((-1, 1)) * delta)
        updates.append({"id": oid, "amount_paise": new_amount,
                        "raw": {**raw, "_adjusted_from": amount}})
    for i in range(0, len(updates), BATCH):
        session.execute(update(Order), updates[i:i + BATCH])
    return len(updates)