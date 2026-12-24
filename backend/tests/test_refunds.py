from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.detectors import detect_undeducted_refunds
from app.evaluation import evaluate
from app.faults import build_dataset
from app.models import BankEntry, FaultLabel, Payment, Refund, Settlement, SettlementItem


@pytest.fixture
def db(session):
    base = datetime(2018, 1, 1, 9)
    session.add_all([
        Payment(external_id=f"p{i}", amount_paise=1000 + i * 37, status="captured",
                method="card", captured_at=base + timedelta(days=i % 10, minutes=i),
                raw={})
        for i in range(100)
    ])
    session.commit()
    return session


def _assert_settlements_consistent(db):
    pay_sums = {sid: int(total) for sid, total in db.execute(
        select(SettlementItem.settlement_id, func.sum(SettlementItem.amount_paise))
        .where(SettlementItem.payment_id.is_not(None))
        .group_by(SettlementItem.settlement_id)).all()}
    ref_sums = {sid: int(total) for sid, total in db.execute(
        select(SettlementItem.settlement_id, func.sum(SettlementItem.amount_paise))
        .where(SettlementItem.refund_id.is_not(None))
        .group_by(SettlementItem.settlement_id)).all()}
    for s in db.scalars(select(Settlement)).all():
        assert pay_sums.get(s.id, 0) == s.gross_paise
        assert ref_sums.get(s.id, 0) == s.refund_deduction_paise
        assert s.net_paise == s.gross_paise - s.fee_paise - s.gst_paise - s.refund_deduction_paise
        bank = db.scalar(select(BankEntry).where(
            BankEntry.reference == f"UTR-{s.external_id}"))
        assert bank.amount_paise == s.net_paise


def test_clean_refunds_are_fully_deducted(db):
    stats = build_dataset(db, seed=5, dup_rate=0.0, short_rate=0.0, refund_rate=0.5)
    assert stats["refunds_generated"] > 0
    assert stats["refunds_settled"] == stats["refunds_generated"]
    for refund in db.scalars(select(Refund)).all():
        assert db.scalar(select(func.count()).select_from(SettlementItem)
                         .where(SettlementItem.refund_id == refund.id)) == 1
    _assert_settlements_consistent(db)
    assert detect_undeducted_refunds(db) == []


def test_undeducted_refund_fault_is_labelled_and_detected(db):
    stats = build_dataset(db, seed=5, dup_rate=0.0, short_rate=0.0,
                          refund_rate=0.5, undeducted_rate=0.5)
    labels = db.scalars(select(FaultLabel)
                        .where(FaultLabel.fault_type == "refund_not_deducted")).all()
    assert len(labels) == stats["undeducted_injected"] > 0
    for label in labels:
        assert db.scalar(select(func.count()).select_from(SettlementItem)
                         .where(SettlementItem.refund_id == label.entity_id)) == 0
    _assert_settlements_consistent(db)

    results = evaluate(db, stats["run_id"])
    assert results["refund_not_deducted"].tp == len(labels)
    assert results["refund_not_deducted"].precision == 1.0
    assert results["refund_not_deducted"].recall == 1.0