"""Fault injection with an answer key.

Every injected fault is recorded in fault_labels. Detection code must never read
that table; only the evaluation harness does.
"""
import random
from datetime import timedelta

from sqlalchemy import create_engine, delete, func, insert, select, update
from sqlalchemy.orm import Session

from app.config import DATABASE_URL
from app.models import (BankEntry, FaultLabel, Payment, Refund, Settlement,
                        SettlementItem)
from app.settlement_generator import UNSETTLED_AFTER_DAYS, generate_clean_settlements
from app.orphans import (inject_orphan_bank_credits, inject_orphan_payments,
                         restore_order_links)
from app.noise import inject_order_adjustments, restore_order_amounts
DUP_SUFFIX = "-dup"
REFUND_SUFFIX = "-rf"
BATCH = 5000


def _sample(rng: random.Random, items: list, rate: float) -> list:
    if not items or rate <= 0:
        return []
    k = min(len(items), max(1, round(len(items) * rate)))
    return rng.sample(items, k)


def _data_clock(session: Session):
    """'Now' for this dataset: the latest capture time."""
    return session.scalar(
        select(func.max(Payment.captured_at)).where(Payment.status == "captured"))


def reset_faults(session: Session) -> None:
    """Remove everything built by fault injection and settlement generation."""
    session.execute(delete(SettlementItem))
    session.execute(delete(Settlement))
    session.execute(delete(BankEntry))
    session.execute(delete(Refund))
    session.execute(delete(Payment).where(Payment.external_id.like(f"%{DUP_SUFFIX}")))
    session.execute(delete(FaultLabel))


def inject_duplicate_payments(session: Session, rng: random.Random,
                              run_id: str, rate: float) -> int:
    originals = session.execute(
        select(Payment.external_id, Payment.order_id, Payment.amount_paise,
               Payment.method, Payment.captured_at)
        .where(Payment.status == "captured", Payment.captured_at.is_not(None))
        .order_by(Payment.id)
    ).all()

    rows = []
    for ext, order_id, amount, method, captured_at in _sample(rng, originals, rate):
        rows.append({
            "external_id": f"{ext}{DUP_SUFFIX}",
            "order_id": order_id,
            "amount_paise": amount,
            "fee_paise": 0,
            "gst_paise": 0,
            "status": "captured",
            "method": method,
            "captured_at": captured_at + timedelta(seconds=rng.randint(1, 120)),
            "raw": {"injected": "duplicate_payment", "duplicate_of": ext},
        })
    for i in range(0, len(rows), BATCH):
        session.execute(insert(Payment), rows[i:i + BATCH])

    ids = dict(session.execute(
        select(Payment.external_id, Payment.id)
        .where(Payment.external_id.like(f"%{DUP_SUFFIX}"))
    ).all())
    labels = [{
        "run_id": run_id,
        "fault_type": "duplicate_payment",
        "entity_type": "payment",
        "entity_id": ids[r["external_id"]],
        "amount_at_risk_paise": r["amount_paise"],
        "details": {"duplicate_of": r["raw"]["duplicate_of"]},
    } for r in rows]
    if labels:
        session.execute(insert(FaultLabel), labels)
    return len(rows)


