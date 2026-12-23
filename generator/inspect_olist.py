from pathlib import Path

import pandas as pd

RAW = Path(__file__).resolve().parents[1] / "data" / "raw" / "olist"


def show(name: str) -> pd.DataFrame:
    df = pd.read_csv(RAW / name)
    print(f"\n=== {name}  shape={df.shape} ===")
    print(df.dtypes)
    print(df.head(3).to_string())
    nulls = df.isna().sum()
    print("columns with nulls:\n", nulls[nulls > 0])
    return df


orders = show("olist_orders_dataset.csv")
payments = show("olist_order_payments_dataset.csv")

print("\norder_status counts:\n", orders["order_status"].value_counts())
print("\npayment_type counts:\n", payments["payment_type"].value_counts())
per_order = payments.groupby("order_id").size()
print("\norders with more than one payment row:", int((per_order > 1).sum()))
print("payment_value min/max:", payments["payment_value"].min(), payments["payment_value"].max())