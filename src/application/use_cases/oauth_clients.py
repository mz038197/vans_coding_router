"""Where the OAuth use case finds an OAuth Client: Configured or Registered (ADR 0094, ADR 0106).

A Configured Client is a `oauth.clients` entry of the router configuration. A Registered
Client registered itself at `POST /oauth/register` (RFC 7591). The router stores nothing
for it: its `client_id` is `rc_` followed by the signed registration, so the lookup only
checks the signature. A bad signature is the same as an unknown client.

A Registered Client is always a public client that may ask only for `student key` (ADR 0109).
A client_id signed before ADR 0109 holds `classroom`; it counts as `student key` for good,
because it is a signed value, not a scope name that a client sends. Each of
its redirect URIs is an `http` loopback URI (any port, RFC 8252) or an exact entry of
`oauth.registered_client_redirect_uris`.

The checks of a registration request are the `_check_*` functions below, in the order
that `OAuthClients.register` calls them. Each one reads the RFC 7591 metadata and raises
`ClientRegistrationError` with the RFC 7591 error code.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from src.application.use_cases.oauth_seals import derive_key, open_seal, seal
from src.infrastructure.config import REGISTERED_CLIENT_ID_PREFIX, OAuthClientSettings, OAuthSettings


REGISTERED_CLIENT_SCOPE = "student key"
_REGISTERED_CLIENT_SCOPE_TOKENS = tuple(REGISTERED_CLIENT_SCOPE.split())
# The old name of REGISTERED_CLIENT_SCOPE (ADR 0109). A client_id signed before ADR 0109
# holds it, and the router accepts that client_id for good. The router refuses a
# registration request that sends it (ADR 0109, Rollout step 4).
_OLD_REGISTERED_CLIENT_SCOPE = "classroom"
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


# The keys of the signed registration in a Registered Client's client_id. Short, to keep
# the client_id short. Changing one makes every issued client_id unknown.
_PAYLOAD_REDIRECT_URIS = "r"
_PAYLOAD_SCOPE = "s"
_PAYLOAD_ISSUED_AT = "i"
_PAYLOAD_NAME = "n"


@dataclass(frozen=True)
class _Registration:
    """What a registration request asks for, after its checks; the client_id carries it signed."""

    redirect_uris: tuple[str, ...]
    client_name: str | None

    def to_payload(self, issued_at: int) -> dict[str, Any]:
        payload: dict[str, Any] = {
            _PAYLOAD_REDIRECT_URIS: list(self.redirect_uris),
            _PAYLOAD_SCOPE: REGISTERED_CLIENT_SCOPE,
            _PAYLOAD_ISSUED_AT: issued_at,
        }
        if self.client_name is not None:
            payload[_PAYLOAD_NAME] = self.client_name
        return payload

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> _Registration | None:
        redirect_uris = payload.get(_PAYLOAD_REDIRECT_URIS)
        name = payload.get(_PAYLOAD_NAME)
        if not isinstance(redirect_uris, list) or not all(isinstance(uri, str) for uri in redirect_uris):
            return None
        if payload.get(_PAYLOAD_SCOPE) not in (REGISTERED_CLIENT_SCOPE, _OLD_REGISTERED_CLIENT_SCOPE):
            return None
        if not isinstance(name, str | None):
            return None
        return cls(redirect_uris=tuple(redirect_uris), client_name=name)


class OAuthClients:
    """The one place that turns a `client_id` into an OAuth Client, and that registers one."""

    def __init__(self, settings: OAuthSettings, session_secret: str, clock: Callable[[], datetime]):
        self.settings = settings
        self.clock = clock
        self._key = derive_key(session_secret, b"vcr-oauth-registered-client")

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
        _check_includes(metadata, "grant_types", "authorization_code")
        _check_includes(metadata, "response_types", "code")
        issued_at = int(self.clock().timestamp())
        # The signed registration in the client_id has no expiry.
        body: dict[str, Any] = {
            "client_id": REGISTERED_CLIENT_ID_PREFIX + seal(self._key, registration.to_payload(issued_at)),
            "client_id_issued_at": issued_at,
        }
        if registration.client_name is not None:
            body["client_name"] = registration.client_name
        return body | {
            "redirect_uris": list(registration.redirect_uris),
            "scope": REGISTERED_CLIENT_SCOPE,
            "token_endpoint_auth_method": REGISTERED_CLIENT_AUTH_METHOD,
            "grant_types": list(REGISTERED_CLIENT_GRANT_TYPES),
            "response_types": list(REGISTERED_CLIENT_RESPONSE_TYPES),
        }

    def _open(self, client_id: str) -> OAuthClientSettings | None:
        payload = open_seal(self._key, client_id.removeprefix(REGISTERED_CLIENT_ID_PREFIX))
        registration = _Registration.from_payload(payload) if payload is not None else None
        if registration is None:
            return None
        return OAuthClientSettings(
            client_id=client_id,
            redirect_uris=registration.redirect_uris,
            scopes=_REGISTERED_CLIENT_SCOPE_TOKENS,
            name=registration.client_name or "",
            registered=True,
        )


def _check_redirect_uris(metadata: dict[str, Any], allowed: tuple[str, ...]) -> tuple[str, ...]:
    uris = metadata.get("redirect_uris")
    if not isinstance(uris, list) or not 1 <= len(uris) <= MAX_REDIRECT_URIS:
        raise ClientRegistrationError(
            "invalid_redirect_uri", f"redirect_uris must list from 1 to {MAX_REDIRECT_URIS} URIs"
        )
    for uri in uris:
        if not isinstance(uri, str) or not (uri in allowed or is_loopback_redirect_uri(uri)):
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
    """No scope means `student key`, the only scope a Registered Client may ask for.

    The router refuses every other scope, the old name `classroom` too (ADR 0109, Rollout step 4).
    """
    scope = metadata.get("scope")
    if scope is None:
        return
    tokens = frozenset(scope.split()) if isinstance(scope, str) else None
    if tokens != frozenset(_REGISTERED_CLIENT_SCOPE_TOKENS):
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


def _check_includes(metadata: dict[str, Any], field: str, required: str) -> None:
    """A list field, when given, must be a list of strings that holds `required`.

    The router ignores every other value, such as the device_code grant that VS Code asks
    for (VC-135). RFC 7591 §3.2.1 lets the server replace the metadata that a client asks
    for. The response always gives the values that every Registered Client gets.
    """
    given = metadata.get(field)
    if given is None:
        return
    if not isinstance(given, list) or not all(isinstance(value, str) for value in given) or required not in given:
        raise ClientRegistrationError(
            "invalid_client_metadata", f"{field} must be a list of strings that includes {required!r}"
        )


def website_home_page(settings: OAuthSettings, client_id: str, address: str) -> str | None:
    """The address when it is the home page of the website that the client names, or None (ADR 0114).

    A home page is the origin of one of the client's `http` or `https` redirect URIs, plus
    `/`. Only a Configured Client has one: a Registered Client registers itself, so it must
    not choose where the router sends a browser.
    """
    client = settings.clients.get(client_id)
    if client is None:
        return None
    for uri in client.redirect_uris:
        parts = urlsplit(uri)
        if parts.scheme in ("http", "https") and address == f"{parts.scheme}://{parts.netloc}/":
            return address
    return None


def is_loopback_redirect_uri(uri: str) -> bool:
    """An `http` URI on 127.0.0.1 or localhost, with no user info and no fragment (RFC 8252 §7.3).

    The one loopback test of the authorization server: such a redirect URI may use any port.
    """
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
