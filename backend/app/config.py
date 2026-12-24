import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

DATABASE_URL = os.getenv("DATABASE_URL") or (
    "mysql+pymysql://"
    f"{os.getenv('MYSQL_USER')}:{os.getenv('MYSQL_PASSWORD')}"
    f"@127.0.0.1:3307/{os.getenv('MYSQL_DATABASE')}"
)

REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")