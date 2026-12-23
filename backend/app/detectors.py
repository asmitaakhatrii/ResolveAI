"""Detectors read only the business tables.

They must never touch the answer-key table that fault injection writes.
A test enforces this.
"""
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import Settlement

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


def detect_all(session: Session) -> list[Finding]:
    return detect_duplicate_payments(session) + detect_short_settlements(session)