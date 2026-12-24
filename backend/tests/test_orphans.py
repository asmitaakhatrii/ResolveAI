from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app import faults, orphans
from app.detectors import detect_orphan_bank_credits, detect_orphan_payments
from app.evaluation import evaluate
from app.faults import build_dataset
from app.models import BankEntry, FaultLabel, Order, Payment, Settlement


@pytest.fixture
def db(session):
    base = datetime(2018, 1, 1, 9)
    for i in range(100):
        order = Order(external_id=f"o{i}", amount_paise=1000 + i * 37,
                      status="delivered", created_at=base, raw={})
        session.add(order)
        session.flush()
        session.add(Payment(
            external_id=f"p{i}", order_id=order.id, amount_paise=1000 + i * 37,
            status="captured", method="card",
            captured_at=base + timedelta(days=i % 10, minutes=i),
            raw={"order_id": f"o{i}"}))
    session.commit()
    return session


def _labels(db, fault_type):
    return db.scalars(select(FaultLabel)
                      .where(FaultLabel.fault_type == fault_type)).all()


def test_orphan_payments_detected_and_duplicates_unharmed(db):
    stats = build_dataset(db, seed=4, dup_rate=0.1, short_rate=0.0,
                          orphan_payment_rate=0.1)
    labels = _labels(db, "orphan_payment")
    assert len(labels) == stats["orphan_payments_injected"] > 0
    for label in labels:
        payment = db.get(Payment, label.entity_id)
        assert payment.order_id is None
        assert not payment.external_id.endswith("-dup")

    found = {f.entity_id for f in detect_orphan_payments(db)}
    assert found == {label.entity_id for label in labels}

    results = evaluate(db, stats["run_id"])
    for fault_type in ("orphan_payment", "duplicate_payment"):
        assert results[fault_type].precision == 1.0
        assert results[fault_type].recall == 1.0


def test_orphan_bank_credits_detected(db):
    stats = build_dataset(db, seed=4, dup_rate=0.0, short_rate=0.0,
                          orphan_credit_rate=0.5)
    labels = _labels(db, "orphan_bank_credit")
    assert len(labels) == stats["orphan_credits_injected"] > 0
    for label in labels:
        assert db.get(BankEntry, label.entity_id).reference.startswith("UTR-X")

    found = {f.entity_id for f in detect_orphan_bank_credits(db)}
    assert found == {label.entity_id for label in labels}

    settlements = db.scalar(select(func.count()).select_from(Settlement))
    credits = db.scalar(select(func.count()).select_from(BankEntry))
    assert credits == settlements + len(labels)


def test_rebuild_restores_order_links(db):
    build_dataset(db, seed=4, dup_rate=0.0, short_rate=0.0, orphan_payment_rate=0.2)
    missing = select(func.count()).select_from(Payment).where(Payment.order_id.is_(None))
    assert db.scalar(missing) > 0

    build_dataset(db, seed=4, dup_rate=0.0, short_rate=0.0, orphan_payment_rate=0.0)
    assert db.scalar(missing) == 0
    assert db.scalar(select(func.count()).select_from(FaultLabel)) == 0


def test_duplicate_suffix_constants_agree():
    assert faults.DUP_SUFFIX == orphans.DUP_SUFFIX