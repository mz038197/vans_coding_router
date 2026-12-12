"""The one rule for cookie security: on HTTPS a cookie is `Secure` and its name has `__Host-`."""

from __future__ import annotations


def serves_https(public_url: str) -> bool:
    """True when the router's PUBLIC_URL is HTTPS."""
    return public_url.lower().startswith("https://")
