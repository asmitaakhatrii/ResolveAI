import random
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.faults import build_dataset
from app.matching import (OrderIndex, OrderRec, Orphan, match_balance_tolerant,
                          match_by_balance, match_exact_amount)
from app.models import Order
from app.ranker import (FEATURES, candidate_features, fit_ranker, rank_candidates,
                        training_rows)

T = datetime(2018, 1, 10, 12)


def test_tolerant_rule_finds_an_adjusted_order_the_strict_rules_miss():
    index = OrderIndex([
        OrderRec(1, 10000, T - timedelta(hours=1), 0),
        OrderRec(2, 10000, T - timedelta(hours=5), 0),
    ])
    orphan = Orphan(9, 9000, T, "card")  # the order total was adjusted by 10%
    assert match_exact_amount(orphan, index) is None
    assert match_by_balance(orphan, index) is None
    assert match_balance_tolerant(orphan, index) == 1  # nearest in time wins


def test_tolerant_rule_rejects_candidates_outside_the_tolerance():
    index = OrderIndex([OrderRec(1, 10000, T - timedelta(hours=1), 0)])
    assert match_balance_tolerant(Orphan(9, 5000, T, "card"), index) is None


def test_features_have_the_expected_shape_and_ranks():
    cands = [OrderRec(i, 10000 + i * 100, T - timedelta(hours=i + 1), 0)
             for i in range(5)]
    feats = candidate_features(Orphan(1, 10000, T, "card"), cands)
    assert feats.shape == (5, len(FEATURES))
    col = FEATURES.index
    assert feats[0, col("rel_diff_total")] == 0.0  # candidate 0 matches exactly
    assert feats[0, col("balance_diff_rank")] == 0.0  # and is the best candidate
    assert feats[:, col("gap_rank")].tolist() == pytest.approx([0, .25, .5, .75, 1])


def test_ranker_learns_the_amount_and_time_signal():
    rng = random.Random(0)
    start = datetime(2018, 1, 1)
    orders = [OrderRec(i, rng.randint(1000, 50000), start + timedelta(minutes=17 * i), 0)
              for i in range(300)]
    index = OrderIndex(orders)
    orphans, truth = [], {}
    for k, order in enumerate(rng.sample(orders, 150)):
        amount = max(1, int(order.amount * rng.uniform(0.9, 1.1)))
        orphans.append(Orphan(k, amount, order.created_at + timedelta(minutes=30), "card"))
        truth[k] = order.id
    train, test = orphans[:100], orphans[100:]

    x, y = training_rows(train, truth, index, random.Random(1))
    model = fit_ranker(x, y)
    hits = sum(rank_candidates(model, o, index)[0] == truth[o.id] for o in test)
    assert hits / len(test) >= 0.7


@pytest.fixture
def orders(session):
    base = datetime(2018, 1, 1, 9)
    for i in range(80):
        session.add(Order(external_id=f"o{i}", amount_paise=10000 + 137 * i,
                          status="delivered", created_at=base + timedelta(hours=i),
                          raw={}))
    session.commit()
    return {f"o{i}": 10000 + 137 * i for i in range(80)}


def _state(session):
    return {ext: (amount, raw) for ext, amount, raw in session.execute(
        select(Order.external_id, Order.amount_paise, Order.raw))}


def test_adjustments_are_applied_and_fully_restored(session, orders):
    stats = build_dataset(session, seed=3, dup_rate=0.0, short_rate=0.0,
                          order_noise_rate=0.5)
    assert stats["orders_adjusted"] == 40
    state = _state(session)
    adjusted = {ext: v for ext, v in state.items() if "_adjusted_from" in v[1]}
    assert len(adjusted) == 40
    for ext, (amount, raw) in adjusted.items():
        original = orders[ext]
        assert raw["_adjusted_from"] == original
        assert amount != original
        assert 0.79 * original <= amount <= 1.21 * original
    for ext, (amount, _raw) in state.items():
        if ext not in adjusted:
            assert amount == orders[ext]

    build_dataset(session, seed=3, dup_rate=0.0, short_rate=0.0, order_noise_rate=0.0)
    for ext, (amount, raw) in _state(session).items():
        assert amount == orders[ext] and "_adjusted_from" not in raw


@pytest.mark.parametrize("module", ["matching.py", "ranker.py"])
def test_matching_code_never_reads_the_stored_source_record(module):
    source = (Path(__file__).resolve().parents[1] / "app" / module).read_text()
    assert not re.search(r"\braw\b", source)