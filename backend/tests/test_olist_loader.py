import pytest
from sqlalchemy import delete, func, select

from app.models import Order, Payment
from app.olist_loader import load_olist, to_paise

ORDERS = """order_id,customer_id,order_status,order_purchase_timestamp,order_approved_at,order_delivered_carrier_date,order_delivered_customer_date,order_estimated_delivery_date
o1,c1,delivered,2018-01-01 10:00:00,2018-01-01 10:10:00,,,
o2,c2,canceled,2018-01-02 10:00:00,,,,
o3,c3,delivered,2018-01-03 10:00:00,2018-01-03 10:05:00,,,
"""

PAYMENTS = """order_id,payment_sequential,payment_type,payment_installments,payment_value
o1,1,credit_card,1,99.33
o1,2,voucher,1,0.10
o2,1,credit_card,1,50.00
o3,1,not_defined,1,10.00
o3,2,voucher,1,0.00
"""


@pytest.fixture
def raw_dir(tmp_path):
    (tmp_path / "olist_orders_dataset.csv").write_text(ORDERS)
    (tmp_path / "olist_order_payments_dataset.csv").write_text(PAYMENTS)
    return tmp_path


@pytest.fixture
def db(session):
    session.execute(delete(Payment))
    session.execute(delete(Order))
    session.commit()
    return session


def _count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


def test_to_paise_is_exact():
    assert to_paise("99.33") == 9933
    assert to_paise("0.10") == 10
    assert to_paise("13664.08") == 1366408


def test_rules_and_amounts(db, raw_dir):
    stats = load_olist(db, raw_dir)
    assert stats["dropped_unknown_method"] == 1
    assert stats["dropped_zero_value"] == 1
    assert _count(db, Order) == 3
    assert _count(db, Payment) == 3

    o1 = db.scalar(select(Order).where(Order.external_id == "o1"))
    assert o1.amount_paise == 9943  # 9933 + 10
    o3 = db.scalar(select(Order).where(Order.external_id == "o3"))
    assert o3.amount_paise == 0

    p1 = db.scalar(select(Payment).where(Payment.external_id == "o1-1"))
    assert (p1.status, p1.method, p1.amount_paise) == ("captured", "card", 9933)
    assert p1.captured_at is not None
    p2 = db.scalar(select(Payment).where(Payment.external_id == "o2-1"))
    assert p2.status == "failed" and p2.captured_at is None


def test_loading_twice_creates_no_duplicates(db, raw_dir):
    load_olist(db, raw_dir)
    load_olist(db, raw_dir)
    assert _count(db, Order) == 3
    assert _count(db, Payment) == 3