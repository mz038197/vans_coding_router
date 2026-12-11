"""Where the OAuth use case finds an OAuth Client: Configured or Registered (ADR 0094, ADR 0106).

A Configured Client is a `oauth.clients` entry of the router configuration. A Registered
Client registered itself at `POST /oauth/register` (RFC 7591). The router stores nothing
for it: its `client_id` is `rc_` followed by the signed registration, so the lookup only
checks the signature. A bad signature is the same as an unknown client.

A Registered Client is always a public client that may ask only for `classroom`. Each of
its redirect URIs is an `http` loopback URI (any port, RFC 8252) or an exact entry of
`oauth.registered_client_redirect_uris`.

The checks of a registration request are the `_check_*` functions below, in the order
that `OAuthClients.register` calls them. Each one reads the RFC 7591 metadata and raises
`ClientRegistrationError` with the RFC 7591 error code.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from src.infrastructure.config import REGISTERED_CLIENT_ID_PREFIX, OAuthClientSettings, OAuthSettings

REGISTERED_CLIENT_SCOPE = "classroom"
REGISTERED_CLIENT_GRANT_TYPES = ("authorization_code", "refresh_token")
REGISTERED_CLIENT_RESPONSE_TYPES = ("code",)
REGISTERED_CLIENT_AUTH_METHOD = "none"
MAX_CLIENT_NAME_LENGTH = 64
MAX_REDIRECT_URIS = 5

_LOOPBACK_HOSTS = ("127.0.0.1", "localhost")


class ClientRegistrationError(Exception):
    """A registration request the router refuses (RFC 7591 §3.2.2)."""

    def __init__(self, error: str, description: str):
        super().__init__(description)
        self.error = error
        self.description = description


@dataclass(frozen=True)
class _Registration:
    """What a registration request asks for, after its checks."""

    redirect_uris: tuple[str, ...]
    client_name: str | None


class OAuthClients:
    """The one place that turns a `client_id` into an OAuth Client, and that registers one."""

    def __init__(self, settings: OAuthSettings, session_secret: str, clock: Callable[[], datetime]):
        self.settings = settings
        self.clock = clock
        self._key = hmac.new(
            session_secret.encode("utf-8"), b"vcr-oauth-registered-client", hashlib.sha256
        ).digest()

    def find(self, client_id: str | None) -> OAuthClientSettings | None:
        if not client_id:
            return None
        if client_id.startswith(REGISTERED_CLIENT_ID_PREFIX):
            return self._open(client_id)
        return self.settings.clients.get(client_id)

    def register(self, metadata: Any) -> dict[str, Any]:
        """Register a client from RFC 7591 metadata and answer with the registration response body."""
        if not isinstance(metadata, dict):
            raise ClientRegistrationError("invalid_client_metadata", "the request body must be a JSON object")
        registration = _Registration(
            redirect_uris=_check_redirect_uris(metadata, self.settings.registered_client_redirect_uris),
            client_name=_check_client_name(metadata),
        )
        _check_scope(metadata)
        _check_auth_method(metadata)
        _check_inside(metadata, "grant_types", REGISTERED_CLIENT_GRANT_TYPES)
        _check_inside(metadata, "response_types", REGISTERED_CLIENT_RESPONSE_TYPES)
        issued_at = int(self.clock().timestamp())
        payload: dict[str, Any] = {
            "r": list(registration.redirect_uris),
            "s": REGISTERED_CLIENT_SCOPE,
            "i": issued_at,
        }
        if registration.client_name is not None:
            payload["n"] = registration.client_name
        body: dict[str, Any] = {
            "client_id": REGISTERED_CLIENT_ID_PREFIX + self._seal(payload),
            "client_id_issued_at": issued_at,
        }
        if registration.client_name is not None:
            body["client_name"] = registration.client_name
        body.update(
            {
                "redirect_uris": list(registration.redirect_uris),
                "scope": REGISTERED_CLIENT_SCOPE,
                "token_endpoint_auth_method": REGISTERED_CLIENT_AUTH_METHOD,
                "grant_types": list(REGISTERED_CLIENT_GRANT_TYPES),
                "response_types": list(REGISTERED_CLIENT_RESPONSE_TYPES),
            }
        )
        return body

    # The signed registration in the client_id. It has no expiry.

    def _seal(self, payload: dict[str, Any]) -> str:
        body = _b64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        return f"{body}.{_b64url(hmac.new(self._key, body.encode('ascii'), hashlib.sha256).digest())}"

    def _open(self, client_id: str) -> OAuthClientSettings | None:
        body, _, signature = client_id.removeprefix(REGISTERED_CLIENT_ID_PREFIX).partition(".")
        if not body or not signature:
            return None
        expected = _b64url(hmac.new(self._key, body.encode("ascii", "replace"), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, signature):
            return None
        try:
            payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        except (ValueError, binascii.Error):
            return None
        if not isinstance(payload, dict):
            return None
        redirect_uris = payload.get("r")
        name = payload.get("n", "")
        if not isinstance(redirect_uris, list) or not all(isinstance(uri, str) for uri in redirect_uris):
            return None
        if payload.get("s") != REGISTERED_CLIENT_SCOPE or not isinstance(name, str):
            return None
        return OAuthClientSettings(
            client_id=client_id,
            redirect_uris=tuple(redirect_uris),
            scopes=(REGISTERED_CLIENT_SCOPE,),
            name=name,
            registered=True,
        )


def _check_redirect_uris(metadata: dict[str, Any], allowed: tuple[str, ...]) -> tuple[str, ...]:
    uris = metadata.get("redirect_uris")
    if not isinstance(uris, list) or not 1 <= len(uris) <= MAX_REDIRECT_URIS:
        raise ClientRegistrationError(
            "invalid_redirect_uri", f"redirect_uris must list from 1 to {MAX_REDIRECT_URIS} URIs"
        )
    for uri in uris:
        if not isinstance(uri, str) or not (uri in allowed or _is_loopback(uri)):
            raise ClientRegistrationError(
                "invalid_redirect_uri",
                f"each redirect URI must be an http loopback URI or one of {list(allowed)}: {uri!r}",
            )
    return tuple(uris)


def _check_client_name(metadata: dict[str, Any]) -> str | None:
    name = metadata.get("client_name")
    if name is None:
        return None
    if not isinstance(name, str):
        raise ClientRegistrationError("invalid_client_metadata", "client_name must be a string")
    if len(name) > MAX_CLIENT_NAME_LENGTH:
        raise ClientRegistrationError(
            "invalid_client_metadata", f"client_name must be at most {MAX_CLIENT_NAME_LENGTH} characters"
        )
    return name


def _check_scope(metadata: dict[str, Any]) -> None:
    """No scope means `classroom`, the only scope a Registered Client may ask for."""
    if metadata.get("scope") not in (None, REGISTERED_CLIENT_SCOPE):
        raise ClientRegistrationError(
            "invalid_client_metadata", f"scope must be absent or {REGISTERED_CLIENT_SCOPE!r}"
        )


def _check_auth_method(metadata: dict[str, Any]) -> None:
    """A Registered Client is a public client: it has no secret to authenticate with."""
    if metadata.get("token_endpoint_auth_method") not in (None, REGISTERED_CLIENT_AUTH_METHOD):
        raise ClientRegistrationError(
            "invalid_client_metadata",
            f"token_endpoint_auth_method must be absent or {REGISTERED_CLIENT_AUTH_METHOD!r}",
        )


def _check_inside(metadata: dict[str, Any], field: str, values: tuple[str, ...]) -> None:
    """A list field, when given, may hold only the values that every Registered Client gets."""
    given = metadata.get(field)
    if given is None:
        return
    if not isinstance(given, list) or not all(isinstance(value, str) and value in values for value in given):
        raise ClientRegistrationError("invalid_client_metadata", f"{field} must be a list inside {list(values)}")


def _is_loopback(uri: str) -> bool:
    """An `http` URI on 127.0.0.1 or localhost, with no user info and no fragment (RFC 8252 §7.3)."""
    try:
        parts = urlsplit(uri)
        parts.port  # noqa: B018 - a malformed port raises here
    except ValueError:
        return False
    return (
        parts.scheme == "http"
        and parts.hostname in _LOOPBACK_HOSTS
        and parts.username is None
        and parts.password is None
        and not parts.fragment
        and "#" not in uri
    )


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")
