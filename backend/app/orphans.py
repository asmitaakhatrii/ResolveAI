"""Orphan faults: records that cannot be matched to their counterpart.

Orphaning a payment is destructive (it clears order_id), so restore_order_links
must run before every rebuild.
"""
import random
from datetime import datetime, time

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.orm import Session

from app.models import BankEntry, FaultLabel, Payment, Settlement

DUP_SUFFIX = "-dup"  # must match faults.DUP_SUFFIX (a test checks this)
ORPHAN_PREFIX = "UTR-X"
BATCH = 5000
SCOPES = ("any", "single", "split")


def _sample(rng: random.Random, items: list, rate: float) -> list:
    if not items or rate <= 0:
        return []
    k = min(len(items), max(1, round(len(items) * rate)))
    return rng.sample(items, k)


def restore_order_links(session: Session) -> None:
    """Re-link payments whose order_id was cleared, using the order id in raw."""
    session.execute(text(
        "UPDATE payments p JOIN orders o "
        "ON o.external_id = "
        "(JSON_UNQUOTE(JSON_EXTRACT(p.raw, '$.order_id')) COLLATE utf8mb4_0900_ai_ci) "
        "SET p.order_id = o.id WHERE p.order_id IS NULL"
    ))


def inject_orphan_payments(session: Session, rng: random.Random, run_id: str,
                           rate: float, scope: str = "any") -> int:
    """Clear order_id on captured payments.

    scope: 'any' (all payments), 'single' (orders with exactly one payment),
    'split' (orders paid in two or more parts). Duplicates and their originals
    are excluded so duplicate detection (which joins on order_id) stays measurable.
    """
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}")

    dup_ids = session.scalars(
        select(Payment.external_id).where(Payment.external_id.like(f"%{DUP_SUFFIX}"))
    ).all()
    protected = {e[:-len(DUP_SUFFIX)] for e in dup_ids}

    counts = dict(session.execute(
        select(Payment.order_id, func.count())
        .where(Payment.order_id.is_not(None),
               Payment.external_id.not_like(f"%{DUP_SUFFIX}"))
        .group_by(Payment.order_id)
    ).all())
    rows = session.execute(
        select(Payment.id, Payment.external_id, Payment.amount_paise, Payment.order_id)
        .where(Payment.status == "captured", Payment.order_id.is_not(None),
               Payment.external_id.not_like(f"%{DUP_SUFFIX}"))
        .order_by(Payment.id)
    ).all()

    eligible = [r for r in rows if r[1] not in protected]
    if scope == "single":
        eligible = [r for r in eligible if counts[r[3]] == 1]
    elif scope == "split":
        eligible = [r for r in eligible if counts[r[3]] >= 2]

    chosen = _sample(rng, eligible, rate)
    if not chosen:
        return 0

    ids = [c[0] for c in chosen]
    for i in range(0, len(ids), BATCH):
        session.execute(update(Payment).where(Payment.id.in_(ids[i:i + BATCH]))
                        .values(order_id=None))
    labels = [{
        "run_id": run_id, "fault_type": "orphan_payment", "entity_type": "payment",
        "entity_id": pid, "amount_at_risk_paise": amount,
        "details": {"external_id": ext, "scope": scope},
    } for pid, ext, amount, _order_id in chosen]
    for i in range(0, len(labels), BATCH):
        session.execute(insert(FaultLabel), labels[i:i + BATCH])
    return len(labels)


def inject_orphan_bank_credits(session: Session, rng: random.Random,
                               run_id: str, rate: float) -> int:
    """Add bank credits that match no settlement."""
    dates = session.scalars(
        select(Settlement.batch_date).distinct().order_by(Settlement.batch_date)
    ).all()
    if not dates or rate <= 0:
        return 0
    count = max(1, round(len(dates) * rate))

    rows = []
    for n in range(count):
        rows.append({
            "reference": f"{ORPHAN_PREFIX}{n:06d}",
            "amount_paise": rng.randint(50_000, 5_000_000),
            "credited_at": datetime.combine(rng.choice(dates), time(15, 30)),
            "raw": {"injected": "orphan_bank_credit"},
        })
    session.execute(insert(BankEntry), rows)

    ids = dict(session.execute(
        select(BankEntry.reference, BankEntry.id)
        .where(BankEntry.reference.like(f"{ORPHAN_PREFIX}%"))
    ).all())
    labels = [{
        "run_id": run_id, "fault_type": "orphan_bank_credit",
        "entity_type": "bank_entry", "entity_id": ids[r["reference"]],
        "amount_at_risk_paise": r["amount_paise"],
        "details": {"reference": r["reference"]},
    } for r in rows]
    session.execute(insert(FaultLabel), labels)
    return len(labels)