import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.faults import build_dataset
from app.matching import (OrderIndex, OrderRec, Orphan, match_by_balance,
                          match_exact_amount)
from app.models import FaultLabel, Order, Payment

T = datetime(2018, 1, 10, 12)


def _order(oid, amount, hours_before=1, linked=0):
    return OrderRec(oid, amount, T - timedelta(hours=hours_before), linked)


def _orphan(amount):
    return Orphan(99, amount, T, "card")


def test_exact_amount_picks_the_nearest_order_in_time():
    index = OrderIndex([_order(1, 5000, hours_before=30), _order(2, 5000, hours_before=2),
                        _order(3, 7000)])
    assert match_exact_amount(_orphan(5000), index) == 2


def test_orders_outside_the_window_are_not_candidates():
    index = OrderIndex([_order(1, 5000, hours_before=24 * 10)])
    assert match_exact_amount(_orphan(5000), index) is None


def test_an_order_created_after_the_payment_is_not_a_candidate():
    index = OrderIndex([_order(1, 5000, hours_before=-3)])
    assert match_exact_amount(_orphan(5000), index) is None


def test_exact_amount_cannot_match_a_split_payment():
    index = OrderIndex([_order(1, 10000, linked=4000)])
    assert match_exact_amount(_orphan(6000), index) is None


def test_balance_rule_matches_a_split_payment():
    index = OrderIndex([
        _order(1, 10000, linked=4000),                 # 6000 still unpaid: the answer
        _order(2, 6000, hours_before=2, linked=6000),  # exact amount but fully paid
    ])
    assert match_by_balance(_orphan(6000), index) == 1


def test_balance_rule_ignores_fully_paid_orders():
    index = OrderIndex([_order(1, 5000, linked=5000)])
    assert match_by_balance(_orphan(5000), index) is None


@pytest.fixture
def db(session):
    base = datetime(2018, 1, 1, 9)
    for i in range(60):
        amount = 10000 + 137 * i
        captured = base + timedelta(days=i % 10, minutes=i)
        order = Order(external_id=f"o{i}", amount_paise=amount, status="delivered",
                      created_at=captured - timedelta(hours=1), raw={})
        session.add(order)
        session.flush()
        first = amount * 6 // 10
        parts = [amount] if i % 2 == 0 else [first, amount - first]
        for n, part in enumerate(parts):
            session.add(Payment(external_id=f"p{i}-{n}", order_id=order.id,
                                amount_paise=part, status="captured", method="card",
                                captured_at=captured, raw={"order_id": f"o{i}"}))
    session.commit()
    return session


@pytest.mark.parametrize("scope, parity", [("single", 0), ("split", 1)])
def test_scope_controls_which_payments_are_orphaned(db, scope, parity):
    build_dataset(db, seed=2, dup_rate=0.0, short_rate=0.0,
                  orphan_payment_rate=0.3, orphan_scope=scope)
    labels = db.scalars(select(FaultLabel)
                        .where(FaultLabel.fault_type == "orphan_payment")).all()
    assert labels
    for label in labels:
        order_number = int(db.get(Payment, label.entity_id).raw["order_id"][1:])
        assert order_number % 2 == parity  # even orders have one payment, odd have two
        assert label.details["scope"] == scope


def test_unknown_scope_is_rejected(db):
    with pytest.raises(ValueError):
        build_dataset(db, seed=2, dup_rate=0.0, short_rate=0.0,
                      orphan_payment_rate=0.1, orphan_scope="bogus")


def test_matchers_never_read_the_stored_source_record():
    source = (Path(__file__).resolve().parents[1] / "app" / "matching.py").read_text()
    assert not re.search(r"\braw\b", source)