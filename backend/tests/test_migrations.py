from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from app.config import DATABASE_URL

BACKEND = Path(__file__).resolve().parents[1]
EXPECTED = {"orders", "payments", "refunds", "settlements",
            "settlement_items", "bank_entries", "webhook_events"}


def _config() -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    return cfg


def _tables() -> set[str]:
    engine = create_engine(DATABASE_URL)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_upgrade_and_downgrade():
    cfg = _config()
    command.upgrade(cfg, "head")
    assert EXPECTED <= _tables()
    command.downgrade(cfg, "base")
    assert not (EXPECTED & _tables())
    command.upgrade(cfg, "head")
    assert EXPECTED <= _tables()