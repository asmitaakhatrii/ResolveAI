import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.main import app
from app.models import WebhookEvent
from app.webhooks import sign

SECRET = "test_secret"
PAYLOAD = {"event": "payment.captured",
           "payload": {"payment": {"entity": {"id": "pay_1", "amount": 50000}}}}


@pytest.fixture
def client(monkeypatch, session, r):  # `session` wipes the tables before each test
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", SECRET)
    return TestClient(app)


def _count(session) -> int:
    return session.scalar(select(func.count()).select_from(WebhookEvent))


def _post(client, body: bytes, event_id="evt_1", signature="auto"):
    headers = {"content-type": "application/json"}
    if event_id is not None:
        headers["x-razorpay-event-id"] = event_id
    if signature == "auto":
        signature = sign(body, SECRET)
    if signature is not None:
        headers["x-razorpay-signature"] = signature
    return client.post("/webhooks/razorpay", content=body, headers=headers)


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_valid_event_is_accepted_and_stored(client, session):
    r = _post(client, json.dumps(PAYLOAD).encode())
    assert r.status_code == 200 and r.json() == {"status": "accepted"}
    assert _count(session) == 1


def test_duplicate_event_returns_200_and_stores_once(client, session):
    body = json.dumps(PAYLOAD).encode()
    assert _post(client, body).json() == {"status": "accepted"}
    second = _post(client, body)
    assert second.status_code == 200 and second.json() == {"status": "duplicate"}
    assert _count(session) == 1


def test_wrong_signature_is_rejected(client, session):
    r = _post(client, json.dumps(PAYLOAD).encode(), signature="0" * 64)
    assert r.status_code == 401
    assert _count(session) == 0


def test_missing_signature_is_rejected(client, session):
    assert _post(client, json.dumps(PAYLOAD).encode(), signature=None).status_code == 401
    assert _count(session) == 0


def test_tampered_body_is_rejected(client, session):
    original = json.dumps(PAYLOAD).encode()
    tampered = original.replace(b"50000", b"90000")
    assert _post(client, tampered, signature=sign(original, SECRET)).status_code == 401
    assert _count(session) == 0


def test_missing_event_id_is_rejected(client, session):
    assert _post(client, json.dumps(PAYLOAD).encode(), event_id=None).status_code == 400
    assert _count(session) == 0


def test_signed_but_invalid_json_is_rejected(client, session):
    assert _post(client, b"this is not json").status_code == 400
    assert _count(session) == 0


def test_unconfigured_secret_fails_closed(client, session, monkeypatch):
    monkeypatch.delenv("RAZORPAY_WEBHOOK_SECRET")
    assert _post(client, json.dumps(PAYLOAD).encode()).status_code == 500
    assert _count(session) == 0