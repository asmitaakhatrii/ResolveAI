import json
import os

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.db import get_session
from app.ingestion import store_event
from app.webhooks import signature_is_valid

app = FastAPI(title="ResolveAI")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


def _store(session: Session, event_id: str, event_type: str, payload: dict) -> bool:
    is_new = store_event(session, "razorpay", event_id, event_type, payload)
    session.commit()
    return is_new


@app.post("/webhooks/razorpay")
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str | None = Header(default=None),
    x_razorpay_event_id: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> dict:
    secret = os.getenv("RAZORPAY_WEBHOOK_SECRET")
    if not secret:  # fail closed: never skip verification
        raise HTTPException(status_code=500, detail="webhook secret not configured")

    body = await request.body()  # raw bytes: the signature covers exactly these
    if not signature_is_valid(body, x_razorpay_signature, secret):
        raise HTTPException(status_code=401, detail="invalid signature")

    # Validation happens only after authentication, so strangers learn nothing.
    if not x_razorpay_event_id:
        raise HTTPException(status_code=400, detail="missing event id")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid json")
    if not isinstance(payload, dict) or not isinstance(payload.get("event"), str):
        raise HTTPException(status_code=400, detail="missing event type")

    is_new = await run_in_threadpool(
        _store, session, x_razorpay_event_id, payload["event"], payload)
    # 200 for duplicates too: Razorpay retries anything that is not a 2xx.
    return {"status": "accepted" if is_new else "duplicate"}