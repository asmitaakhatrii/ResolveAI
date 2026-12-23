from datetime import datetime

import pytest
from sqlalchemy import delete, func, select

from app.models import BankEntry, Payment, Settlement, SettlementItem
from app.settlement_generator import fee_for, generate_clean_settlements, gst_for


@pytest.fixture
def db(session):
    for model in (SettlementItem, Settlement, BankEntry, Payment):
        session.execute(delete(model))
    session.commit()
    return session


def _pay(ext, amount, status, captured_at):
    return Payment(external_id=ext, amount_paise=amount, status=status,
                   method="card", captured_at=captured_at, raw={})


def _count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


def test_fee_and_gst_rounding():
    assert fee_for(9933) == 199   # 198.66 rounds up
    assert gst_for(199) == 36     # 35.82 rounds up
    assert fee_for(24) == 0       # 0.48 rounds down
    assert fee_for(50) == 1       # 1.00 exact


def test_generates_consistent_settlements(db):
    db.add_all([
        _pay("p1", 10000, "captured", datetime(2018, 1, 1, 10)),
        _pay("p2", 5000, "captured", datetime(2018, 1, 1, 15)),
        _pay("p3", 7000, "captured", datetime(2018, 1, 2, 9)),
        _pay("p4", 9000, "failed", None),
    ])
    db.commit()

    stats = generate_clean_settlements(db)
    assert stats["settlements"] == 2
    assert stats["items"] == 3  # the failed payment never settles

    s1 = db.scalar(select(Settlement).where(Settlement.external_id == "setl_20180103"))
    assert s1.gross_paise == 15000
    assert s1.fee_paise == 200 + 100       # 2% of 10000 and 2% of 5000
    assert s1.gst_paise == 36 + 18         # 18% of 300 and 18% of 100
    assert s1.net_paise == s1.gross_paise - s1.fee_paise - s1.gst_paise

    bank = db.scalar(select(BankEntry).where(BankEntry.reference == "UTR-setl_20180103"))
    assert bank.amount_paise == s1.net_paise


def test_regenerating_creates_no_duplicates(db):
    db.add(_pay("p1", 10000, "captured", datetime(2018, 1, 1, 10)))
    db.commit()
    generate_clean_settlements(db)
    generate_clean_settlements(db)
    assert _count(db, Settlement) == 1
    assert _count(db, SettlementItem) == 1
    assert _count(db, BankEntry) == 1