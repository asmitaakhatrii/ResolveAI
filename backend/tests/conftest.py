import os

# Tests must never touch the dev database or dev Redis. CI sets these itself.
if not os.getenv("DATABASE_URL"):
    os.environ["MYSQL_DATABASE"] = "resolveai_test"
if not os.getenv("REDIS_URL"):
    os.environ["REDIS_URL"] = "redis://127.0.0.1:6379/15"

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, delete  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import DATABASE_URL, REDIS_URL  # noqa: E402
from app.models import (BankEntry, FaultLabel, Order, Payment, Refund,  # noqa: E402
                        Settlement, SettlementItem, WebhookEvent)
from app.stream import get_redis  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]
# Children before parents, because of foreign keys.
WIPE_ORDER = [FaultLabel, SettlementItem, Settlement, BankEntry,
              Refund, Payment, Order, WebhookEvent]


@pytest.fixture(scope="session", autouse=True)
def _migrated():
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    command.upgrade(cfg, "head")


@pytest.fixture
def session():
    engine = create_engine(DATABASE_URL)
    with Session(engine) as s:
        for model in WIPE_ORDER:
            s.execute(delete(model))
        s.commit()
        yield s
    engine.dispose()


@pytest.fixture
def r():
    """Redis client on the test database (15), emptied before each test."""
    assert REDIS_URL.rstrip("/").endswith("/15"), "refusing to flush a non-test Redis db"
    client = get_redis()
    client.flushdb()
    yield client
    client.close()