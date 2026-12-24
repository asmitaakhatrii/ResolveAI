"""Detectors read only the business tables.

They must never touch the answer-key table that fault injection writes.
A test enforces this.
"""
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import BankEntry, Payment, Refund, Settlement, SettlementItem
from app.settlement_generator import UNSETTLED_AFTER_DAYS

DUP_WINDOW_SECONDS = 300


@dataclass(frozen=True)
class Finding:
    fault_type: str
    entity_type: str
    entity_id: int
    amount_at_risk_paise: int


# A payment is a likely duplicate if an earlier captured payment on the same
# order has the same amount and method and was captured within the window.
# Same-timestamp pairs are NOT flagged: Olist gives every payment on an order
# the same capture time, so simultaneous split payments look identical.
_DUP_SQL = text("""
    SELECT DISTINCT p2.id, p2.amount_paise
    FROM payments p1
    JOIN payments p2
      ON p1.order_id = p2.order_id
     AND p1.amount_paise = p2.amount_paise
     AND p1.method = p2.method
     AND p2.captured_at > p1.captured_at
     AND p2.captured_at <= DATE_ADD(p1.captured_at, INTERVAL :window SECOND)
    WHERE p1.status = 'captured' AND p2.status = 'captured'
""")


def _overdue_cutoff(session: Session):
    """Items created before this are due. 'Now' is the latest capture time."""
    as_of = session.scalar(
        select(func.max(Payment.captured_at)).where(Payment.status == "captured"))
    if as_of is None:
        return None
    return as_of - timedelta(days=UNSETTLED_AFTER_DAYS)


def detect_duplicate_payments(session: Session,
                              window_seconds: int = DUP_WINDOW_SECONDS) -> list[Finding]:
    rows = session.execute(_DUP_SQL, {"window": window_seconds}).all()
    return [Finding("duplicate_payment", "payment", pid, amount) for pid, amount in rows]


def detect_short_settlements(session: Session) -> list[Finding]:
    rows = session.execute(select(
        Settlement.id, Settlement.gross_paise, Settlement.fee_paise,
        Settlement.gst_paise, Settlement.refund_deduction_paise, Settlement.net_paise,
    )).all()
    findings = []
    for sid, gross, fee, gst, refunds, net in rows:
        expected = gross - fee - gst - refunds
        if net < expected:
            findings.append(Finding("short_settlement", "settlement", sid, expected - net))
    return findings


def detect_unsettled_payments(session: Session) -> list[Finding]:
    """Captured payments with no settlement item, once they are overdue."""
    cutoff = _overdue_cutoff(session)
    if cutoff is None:
        return []
    settled = select(SettlementItem.id).where(SettlementItem.payment_id == Payment.id).exists()
    rows = session.execute(
        select(Payment.id, Payment.amount_paise)
        .where(Payment.status == "captured", Payment.captured_at < cutoff, ~settled)
    ).all()
    return [Finding("unsettled_payment", "payment", pid, amount) for pid, amount in rows]


def detect_undeducted_refunds(session: Session) -> list[Finding]:
    """Processed refunds with no settlement item, once they are overdue."""
    cutoff = _overdue_cutoff(session)
    if cutoff is None:
        return []
    deducted = select(SettlementItem.id).where(SettlementItem.refund_id == Refund.id).exists()
    rows = session.execute(
        select(Refund.id, Refund.amount_paise)
        .where(Refund.status == "processed", Refund.created_at < cutoff, ~deducted)
    ).all()
    return [Finding("refund_not_deducted", "refund", rid, amount) for rid, amount in rows]


def detect_orphan_payments(session: Session) -> list[Finding]:
    """Captured payments that are not linked to any order."""
    rows = session.execute(
        select(Payment.id, Payment.amount_paise)
        .where(Payment.status == "captured", Payment.order_id.is_(None))
    ).all()
    return [Finding("orphan_payment", "payment", pid, amount) for pid, amount in rows]


def detect_orphan_bank_credits(session: Session) -> list[Finding]:
    """Bank credits whose reference matches no settlement (UTR-<settlement id>)."""
    matched = select(Settlement.id).where(
        func.concat("UTR-", Settlement.external_id) == BankEntry.reference).exists()
    rows = session.execute(
        select(BankEntry.id, BankEntry.amount_paise).where(~matched)
    ).all()
    return [Finding("orphan_bank_credit", "bank_entry", bid, amount) for bid, amount in rows]


def detect_all(session: Session) -> list[Finding]:
    return (detect_duplicate_payments(session)
            + detect_short_settlements(session)
            + detect_unsettled_payments(session)
            + detect_undeducted_refunds(session)
            + detect_orphan_payments(session)
            + detect_orphan_bank_credits(session))