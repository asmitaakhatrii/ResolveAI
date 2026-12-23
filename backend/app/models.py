from datetime import date, datetime

from sqlalchemy import (JSON, BigInteger, CheckConstraint, Date, DateTime,
                        ForeignKey, Index, String, UniqueConstraint, text)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# All money is integer paise. All timestamps are UTC, stored with microseconds.
Paise = BigInteger
TS = DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")
NOW6 = text("CURRENT_TIMESTAMP(6)")


class Base(DeclarativeBase):
    pass


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(64), unique=True)
    amount_paise: Mapped[int] = mapped_column(Paise)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    status: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(TS)
    raw: Mapped[dict] = mapped_column(JSON)
    ingested_at: Mapped[datetime] = mapped_column(TS, server_default=NOW6)
    __table_args__ = (CheckConstraint("amount_paise >= 0", name="ck_orders_amount"),)


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(64), unique=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), index=True)
    amount_paise: Mapped[int] = mapped_column(Paise)
    fee_paise: Mapped[int] = mapped_column(Paise, default=0)
    gst_paise: Mapped[int] = mapped_column(Paise, default=0)
    status: Mapped[str] = mapped_column(String(32))
    method: Mapped[str | None] = mapped_column(String(32))
    captured_at: Mapped[datetime | None] = mapped_column(TS)
    raw: Mapped[dict] = mapped_column(JSON)
    ingested_at: Mapped[datetime] = mapped_column(TS, server_default=NOW6)
    __table_args__ = (CheckConstraint("amount_paise >= 0", name="ck_payments_amount"),)


class Refund(Base):
    __tablename__ = "refunds"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(64), unique=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id"), index=True)
    amount_paise: Mapped[int] = mapped_column(Paise)
    status: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(TS)
    raw: Mapped[dict] = mapped_column(JSON)
    ingested_at: Mapped[datetime] = mapped_column(TS, server_default=NOW6)
    __table_args__ = (CheckConstraint("amount_paise >= 0", name="ck_refunds_amount"),)


class Settlement(Base):
    __tablename__ = "settlements"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(64), unique=True)
    batch_date: Mapped[date] = mapped_column(Date, index=True)
    gross_paise: Mapped[int] = mapped_column(Paise)
    fee_paise: Mapped[int] = mapped_column(Paise)
    gst_paise: Mapped[int] = mapped_column(Paise)
    refund_deduction_paise: Mapped[int] = mapped_column(Paise, default=0)
    net_paise: Mapped[int] = mapped_column(Paise)
    raw: Mapped[dict] = mapped_column(JSON)
    ingested_at: Mapped[datetime] = mapped_column(TS, server_default=NOW6)


class SettlementItem(Base):
    __tablename__ = "settlement_items"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    settlement_id: Mapped[int] = mapped_column(ForeignKey("settlements.id"), index=True)
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id"), index=True)
    refund_id: Mapped[int | None] = mapped_column(ForeignKey("refunds.id"), index=True)
    amount_paise: Mapped[int] = mapped_column(Paise)


class BankEntry(Base):
    __tablename__ = "bank_entries"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    reference: Mapped[str] = mapped_column(String(64), index=True)
    amount_paise: Mapped[int] = mapped_column(Paise)
    credited_at: Mapped[datetime] = mapped_column(TS)
    raw: Mapped[dict] = mapped_column(JSON)
    ingested_at: Mapped[datetime] = mapped_column(TS, server_default=NOW6)


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    received_at: Mapped[datetime] = mapped_column(TS, server_default=NOW6)
    processed_at: Mapped[datetime | None] = mapped_column(TS)
    # Idempotency: the same event can never be stored twice.
    __table_args__ = (
        UniqueConstraint("source", "external_id", "event_type", name="uq_webhook_event"),
    )
   

class FaultLabel(Base):
    """Answer key written by fault injection. Only evaluation may read this."""
    __tablename__ = "fault_labels"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(32))
    fault_type: Mapped[str] = mapped_column(String(48))
    entity_type: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[int] = mapped_column(BigInteger)
    amount_at_risk_paise: Mapped[int] = mapped_column(Paise)
    details: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (Index("ix_fault_labels_run_type", "run_id", "fault_type"),)
