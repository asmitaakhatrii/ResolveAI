"""Send one signed test webhook to the local server.

Usage: python -m app.send_test_webhook <order|payment|failed|refund> [suffix]
Sending the same kind and suffix twice shows the duplicate handling.
"""
import json
import os
import sys
import time

import httpx

import app.config  # noqa: F401  (loads .env)
from app.webhooks import sign

URL = "http://127.0.0.1:8000/webhooks/razorpay"

kind = sys.argv[1] if len(sys.argv) > 1 else "payment"
suffix = sys.argv[2] if len(sys.argv) > 2 else "1"
now = int(time.time())
oid, pid = f"order_demo_{suffix}", f"pay_demo_{suffix}"
payment = {"id": pid, "order_id": oid, "amount": 50000, "currency": "INR",
           "method": "card", "fee": 1000, "tax": 180, "created_at": now}

EVENTS = {
    "order": ("order.paid", "order",
              {"id": oid, "amount": 50000, "currency": "INR", "status": "paid",
               "created_at": now}),
    "payment": ("payment.captured", "payment", payment),
    "failed": ("payment.failed", "payment", payment),
    "refund": ("refund.processed", "refund",
               {"id": f"rfnd_demo_{suffix}", "payment_id": pid, "amount": 20000,
                "created_at": now}),
}
event_type, key, entity = EVENTS[kind]
body = json.dumps({"event": event_type,
                   "payload": {key: {"entity": entity}}}).encode()
secret = os.environ["RAZORPAY_WEBHOOK_SECRET"]

response = httpx.post(URL, content=body, headers={
    "content-type": "application/json",
    "x-razorpay-event-id": f"evt_{kind}_{suffix}",
    "x-razorpay-signature": sign(body, secret),
})
print(kind, response.status_code, response.json())