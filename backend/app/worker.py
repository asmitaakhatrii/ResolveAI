"""Background worker: consumes webhook events from the Redis stream."""
import logging
import time
from datetime import datetime, timezone

import redis
from sqlalchemy.orm import Session

from app.db import engine
from app.models import WebhookEvent
from app.stream import (DEAD_STREAM, GROUP, RETRY_ZSET, STREAM, enqueue,
                        ensure_group, get_redis)

log = logging.getLogger("worker")

BACKOFF_SECONDS = (1, 5, 30, 120)
MAX_ATTEMPTS = 5
CLAIM_IDLE_MS = 60_000


def default_handler(session: Session, event: WebhookEvent) -> None:
    """Business handlers arrive in the next PR."""


class Worker:
    def __init__(self, r, handler=default_handler, session_factory=None,
                 consumer: str = "worker-1", backoff=BACKOFF_SECONDS,
                 max_attempts: int = MAX_ATTEMPTS, claim_idle_ms: int = CLAIM_IDLE_MS):
        self.r = r
        self.handler = handler
        self.session_factory = session_factory or (lambda: Session(engine))
        self.consumer = consumer
        self.backoff = backoff
        self.max_attempts = max_attempts
        self.claim_idle_ms = claim_idle_ms
        ensure_group(r)

    def _handle(self, msg_id: str, fields: dict) -> None:
        event_id = int(fields["event_id"])
        attempt = int(fields["attempt"])
        try:
            with self.session_factory() as session:
                event = session.get(WebhookEvent, event_id)
                # Already processed (a duplicate delivery): acknowledge and move on.
                if event is not None and event.processed_at is None:
                    self.handler(session, event)
                    event.processed_at = datetime.now(timezone.utc).replace(tzinfo=None)
                    session.commit()  # handler effects and processed_at commit together
                    log.info("processed event %s (%s)", event_id, event.event_type)
        except Exception as exc:  # noqa: BLE001 - any failure goes through retry
            self._fail(msg_id, event_id, attempt, exc)
        else:
            self.r.xack(STREAM, GROUP, msg_id)

    def _fail(self, msg_id: str, event_id: int, attempt: int, exc: Exception) -> None:
        next_attempt = attempt + 1
        if next_attempt >= self.max_attempts:
            log.error("event %s dead-lettered: %s", event_id, exc)
            self.r.xadd(DEAD_STREAM, {"event_id": event_id, "attempts": next_attempt,
                                      "error": str(exc)[:500]})
        else:
            delay = self.backoff[min(attempt, len(self.backoff) - 1)]
            log.warning("event %s failed (attempt %s), retry in %ss: %s",
                        event_id, next_attempt, delay, exc)
            self.r.zadd(RETRY_ZSET, {f"{event_id}:{next_attempt}": time.time() + delay})
        # Record the retry or dead letter first, then ack: a crash in between
        # causes a redelivery, never a lost event.
        self.r.xack(STREAM, GROUP, msg_id)

    def promote_due_retries(self) -> None:
        for member in self.r.zrangebyscore(RETRY_ZSET, "-inf", time.time()):
            if self.r.zrem(RETRY_ZSET, member):  # only one worker wins the removal
                event_id, attempt = member.split(":")
                enqueue(self.r, int(event_id), int(attempt))

    def _reclaim(self) -> int:
        """Take over messages a crashed worker never acknowledged."""
        result = self.r.xautoclaim(STREAM, GROUP, self.consumer,
                                   min_idle_time=self.claim_idle_ms,
                                   start_id="0-0", count=10)
        claimed = [(mid, f) for mid, f in result[1] if f]
        for msg_id, fields in claimed:
            self._handle(msg_id, fields)
        return len(claimed)

    def process_once(self, block_ms: int = 1000) -> int:
        self.promote_due_retries()
        handled = self._reclaim()
        response = self.r.xreadgroup(GROUP, self.consumer, {STREAM: ">"},
                                     count=10, block=block_ms)
        for _stream, messages in response or []:
            for msg_id, fields in messages:
                self._handle(msg_id, fields)
                handled += 1
        return handled

    def run_forever(self) -> None:
        log.info("worker %s started", self.consumer)
        while True:
            try:
                self.process_once()
            except redis.ConnectionError:
                log.exception("redis unavailable, retrying in 2s")
                time.sleep(2)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    Worker(get_redis()).run_forever()