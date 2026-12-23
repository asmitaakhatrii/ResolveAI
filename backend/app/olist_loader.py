"""Load the Olist dataset into orders and payments. Safe to run repeatedly.

Olist is Brazilian data. Amounts are relabelled as INR paise for this simulation.
"""
import json
from decimal import Decimal
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.orm import Session

from app.config import DATABASE_URL
from app.models import Order, Payment

DEFAULT_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "olist"
BATCH = 1000

METHOD = {"credit_card": "card", "debit_card": "card",
          "boleto": "netbanking", "voucher": "wallet"}
CAPTURED = {"delivered", "shipped", "invoiced", "processing", "approved"}
FAILED = {"canceled", "unavailable"}


def to_paise(value: str) -> int:
    return int((Decimal(value) * 100).to_integral_value())


def _dt(value):
    if value is None or pd.isna(value):
        return None
    return pd.Timestamp(value).to_pydatetime()


def _records(df: pd.DataFrame) -> list[dict]:
    # every column is a string or None, so JSON-safe
    return json.loads(df.to_json(orient="records"))


def _payment_status(order_status: str) -> str:
    if order_status in CAPTURED:
        return "captured"
    if order_status in FAILED:
        return "failed"
    return "created"


def _upsert(session: Session, model, rows: list[dict]) -> None:
    stmt = insert(model)
    # no-op update: re-inserting an existing external_id changes nothing
    stmt = stmt.on_duplicate_key_update(external_id=stmt.inserted.external_id)
    conn = session.connection()
    for i in range(0, len(rows), BATCH):
        conn.execute(stmt, rows[i:i + BATCH])


def load_olist(session: Session, raw_dir: Path = DEFAULT_DIR) -> dict:
    orders = _records(pd.read_csv(raw_dir / "olist_orders_dataset.csv", dtype=str))
    pays = _records(pd.read_csv(raw_dir / "olist_order_payments_dataset.csv", dtype=str))
    by_order = {o["order_id"]: o for o in orders}

    stats = {"payments_read": len(pays), "dropped_unknown_method": 0,
             "dropped_zero_value": 0, "dropped_unknown_order": 0}
    kept = []
    totals: dict[str, int] = {}
    for p in pays:
        method = METHOD.get(p["payment_type"])
        if method is None:
            stats["dropped_unknown_method"] += 1
            continue
        paise = to_paise(p["payment_value"])
        if paise == 0:
            stats["dropped_zero_value"] += 1
            continue
        if p["order_id"] not in by_order:
            stats["dropped_unknown_order"] += 1
            continue
        kept.append((p, method, paise))
        totals[p["order_id"]] = totals.get(p["order_id"], 0) + paise

    order_rows = [{
        "external_id": o["order_id"],
        "amount_paise": totals.get(o["order_id"], 0),
        "currency": "INR",
        "status": o["order_status"],
        "created_at": _dt(o["order_purchase_timestamp"]),
        "raw": o,
    } for o in orders]
    _upsert(session, Order, order_rows)

    ids = dict(session.execute(select(Order.external_id, Order.id)).all())
    payment_rows = []
    for p, method, paise in kept:
        o = by_order[p["order_id"]]
        status = _payment_status(o["order_status"])
        captured_at = None
        if status == "captured":
            captured_at = _dt(o["order_approved_at"]) or _dt(o["order_purchase_timestamp"])
        payment_rows.append({
            "external_id": f"{p['order_id']}-{p['payment_sequential']}",
            "order_id": ids[p["order_id"]],
            "amount_paise": paise,
            "fee_paise": 0,
            "gst_paise": 0,
            "status": status,
            "method": method,
            "captured_at": captured_at,
            "raw": p,
        })
    _upsert(session, Payment, payment_rows)
    session.commit()

    stats["orders_loaded"] = len(order_rows)
    stats["payments_loaded"] = len(payment_rows)
    return stats


if __name__ == "__main__":
    engine = create_engine(DATABASE_URL)
    with Session(engine) as s:
        print(load_olist(s))
    engine.dispose()