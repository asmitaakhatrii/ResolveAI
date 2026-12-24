import hashlib
import hmac


def sign(body: bytes, secret: str) -> str:
    """HMAC-SHA256 of the raw request body, hex-encoded (Razorpay's scheme)."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def signature_is_valid(body: bytes, signature: str | None, secret: str) -> bool:
    if not signature:
        return False
    # constant-time comparison, so response time leaks nothing about the signature
    return hmac.compare_digest(sign(body, secret), signature)