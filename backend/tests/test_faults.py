from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, func, select

from app.faults import build_dataset
from app.models import BankEntry, FaultLabel, Payment, Settlement, SettlementItem


@pytest.fixture
def db(session):
    for model in (FaultLabel, SettlementItem, Settlement, BankEntry, Payment):
        session.execute(delete(model))
    session.commit()
    base = datetime(2018, 1, 1, 9)
    session.add_all([
        Payment(external_id=f"p{i}", amount_paise=1000 + i * 37, status="captured",
                method="card", captured_at=base + timedelta(days=i % 10, minutes=i),
                raw={})
        for i in range(100)
    ])
    session.commit()
    return session


def test_duplicate_labels_match_injected_rows(db):
    stats = build_dataset(db, seed=1, dup_rate=0.05, short_rate=0.5)
    labels = db.scalars(select(FaultLabel)
                        .where(FaultLabel.fault_type == "duplicate_payment")).all()
    assert len(labels) == stats["duplicates_injected"] == 5
    for label in labels:
        dup = db.get(Payment, label.entity_id)
        original = db.scalar(select(Payment).where(
            Payment.external_id == label.details["duplicate_of"]))
        assert dup.external_id.endswith("-dup")
        assert (dup.amount_paise, dup.order_id, dup.method) == (
            original.amount_paise, original.order_id, original.method)
        assert label.amount_at_risk_paise == dup.amount_paise


def test_short_labels_match_broken_settlements(db):
    stats = build_dataset(db, seed=1, dup_rate=0.05, short_rate=0.5)
    labels = db.scalars(select(FaultLabel)
                        .where(FaultLabel.fault_type == "short_settlement")).all()
    assert len(labels) == stats["short_settlements_injected"] == 5

    broken = db.scalars(select(Settlement).where(
        Settlement.net_paise != Settlement.gross_paise - Settlement.fee_paise
        - Settlement.gst_paise - Settlement.refund_deduction_paise)).all()
    assert {s.id for s in broken} == {label.entity_id for label in labels}

    for label in labels:
        s = db.get(Settlement, label.entity_id)
        expected = s.gross_paise - s.fee_paise - s.gst_paise - s.refund_deduction_paise
        assert expected - s.net_paise == label.amount_at_risk_paise
        bank = db.scalar(select(BankEntry).where(
            BankEntry.reference == f"UTR-{s.external_id}"))
        assert bank.amount_paise == s.net_paise


def _signature(db):
    labels = db.scalars(select(FaultLabel)).all()
    return sorted((label.fault_type,
                   label.details.get("duplicate_of") or label.details["settlement"],
                   label.amount_at_risk_paise) for label in labels)


def test_same_seed_gives_same_faults_without_piling_up(db):
    build_dataset(db, seed=7, dup_rate=0.05, short_rate=0.5)
    first = _signature(db)
    build_dataset(db, seed=7, dup_rate=0.05, short_rate=0.5)
    assert _signature(db) == first
    assert len(first) == 10
    dup_rows = db.scalar(select(func.count()).select_from(Payment)
                         .where(Payment.external_id.like("%-dup")))
    assert dup_rows == 5