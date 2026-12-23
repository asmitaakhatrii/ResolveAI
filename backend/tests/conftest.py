import os

# Tests must never touch the dev database. CI sets DATABASE_URL itself.
if not os.getenv("DATABASE_URL"):
    os.environ["MYSQL_DATABASE"] = "resolveai_test"

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, delete  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import DATABASE_URL  # noqa: E402
from app.models import WebhookEvent  # noqa: E402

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