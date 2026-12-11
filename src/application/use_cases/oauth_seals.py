"""The signed payloads of the authorization server (ADR 0094, ADR 0106).

A sealed payload is `<base64url JSON>.<base64url HMAC-SHA256 of that text>`. Each kind
of sealed payload (authorization code, pending authorization, refresh token, Registered
Client) has its own key, derived from the session secret and a purpose label, so one
kind can never pass as another.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from typing import Any


def derive_key(session_secret: str, purpose: bytes) -> bytes:
    """The HMAC key for one kind of sealed payload."""
    return hmac.new(session_secret.encode("utf-8"), purpose, hashlib.sha256).digest()


def seal(key: bytes, payload: dict[str, Any]) -> str:
    body = b64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    return f"{body}.{_signature(key, body)}"


def open_seal(key: bytes, sealed: str) -> dict[str, Any] | None:
    """The payload of a sealed text, or None when the signature or the JSON object is bad."""
    body, _, signature = sealed.partition(".")
    if not body or not signature:
        return None
    # Compare bytes: compare_digest refuses a str with non-ASCII characters.
    if not hmac.compare_digest(_signature(key, body).encode("ascii"), signature.encode("utf-8")):
        return None
    try:
        payload = json.loads(b64url_decode(body))
    except (ValueError, binascii.Error):
        return None
    return payload if isinstance(payload, dict) else None


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _signature(key: bytes, body: str) -> str:
    return b64url(hmac.new(key, body.encode("utf-8"), hashlib.sha256).digest())
