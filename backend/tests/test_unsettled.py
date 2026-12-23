from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select

from app.detectors import detect_unsettled_payments
from app.evaluation import evaluate
from app.faults import build_dataset
from app.models import BankEntry, FaultLabel, Payment, Settlement, SettlementItem

T0 = datetime(2018, 1, 1, 10)


@pytest.fixture
def clean(session):
    for model in (FaultLabel, SettlementItem, Settlement, BankEntry, Payment):
        session.execute(delete(model))
    session.commit()
    return session


def _pay(db, ext, at, status="captured", amount=5000):
    p = Payment(external_id=ext, amount_paise=amount, status=status,
                method="card", captured_at=at, raw={})
    db.add(p)
    db.flush()
    return p


def test_unsettled_rules(clean):
    old_unsettled = _pay(clean, "u1", T0)
    old_settled = _pay(clean, "u2", T0)
    _pay(clean, "u3", T0, status="failed")                    # failed: never due
    _pay(clean, "u4", T0 + timedelta(days=30))                # latest capture sets the clock
    _pay(clean, "u5", T0 + timedelta(days=28))                # unsettled but not yet overdue

    s = Settlement(external_id="s1", batch_date=date(2018, 1, 3), gross_paise=5000,
                   fee_paise=100, gst_paise=18, refund_deduction_paise=0,
                   net_paise=4882, raw={})
    clean.add(s)
    clean.flush()
    clean.add(SettlementItem(settlement_id=s.id, payment_id=old_settled.id,
                             refund_id=None, amount_paise=5000))
    clean.commit()

    found = detect_unsettled_payments(clean)
    assert {f.entity_id for f in found} == {old_unsettled.id}
    assert found[0].amount_at_risk_paise == 5000


def test_empty_database_returns_nothing(clean):
    assert detect_unsettled_payments(clean) == []


def _seed_payments(db, n=100):
    base = datetime(2018, 1, 1, 9)
    db.add_all([
        Payment(external_id=f"p{i}", amount_paise=1000 + i * 37, status="captured",
                method="card", captured_at=base + timedelta(days=i % 10, minutes=i),
                raw={})
        for i in range(n)
    ])
    db.commit()


def test_injection_keeps_batches_consistent(clean):
    _seed_payments(clean)
    stats = build_dataset(clean, seed=5, dup_rate=0.0, short_rate=0.0, unsettled_rate=0.1)
    labels = clean.scalars(select(FaultLabel)
                           .where(FaultLabel.fault_type == "unsettled_payment")).all()
    assert len(labels) == stats["unsettled_injected"] > 0

    for label in labels:
        assert clean.scalar(select(func.count()).select_from(SettlementItem)
                            .where(SettlementItem.payment_id == label.entity_id)) == 0

    sums = {sid: int(total) for sid, total in clean.execute(
        select(SettlementItem.settlement_id, func.sum(SettlementItem.amount_paise))
        .group_by(SettlementItem.settlement_id)).all()}
    for s in clean.scalars(select(Settlement)).all():
        assert sums[s.id] == s.gross_paise
        assert s.net_paise == s.gross_paise - s.fee_paise - s.gst_paise - s.refund_deduction_paise
        bank = clean.scalar(select(BankEntry).where(
            BankEntry.reference == f"UTR-{s.external_id}"))
        assert bank.amount_paise == s.net_paise


def test_end_to_end_scores(clean):
    _seed_payments(clean)
    stats = build_dataset(clean, seed=5, dup_rate=0.0, short_rate=0.0, unsettled_rate=0.1)
    results = evaluate(clean, stats["run_id"])
    assert results["unsettled_payment"].tp == stats["unsettled_injected"]
    assert results["unsettled_payment"].precision == 1.0
    assert results["unsettled_payment"].recall == 1.0