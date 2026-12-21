from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import WebhookEvent


def store_event(session: Session, source: str, external_id: str,
                event_type: str, payload: dict) -> bool:
    """Save a webhook event. Return True if new, False if a duplicate."""
    try:
        with session.begin_nested():  # savepoint: only this insert can roll back
            session.add(WebhookEvent(
                source=source,
                external_id=external_id,
                event_type=event_type,
                payload=payload,
            ))
            session.flush()  # sends the INSERT now, so a duplicate fails here
    except IntegrityError:
        return False  # the unique constraint rejected it
    return True