"""Redis Streams plumbing for webhook processing.

Delivery is at-least-once: a message is acknowledged only after its work is
committed, so handlers must be idempotent.
"""
from functools import lru_cache

import redis

from app.config import REDIS_URL

STREAM = "webhooks"
GROUP = "workers"
RETRY_ZSET = "webhooks:retry"
DEAD_STREAM = "webhooks:dead"


def get_redis() -> redis.Redis:
    return redis.Redis.from_url(REDIS_URL, decode_responses=True)


@lru_cache
def redis_client() -> redis.Redis:
    """FastAPI dependency: one shared client (it pools connections)."""
    return get_redis()


def ensure_group(r) -> None:
    try:
        r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except redis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def enqueue(r, event_id: int, attempt: int = 0) -> None:
    r.xadd(STREAM, {"event_id": event_id, "attempt": attempt})