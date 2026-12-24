"""Generate settlements from captured payments and processed refunds.

Simulation assumptions: 2% fee, 18% GST on the fee, T+2 calendar-day settlement.
Fees are not refunded when a payment is refunded.
"""
from datetime import datetime, time, timedelta

from sqlalchemy import create_engine, delete, insert, select, update
from sqlalchemy.orm import Session

from app.config import DATABASE_URL
from app.models import BankEntry, Payment, Refund, Settlement, SettlementItem

FEE_RATE_PCT = 2
GST_RATE_PCT = 18
SETTLEMENT_DELAY_DAYS = 2
SETTLEMENT_GRACE_DAYS = 3
UNSETTLED_AFTER_DAYS = SETTLEMENT_DELAY_DAYS + SETTLEMENT_GRACE_DAYS
BATCH = 5000


def _round_div(n: int, d: int) -> int:
    """Integer division rounding half up (for non-negative ints)."""
    return (n + d // 2) // d


def fee_for(amount_paise: int) -> int:
    return _round_div(amount_paise * FEE_RATE_PCT, 100)


def gst_for(fee_paise: int) -> int:
    return _round_div(fee_paise * GST_RATE_PCT, 100)


def _chunks(rows: list, size: int = BATCH):
    for i in range(0, len(rows), size):
        yield rows[i:i + size]


def generate_clean_settlements(session: Session) -> dict:
    # Rebuild from scratch: children first, because of foreign keys.
    session.execute(delete(SettlementItem))
    session.execute(delete(Settlement))
    session.execute(delete(BankEntry))

    payments = session.execute(
        select(Payment.id, Payment.amount_paise, Payment.captured_at)
        .where(Payment.status == "captured", Payment.captured_at.is_not(None))
    ).all()

    fee_updates = []
    batches: dict = {}  # batch_date -> list of (payment_id, amount, fee, gst)
    for pid, amount, captured_at in payments:
        fee = fee_for(amount)
        gst = gst_for(fee)
        fee_updates.append({"id": pid, "fee_paise": fee, "gst_paise": gst})
        batch_date = captured_at.date() + timedelta(days=SETTLEMENT_DELAY_DAYS)
        batches.setdefault(batch_date, []).append((pid, amount, fee, gst))

    for chunk in _chunks(fee_updates):
        session.execute(update(Payment), chunk)

    # A processed refund is deducted in the batch two days after it was created.
    refund_rows = session.execute(
        select(Refund.id, Refund.amount_paise, Refund.created_at)
        .where(Refund.status == "processed")
    ).all()
    refunds_by_date: dict = {}
    for rid, amount, created_at in refund_rows:
        batch_date = created_at.date() + timedelta(days=SETTLEMENT_DELAY_DAYS)
        if batch_date in batches:
            refunds_by_date.setdefault(batch_date, []).append((rid, amount))

    settlement_rows, bank_rows = [], []
    for batch_date, items in sorted(batches.items()):
        gross = sum(i[1] for i in items)
        fee = sum(i[2] for i in items)
        gst = sum(i[3] for i in items)
        refunds = sum(amount for _rid, amount in refunds_by_date.get(batch_date, []))
        net = gross - fee - gst - refunds
        ext = f"setl_{batch_date:%Y%m%d}"
        settlement_rows.append({
            "external_id": ext, "batch_date": batch_date,
            "gross_paise": gross, "fee_paise": fee, "gst_paise": gst,
            "refund_deduction_paise": refunds, "net_paise": net,
            "raw": {"generated": True, "payments": len(items)},
        })
        bank_rows.append({
            "reference": f"UTR-{ext}", "amount_paise": net,
            "credited_at": datetime.combine(batch_date, time(14, 0)),
            "raw": {"generated": True, "settlement": ext},
        })

    for chunk in _chunks(settlement_rows):
        session.execute(insert(Settlement), chunk)
    for chunk in _chunks(bank_rows):
        session.execute(insert(BankEntry), chunk)

    ids = dict(session.execute(select(Settlement.external_id, Settlement.id)).all())
    item_rows = [
        {"settlement_id": ids[f"setl_{batch_date:%Y%m%d}"],
         "payment_id": pid, "refund_id": None, "amount_paise": amount}
        for batch_date, items in batches.items()
        for pid, amount, _fee, _gst in items
    ]
    refund_items = [
        {"settlement_id": ids[f"setl_{batch_date:%Y%m%d}"],
         "payment_id": None, "refund_id": rid, "amount_paise": amount}
        for batch_date, rs in refunds_by_date.items()
        for rid, amount in rs
    ]
    for chunk in _chunks(item_rows + refund_items):
        session.execute(insert(SettlementItem), chunk)

    session.commit()
    return {"payments_settled": len(payments), "settlements": len(settlement_rows),
            "items": len(item_rows) + len(refund_items),
            "refunds_settled": len(refund_items), "bank_entries": len(bank_rows)}


if __name__ == "__main__":
    engine = create_engine(DATABASE_URL)
    with Session(engine) as s:
        print(generate_clean_settlements(s))
    engine.dispose()