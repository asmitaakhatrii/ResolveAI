"""Send one signed test webhook to the local server.

Usage: python -m app.send_test_webhook [event_id]
Run it twice with the same event id to see the duplicate response.
"""
import json
import os
import sys

import httpx

import app.config  # noqa: F401  (loads .env)
from app.webhooks import sign

URL = "http://127.0.0.1:8000/webhooks/razorpay"

event_id = sys.argv[1] if len(sys.argv) > 1 else "evt_demo_1"
payload = {"event": "payment.captured",
           "payload": {"payment": {"entity": {"id": "pay_demo", "amount": 50000,
                                              "currency": "INR"}}}}
body = json.dumps(payload).encode()
secret = os.environ["RAZORPAY_WEBHOOK_SECRET"]

response = httpx.post(URL, content=body, headers={
    "content-type": "application/json",
    "x-razorpay-event-id": event_id,
    "x-razorpay-signature": sign(body, secret),
})
print(response.status_code, response.json())