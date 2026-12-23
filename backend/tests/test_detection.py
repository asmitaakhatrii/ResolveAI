from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.detectors import detect_duplicate_payments, detect_short_settlements
from app.evaluation import evaluate, score
from app.faults import build_dataset
from app.models import (BankEntry, FaultLabel, Order, Payment, Settlement,
                        SettlementItem)

T0 = datetime(2018, 1, 1, 10, 0, 0)


@pytest.fixture
def clean(session):
    for model in (FaultLabel, SettlementItem, Settlement, BankEntry, Payment, Order):
        session.execute(delete(model))
    session.commit()
    return session


def _order(db, ext):
    o = Order(external_id=ext, amount_paise=1000, status="delivered",
              created_at=T0, raw={})
    db.add(o)
    db.flush()
    return o


def _pay(db, ext, order, amount, at, method="card"):
    p = Payment(external_id=ext, order_id=order.id, amount_paise=amount,
                status="captured", method=method, captured_at=at, raw={})
    db.add(p)
    db.flush()
    return p


def test_score_math():
    s = score({1, 2, 3}, {2, 3, 4})
    assert (s.tp, s.fp, s.fn) == (2, 1, 1)
    assert s.precision == pytest.approx(2 / 3)
    assert s.recall == pytest.approx(2 / 3)
    empty = score(set(), set())
    assert empty.precision == 1.0 and empty.recall == 1.0


def test_duplicate_rules(clean):
    o1, o2, o3, o4 = (_order(clean, f"d{i}") for i in range(1, 5))
    _pay(clean, "a1", o1, 5000, T0)
    dup = _pay(clean, "a2", o1, 5000, T0 + timedelta(seconds=30))   # flagged
    _pay(clean, "b1", o2, 5000, T0)
    _pay(clean, "b2", o2, 5000, T0)                                 # same time: legit split
    _pay(clean, "c1", o3, 5000, T0)
    _pay(clean, "c2", o3, 5000, T0 + timedelta(minutes=10))         # outside window
    _pay(clean, "d1", o4, 5000, T0)
    _pay(clean, "d2", o4, 6000, T0 + timedelta(seconds=30))         # different amount
    clean.commit()

    found = detect_duplicate_payments(clean)
    assert {f.entity_id for f in found} == {dup.id}
    assert found[0].amount_at_risk_paise == 5000


def test_short_settlement_rule(clean):
    def settlement(ext, net):
        return Settlement(external_id=ext, batch_date=date(2018, 1, 3),
                          gross_paise=10000, fee_paise=200, gst_paise=36,
                          refund_deduction_paise=0, net_paise=net, raw={})
    ok, short, over = settlement("s_ok", 9764), settlement("s_short", 9664), settlement("s_over", 9800)
    clean.add_all([ok, short, over])
    clean.commit()

    found = detect_short_settlements(clean)
    assert [(f.entity_id, f.amount_at_risk_paise) for f in found] == [(short.id, 100)]


def test_end_to_end_scores(clean):
    orders = [_order(clean, f"e{i}") for i in range(100)]
    for i, o in enumerate(orders):
        _pay(clean, f"ep{i}", o, 1000 + i * 37, T0 + timedelta(days=i % 10, minutes=i))
    clean.commit()

    stats = build_dataset(clean, seed=3, dup_rate=0.05, short_rate=0.5)
    results = evaluate(clean, stats["run_id"])
    for fault_type in ("duplicate_payment", "short_settlement"):
        assert results[fault_type].precision == 1.0
        assert results[fault_type].recall == 1.0
    assert results["duplicate_payment"].tp == 5


def test_detectors_never_read_the_answer_key():
    source = (Path(__file__).resolve().parents[1] / "app" / "detectors.py").read_text()
    assert "fault_label" not in source.lower()
    assert "faultlabel" not in source.lower()