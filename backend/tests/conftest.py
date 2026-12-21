from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

from app.config import DATABASE_URL
from app.models import WebhookEvent

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def _migrated():
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    command.upgrade(cfg, "head")


@pytest.fixture
def session():
    engine = create_engine(DATABASE_URL)
    with Session(engine) as s:
        s.execute(delete(WebhookEvent))
        s.commit()
        yield s
    engine.dispose()