def inject_refunds(session: Session, rng: random.Random, rate: float) -> int:
    """Create legitimate refunds. These are not faults and get no labels.

    Each refund is created on a day that has a settlement batch, so it can always
    be deducted. Olist has no refund data, so these are simulation records.
    """
    payments = session.execute(
        select(Payment.id, Payment.external_id, Payment.amount_paise, Payment.captured_at)
        .where(Payment.status == "captured", Payment.captured_at.is_not(None),
               Payment.external_id.not_like(f"%{DUP_SUFFIX}"))
        .order_by(Payment.id)
    ).all()
    capture_dates = {captured_at.date() for _pid, _ext, _amt, captured_at in payments}

    rows = []
    for pid, ext, amount, captured_at in _sample(rng, payments, rate):
        days = [k for k in range(1, 11)
                if (captured_at + timedelta(days=k)).date() in capture_dates]
        if not days:
            continue
        created_at = captured_at + timedelta(days=rng.choice(days))
        refund_amount = amount if rng.random() < 0.5 else max(1, amount // 2)
        rows.append({
            "external_id": f"{ext}{REFUND_SUFFIX}",
            "payment_id": pid,
            "amount_paise": refund_amount,
            "status": "processed",
            "created_at": created_at,
            "raw": {"generated": True},
        })
    for i in range(0, len(rows), BATCH):
        session.execute(insert(Refund), rows[i:i + BATCH])
    return len(rows)


def inject_undeducted_refunds(session: Session, rng: random.Random,
                              run_id: str, rate: float) -> int:
    """Remove a refund's deduction from its settlement.

    The settlement and bank credit are recomputed as if the refund was never
    deducted. Only refunds that are already overdue are eligible.
    """
    as_of = _data_clock(session)
    if as_of is None:
        return 0
    cutoff = as_of - timedelta(days=UNSETTLED_AFTER_DAYS)

    rows = session.execute(
        select(SettlementItem.id, SettlementItem.settlement_id,
               Refund.id, Refund.amount_paise)
        .join(Refund, Refund.id == SettlementItem.refund_id)
        .where(Refund.created_at < cutoff)
        .order_by(SettlementItem.id)
    ).all()
    chosen = _sample(rng, rows, rate)
    if not chosen:
        return 0

    removed: dict[int, int] = {}
    labels = []
    for _item_id, sid, rid, amount in chosen:
        removed[sid] = removed.get(sid, 0) + amount
        labels.append({
            "run_id": run_id,
            "fault_type": "refund_not_deducted",
            "entity_type": "refund",
            "entity_id": rid,
            "amount_at_risk_paise": amount,
            "details": {"settlement_id": sid},
        })

    item_ids = [c[0] for c in chosen]
    for i in range(0, len(item_ids), BATCH):
        session.execute(delete(SettlementItem)
                        .where(SettlementItem.id.in_(item_ids[i:i + BATCH])))

    for sid, amount in removed.items():
        ext, gross, fee, gst, refunds = session.execute(
            select(Settlement.external_id, Settlement.gross_paise, Settlement.fee_paise,
                   Settlement.gst_paise, Settlement.refund_deduction_paise)
            .where(Settlement.id == sid)).one()
        refunds -= amount
        net = gross - fee - gst - refunds
        session.execute(update(Settlement).where(Settlement.id == sid)
                        .values(refund_deduction_paise=refunds, net_paise=net))
        session.execute(update(BankEntry).where(BankEntry.reference == f"UTR-{ext}")
                        .values(amount_paise=net))

    session.execute(insert(FaultLabel), labels)
    return len(labels)


def inject_unsettled_payments(session: Session, rng: random.Random,
                              run_id: str, rate: float) -> int:
    """Drop captured payments from their settlement batch.

    The batch stays internally consistent: gross, fee, GST, net and the bank
    credit all shrink together, as if the payment was never included.
    Only payments already overdue relative to the data clock are eligible.
    """
    as_of = _data_clock(session)
    if as_of is None:
        return 0
    cutoff = as_of - timedelta(days=UNSETTLED_AFTER_DAYS)

    rows = session.execute(
        select(SettlementItem.id, SettlementItem.settlement_id, Payment.id,
               Payment.amount_paise, Payment.fee_paise, Payment.gst_paise)
        .join(Payment, Payment.id == SettlementItem.payment_id)
        .where(Payment.status == "captured", Payment.captured_at < cutoff,
               Payment.external_id.not_like(f"%{DUP_SUFFIX}"))
        .order_by(SettlementItem.id)
    ).all()
    chosen = _sample(rng, rows, rate)
    if not chosen:
        return 0

    removed: dict[int, list[int]] = {}  # settlement_id -> [gross, fee, gst]
    labels = []
    for _item_id, sid, pid, amount, fee, gst in chosen:
        r = removed.setdefault(sid, [0, 0, 0])
        r[0] += amount
        r[1] += fee
        r[2] += gst
        labels.append({
            "run_id": run_id,
            "fault_type": "unsettled_payment",
            "entity_type": "payment",
            "entity_id": pid,
            "amount_at_risk_paise": amount,
            "details": {"settlement_id": sid},
        })

    item_ids = [c[0] for c in chosen]
    for i in range(0, len(item_ids), BATCH):
        session.execute(delete(SettlementItem)
                        .where(SettlementItem.id.in_(item_ids[i:i + BATCH])))

    for sid, (gross_d, fee_d, gst_d) in removed.items():
        ext, gross, fee, gst, refunds = session.execute(
            select(Settlement.external_id, Settlement.gross_paise, Settlement.fee_paise,
                   Settlement.gst_paise, Settlement.refund_deduction_paise)
            .where(Settlement.id == sid)).one()
        remaining = session.scalar(select(func.count()).select_from(SettlementItem)
                                   .where(SettlementItem.settlement_id == sid))
        if remaining == 0:
            session.execute(delete(BankEntry).where(BankEntry.reference == f"UTR-{ext}"))
            session.execute(delete(Settlement).where(Settlement.id == sid))
            continue
        gross, fee, gst = gross - gross_d, fee - fee_d, gst - gst_d
        net = gross - fee - gst - refunds
        session.execute(update(Settlement).where(Settlement.id == sid).values(
            gross_paise=gross, fee_paise=fee, gst_paise=gst, net_paise=net))
        session.execute(update(BankEntry).where(BankEntry.reference == f"UTR-{ext}")
                        .values(amount_paise=net))

    session.execute(insert(FaultLabel), labels)
    return len(labels)


def inject_short_settlements(session: Session, rng: random.Random,
                             run_id: str, rate: float) -> int:
    settlements = session.execute(
        select(Settlement.id, Settlement.external_id, Settlement.net_paise)
        .order_by(Settlement.batch_date)
    ).all()

    labels = []
    for sid, ext, net in _sample(rng, settlements, rate):
        shortfall = max(1, int(net * rng.uniform(0.01, 0.10)))
        session.execute(update(Settlement).where(Settlement.id == sid)
                        .values(net_paise=net - shortfall))
        session.execute(update(BankEntry).where(BankEntry.reference == f"UTR-{ext}")
                        .values(amount_paise=net - shortfall))
        labels.append({
            "run_id": run_id,
            "fault_type": "short_settlement",
            "entity_type": "settlement",
            "entity_id": sid,
            "amount_at_risk_paise": shortfall,
            "details": {"settlement": ext},
        })
    if labels:
        session.execute(insert(FaultLabel), labels)
    return len(labels)


def build_dataset(session: Session, seed: int = 42, dup_rate: float = 0.005,
                  short_rate: float = 0.05, unsettled_rate: float = 0.0,
                  refund_rate: float = 0.0, undeducted_rate: float = 0.0,
                  orphan_payment_rate: float = 0.0,
                  orphan_credit_rate: float = 0.0,
                  orphan_scope: str = "any",
                  order_noise_rate: float = 0.0) -> dict:
    run_id = f"run-{seed}"
    rng = random.Random(seed)
    restore_order_links(session)    # undo orphaned payments from a previous run
    restore_order_amounts(session)  # undo order-total adjustments from a previous run
    reset_faults(session)
    duplicates = inject_duplicate_payments(session, rng, run_id, dup_rate)
    refunds = inject_refunds(session, rng, refund_rate)
    stats = generate_clean_settlements(session)  # commits
    undeducted = inject_undeducted_refunds(session, rng, run_id, undeducted_rate)
    unsettled = inject_unsettled_payments(session, rng, run_id, unsettled_rate)
    short = inject_short_settlements(session, rng, run_id, short_rate)
    orphan_payments = inject_orphan_payments(session, rng, run_id,
                                             orphan_payment_rate, orphan_scope)
    orphan_credits = inject_orphan_bank_credits(session, rng, run_id, orphan_credit_rate)
    # Last, so a zero rate leaves every earlier random draw unchanged.
    adjusted = inject_order_adjustments(session, rng, order_noise_rate)
    session.commit()
    return {"run_id": run_id, "duplicates_injected": duplicates,
            "refunds_generated": refunds, "undeducted_injected": undeducted,
            "unsettled_injected": unsettled,
            "short_settlements_injected": short,
            "orphan_payments_injected": orphan_payments,
            "orphan_credits_injected": orphan_credits,
            "orders_adjusted": adjusted, **stats}


if __name__ == "__main__":
    import sys

    MODES = {
        "default": dict(seed=42, orphan_scope="any", orphan_payment_rate=0.002),
        "single": dict(seed=11, orphan_scope="single", orphan_payment_rate=0.005),
        "split": dict(seed=12, orphan_scope="split", orphan_payment_rate=0.05),
        "noisy": dict(seed=13, orphan_scope="any", orphan_payment_rate=0.05,
                      order_noise_rate=0.5),
    }
    mode = sys.argv[1] if len(sys.argv) > 1 else "default"
    engine = create_engine(DATABASE_URL)
    with Session(engine) as s:
        print(build_dataset(s, unsettled_rate=0.005, refund_rate=0.03,
                            undeducted_rate=0.1, orphan_credit_rate=0.02,
                            **MODES[mode]))
    engine.dispose()