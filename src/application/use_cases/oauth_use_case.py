"""The router as the OAuth authorization server (ADR 0094).

The scope of a request decides what the Authorization Page asks and what the token
endpoint returns. Only four scopes are allowed (ADR 0109); `SCOPE_SHAPES` is the table:

- `student key`: an Invite Code, then Nickname Redeem or a Google redeem. The access token
  is that student's Classroom API Key for the sitting, the same key a second redeem
  returns, with `expires_in` up to the sitting's expiry. A refresh token (ADR 0096)
  lasts the sitting too and renews that same key; it is signed, names the client, the
  student and the sitting by id, and never carries a key.
- `openid student key` (ADR 0100): the same page and the same answer as `student key`,
  plus a Student ID Token: a signed JWT naming the student's Display Name, the Class, the
  Class Session and the login method, valid until the sitting's expiry. It never carries
  an email, a Google subject, an Invite Code or a key. Like the teacher's ID token it
  echoes the request's OIDC `nonce`; a refresh returns a new one without the nonce.
- `openid student`: the same page, and only the Student ID Token: no key, no refresh
  token. The student still takes a seat and the key stays in the router.
- `openid teacher`: Google only, a teacher or an admin only. The answer is an ID token
  naming the user id and Display Name, and no key.

A Configured Client must name its scope: a request with no scope gets `invalid_scope`. Only
a Registered Client gets `student key` when its request names no scope (ADR 0109).

Every token exchange for a student checks the student's key by the Key Check rule.
The old names `classroom` and `openid classroom` are gone (ADR 0109, Rollout step 4): a
request with one gets `invalid_scope`, and a refresh token that names no scope or an old
name gets `invalid_grant`.

The authorization code is a signed, 60-second, single-use grant bound to the client,
the redirect URI, the PKCE challenge and the scope. It names the student and the
sitting by integer id; it never carries a key. It also names the Router Sign-in that
was current when the code was issued; every ID token carries that id as `sid`, and a
refresh token keeps it (ADR 0114). Single use is recorded in the
`extension_handoff_nonces` table (named for the removed Sign-in Handoff), so it holds
across machines.

A registered `http` loopback redirect URI (`127.0.0.1` or `localhost`) matches a request
on any port (RFC 8252 §7.3); every other part must match. Other redirect URIs match
exactly. The code keeps the requested URI, port included, and the token endpoint
requires that same URI.

`OAuthClients.find` (oauth_clients.py) is the one lookup of a `client_id`: a Configured
Client from the configuration, or a Registered Client (ADR 0106) from its signed
`rc_` client_id. After the lookup, authorize, token and refresh treat both kinds alike.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit, urlunsplit

from src.application.use_cases.key_check_use_case import LAST_USED_WRITE_INTERVAL, check_students_classroom_key
from src.application.use_cases.oauth_clients import OAuthClients, is_loopback_redirect_uri
from src.application.use_cases.oauth_seals import b64url, derive_key, open_seal, seal
from src.application.use_cases.portal_use_case import PortalUseCase
from src.application.use_cases.standing import Standings, StudentStanding
from src.domain.entities.auth import SIGN_IN_METHODS
from src.domain.ports.router_repository import RouterRepositoryPort
from src.infrastructure.auth.oauth_signing import OAuthSigningKey
from src.infrastructure.config import OAuthClientSettings, RouterSettings
from src.infrastructure.repositories.router_repository_helpers import parse_dt


# How the student signed in: the Router Sign-in's method (ADR 0113). The Student ID Token names it.
LoginMethod = Literal["nickname", "google"]
LOGIN_METHODS: frozenset[str] = SIGN_IN_METHODS

# The four scope tokens, one meaning each (ADR 0109).
SCOPE_OPENID = "openid"
SCOPE_STUDENT = "student"
SCOPE_TEACHER = "teacher"
SCOPE_KEY = "key"
SUPPORTED_SCOPES = (SCOPE_OPENID, SCOPE_STUDENT, SCOPE_TEACHER, SCOPE_KEY)

# The four allowed scopes.
SCOPE_STUDENT_IDENTITY = f"{SCOPE_OPENID} {SCOPE_STUDENT}"
SCOPE_TEACHER_IDENTITY = f"{SCOPE_OPENID} {SCOPE_TEACHER}"
SCOPE_STUDENT_KEY = f"{SCOPE_STUDENT} {SCOPE_KEY}"
SCOPE_STUDENT_KEY_IDENTITY = f"{SCOPE_OPENID} {SCOPE_STUDENT} {SCOPE_KEY}"


@dataclass(frozen=True)
class ScopeShape:
    """What one granted scope gives (ADR 0109).

    ``joins_as_student`` takes the person as a student; ``gives_key`` hands back the Classroom
    API Key and a refresh token; ``openid`` with ``student`` adds a Student ID Token. Without
    ``student`` the scope is the teacher's ``openid teacher``.
    """

    scope: str
    joins_as_student: bool
    gives_key: bool
    gives_student_id_token: bool

    @property
    def tokens(self) -> frozenset[str]:
        return frozenset(self.scope.split())


def _shape(scope: str) -> ScopeShape:
    """What a scope gives, read from its tokens."""
    tokens = frozenset(scope.split())
    return ScopeShape(
        scope=scope,
        joins_as_student=SCOPE_STUDENT in tokens,
        gives_key=SCOPE_KEY in tokens,
        gives_student_id_token={SCOPE_OPENID, SCOPE_STUDENT} <= tokens,
    )


# The one place that decides what each scope gives. Every other set of tokens is invalid_scope.
SCOPE_SHAPES: dict[str, ScopeShape] = {
    shape.scope: shape
    for shape in (
        _shape(SCOPE_STUDENT_IDENTITY),
        _shape(SCOPE_TEACHER_IDENTITY),
        _shape(SCOPE_STUDENT_KEY),
        _shape(SCOPE_STUDENT_KEY_IDENTITY),
    )
}
_SCOPES = {shape.tokens: shape.scope for shape in SCOPE_SHAPES.values()}
# The name the Authorization Page shows for a Registered Client that gave no name (ADR 0106).
UNNAMED_REGISTERED_CLIENT = "未命名的程式"

AUTHORIZATION_CODE_TTL = timedelta(seconds=60)
ID_TOKEN_TTL = timedelta(minutes=5)
PENDING_AUTHORIZATION_TTL = timedelta(minutes=10)

# Authorization request parameters the page carries between its steps.
REQUEST_PARAMETERS = (
    "response_type",
    "client_id",
    "redirect_uri",
    "scope",
    "state",
    "code_challenge",
    "code_challenge_method",
    "nonce",
)

_PKCE_VALUE = re.compile(r"[A-Za-z0-9\-._~]{43,128}")
_MAX_STATE_LEN = 2048


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class AuthorizationRequest:
    client: OAuthClientSettings
    redirect_uri: str
    scope: str
    code_challenge: str
    state: str | None = None
    nonce: str | None = None

    @property
    def is_student(self) -> bool:
        """The request takes the person as a student: one of the person's student Standings."""
        return SCOPE_SHAPES[self.scope].joins_as_student

    @property
    def gives_key(self) -> bool:
        """The client gets the student's Classroom API Key."""
        return SCOPE_SHAPES[self.scope].gives_key

    @property
    def client_name(self) -> str:
        if self.client.registered:
            return self.client.name or UNNAMED_REGISTERED_CLIENT
        return self.client.name or self.client.client_id

    @property
    def redirects_to_this_computer(self) -> bool:
        """The redirect URI in use is an `http` loopback URI, so the client runs on this computer."""
        return is_loopback_redirect_uri(self.redirect_uri)

    def parameters(self) -> dict[str, str]:
        params = {
            "response_type": "code",
            "client_id": self.client.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": self.scope,
            "code_challenge": self.code_challenge,
            "code_challenge_method": "S256",
        }
        if self.state is not None:
            params["state"] = self.state
        if self.nonce is not None:
            params["nonce"] = self.nonce
        return params


@dataclass(frozen=True)
class _StudentSitting:
    """A student's sitting that passed the Key Check rule, as the token answers read it."""

    user_id: int
    class_id: int
    sitting: dict[str, Any]
    expires_at: datetime
    now: datetime

    @property
    def session_id(self) -> int:
        return int(self.sitting["id"])

    @property
    def expires_in(self) -> int:
        """Seconds until the sitting's expiry, never below zero."""
        return max(0, int((self.expires_at - self.now).total_seconds()))


@dataclass(frozen=True)
class PendingAuthorization:
    """An authorization request that waits while the person signs in, and its id.

    The Sign-in Page form carries the id, so a post for another request is refused (ADR 0113).
    """

    request: AuthorizationRequest
    pending_id: str


@dataclass(frozen=True)
class FreshSignIn:
    """The Router Sign-in that the Sign-in Page made for one pending request (ADR 0113).

    Only the router writes it, sealed. The Authorization Page skips the confirmation only
    when the browser's current Router Sign-in is ``sign_in_id``. A student sign-in also
    names the seat that it took.
    """

    pending_id: str
    sign_in_id: int
    class_session_id: int | None = None
    login_method: LoginMethod | None = None


class AuthorizationRequestError(Exception):
    """An authorization request the router refuses (RFC 6749 §4.1.2.1).

    With `redirect_uri` set the client and the redirect URI were valid, so the refusal
    goes back to the client; without it the page shows the refusal itself.
    """

    def __init__(
        self,
        error: str,
        description: str,
        *,
        redirect_uri: str | None = None,
        state: str | None = None,
    ):
        super().__init__(description)
        self.error = error
        self.description = description
        self.redirect_uri = redirect_uri
        self.state = state


class NoStudentStandingError(ValueError):
    """「以 … 繼續」 named a sitting in which the user has no student Standing now."""


class TeacherOnlyError(PermissionError):
    """The `openid teacher` scope met a Google user who is neither a teacher nor an admin."""

    def __init__(self, display_name: str):
        super().__init__("teacher only")
        self.display_name = display_name


class TokenRequestError(Exception):
    """A token request the router refuses (RFC 6749 §5.2)."""

    def __init__(self, error: str, description: str, status_code: int = 400):
        super().__init__(description)
        self.error = error
        self.description = description
        self.status_code = status_code


class OAuthUseCase:
    def __init__(
        self,
        repo: RouterRepositoryPort,
        portal: PortalUseCase,
        settings: RouterSettings,
        signing_key: OAuthSigningKey,
        *,
        clock: Callable[[], datetime] = _utc_now,
        environ: Mapping[str, str] = os.environ,
    ):
        self.repo = repo
        self.portal = portal
        self.settings = settings
        self.signing_key = signing_key
        self.clock = clock
        self.environ = environ
        self.issuer = settings.public_url.rstrip("/")
        secret = settings.auth.session_secret
        self._code_key = derive_key(secret, b"vcr-oauth-authorization-code")
        self._pending_key = derive_key(secret, b"vcr-oauth-pending-authorization")
        self._refresh_key = derive_key(secret, b"vcr-oauth-classroom-refresh")
        self._fresh_key = derive_key(secret, b"vcr-oauth-fresh-sign-in")
        self._notice_key = derive_key(secret, b"vcr-oauth-sign-in-notice")
        self.standings = Standings(repo, clock)
        self.clients = OAuthClients(settings.oauth, settings.auth.session_secret, clock)

    # Discovery

    def discovery(self) -> dict[str, Any]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/oauth/authorize",
            "token_endpoint": f"{self.issuer}/oauth/token",
            "jwks_uri": f"{self.issuer}/oauth/jwks",
            "registration_endpoint": f"{self.issuer}/oauth/register",
            # ADR 0114: GET /oauth/logout ends the browser's Router Sign-in.
            "end_session_endpoint": f"{self.issuer}/oauth/logout",
            "scopes_supported": list(SUPPORTED_SCOPES),
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": [
                "none",
                "client_secret_post",
                "client_secret_basic",
            ],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": [self.signing_key.alg],
            "claims_supported": [
                "iss",
                "aud",
                "sub",
                "name",
                "iat",
                "exp",
                "nonce",
                "class_id",
                "class_name",
                "class_session_id",
                "session_name",
                "login_method",
                "sid",
            ],
            "authorization_response_iss_parameter_supported": True,
        }

    def jwks(self) -> dict[str, Any]:
        return self.signing_key.jwks()

    # Dynamic Client Registration (ADR 0106)

    def register_client(self, metadata: Any) -> dict[str, Any]:
        """Register a Registered Client. A refusal raises ClientRegistrationError."""
        return self.clients.register(metadata)

    # Authorization request

    def parse_authorization_request(
        self, items: list[tuple[str, str]] | Mapping[str, str]
    ) -> AuthorizationRequest:
        pairs = list(items.items()) if isinstance(items, Mapping) else list(items)
        params: dict[str, str] = {}
        duplicated: set[str] = set()
        for name, value in pairs:
            if name not in REQUEST_PARAMETERS:
                continue
            if name in params:
                duplicated.add(name)
            params[name] = value

        client_id = params.get("client_id", "")
        client = self.clients.find(client_id)
        if client is None or "client_id" in duplicated:
            raise AuthorizationRequestError("invalid_client", "這個應用程式沒有登記在 VCRouter。")
        redirect_uri = params.get("redirect_uri", "")
        if "redirect_uri" in duplicated or not _redirect_uri_registered(redirect_uri, client.redirect_uris):
            raise AuthorizationRequestError("invalid_request", "這個應用程式的返回網址沒有登記在 VCRouter。")

        state = params.get("state")

        def refuse(error: str, description: str) -> AuthorizationRequestError:
            return AuthorizationRequestError(error, description, redirect_uri=redirect_uri, state=state)

        if duplicated:
            raise refuse("invalid_request", f"repeated parameter: {sorted(duplicated)[0]}")
        if state is not None and len(state) > _MAX_STATE_LEN:
            raise refuse("invalid_request", "state is too long")
        if params.get("response_type") != "code":
            raise refuse("unsupported_response_type", "response_type must be code")
        tokens = frozenset((params.get("scope") or "").split())
        if not tokens:
            # Only a Registered Client gets a scope it did not name (ADR 0109).
            if not client.registered:
                raise refuse("invalid_scope", "scope is required for this client")
            tokens = frozenset(client.scopes)
        scope = _SCOPES.get(tokens)
        if scope is None or not _client_may_ask(client, SCOPE_SHAPES[scope]):
            raise refuse("invalid_scope", "scope is not allowed for this client")
        if params.get("code_challenge_method") != "S256":
            raise refuse("invalid_request", "PKCE with code_challenge_method S256 is required")
        code_challenge = params.get("code_challenge", "")
        if _PKCE_VALUE.fullmatch(code_challenge) is None:
            raise refuse("invalid_request", "code_challenge is missing or malformed")
        nonce = params.get("nonce")
        if nonce is not None and len(nonce) > 512:
            raise refuse("invalid_request", "nonce is too long")
        return AuthorizationRequest(
            client=client,
            redirect_uri=redirect_uri,
            scope=scope,
            code_challenge=code_challenge,
            state=state,
            nonce=nonce,
        )

    def error_redirect(self, error: AuthorizationRequestError) -> str:
        assert error.redirect_uri is not None
        params = {"error": error.error, "error_description": error.description}
        if error.state is not None:
            params["state"] = error.state
        params["iss"] = self.issuer
        return _with_query(error.redirect_uri, params)

    def access_denied_redirect(self, request: AuthorizationRequest) -> str:
        return self.error_redirect(
            AuthorizationRequestError(
                "access_denied",
                "the person declined or may not sign in with this scope",
                redirect_uri=request.redirect_uri,
                state=request.state,
            )
        )

    # Authorization Page outcomes

    def student_choices(self, user_id: int) -> list[StudentStanding]:
        """The 「以 … 繼續」 buttons of a student request: every student Standing of the user now (ADR 0113).

        A sitting that has not started, or that ended, gives no Standing. A teacher or admin
        Standing is never one of them.
        """
        return self.standings.student_standings(user_id)

    def continue_as_student(
        self,
        request: AuthorizationRequest,
        user_id: int,
        class_session_id: int,
        login_method: LoginMethod,
        sign_in_id: int,
    ) -> str:
        """The code redirect for 「以 … 繼續」: the same key, no new seat (ADR 0113).

        The caller takes ``user_id``, ``login_method`` and ``sign_in_id`` only from the browser's
        Router Sign-in, never from a form; the form names only the sitting. The ID token names
        ``sign_in_id`` as ``sid`` (ADR 0114). No student Standing in that sitting raises
        NoStudentStandingError.
        """
        if not request.is_student:
            raise ValueError("這個登入只接受教師。")
        if self.standings.student_standing(int(user_id), int(class_session_id)) is None:
            raise NoStudentStandingError("找不到這堂課的座位，請重新選擇或用其他邀請碼加入。")
        return self._code_redirect(request, user_id, class_session_id, login_method, sign_in_id=sign_in_id)

    def authorize_teacher(self, request: AuthorizationRequest, user_id: int, sign_in_id: int | None = None) -> str:
        """The code redirect for ``openid teacher``. A user with no teacher or admin Standing raises TeacherOnlyError.

        ``sign_in_id`` is the browser's current Router Sign-in; the ID token names it as ``sid`` (ADR 0114).
        """
        if not self.standings.is_teacher_or_admin(user_id):
            raise TeacherOnlyError(self.display_name(user_id))
        return self._code_redirect(request, user_id, None, None, sign_in_id=sign_in_id)

    def finish_fresh_sign_in(self, request: AuthorizationRequest, user_id: int, fresh: FreshSignIn) -> str:
        """The result for a person who just signed in on the Sign-in Page for this request (ADR 0113).

        The caller checked that ``fresh`` belongs to the pending request, and that the browser's
        current Router Sign-in is the one that ``fresh`` names. A student request uses the seat
        that the Sign-in Page took. A teacher request needs a teacher or admin Standing.
        """
        if not request.is_student:
            return self.authorize_teacher(request, user_id, fresh.sign_in_id)
        if fresh.class_session_id is None or fresh.login_method is None:
            raise ValueError("請先輸入邀請碼。")
        return self._code_redirect(
            request, user_id, fresh.class_session_id, fresh.login_method, sign_in_id=fresh.sign_in_id
        )

    def teacher_name(self, user_id: int) -> str | None:
        """The Display Name of a user with a teacher or admin Standing, else None (ADR 0113).

        The Display Name is the user's name and never the email, as in the teacher's ID token.
        """
        if not self.standings.is_teacher_or_admin(user_id):
            return None
        return self.display_name(user_id)

    def display_name(self, user_id: int) -> str:
        """The user's Display Name, never the email."""
        return str((self.repo.get_user(user_id) or {}).get("name") or "")

    def _code_redirect(
        self,
        request: AuthorizationRequest,
        user_id: int,
        session_id: int | None,
        login_method: LoginMethod | None,
        *,
        sign_in_id: int | None,
    ) -> str:
        """The code redirect. The code names ``sign_in_id``, the Router Sign-in current at issue (ADR 0114)."""
        expires = self.clock() + AUTHORIZATION_CODE_TTL
        grant = {
            "n": secrets.token_urlsafe(18),
            "c": request.client.client_id,
            "r": request.redirect_uri,
            "p": request.code_challenge,
            "s": request.scope,
            "u": int(user_id),
            "k": session_id,
            "e": int(expires.timestamp()),
        }
        if request.nonce is not None:
            grant["o"] = request.nonce
        if login_method is not None:
            grant["m"] = login_method
        if sign_in_id is not None:
            grant["i"] = int(sign_in_id)
        params = {"code": self._seal(self._code_key, grant)}
        if request.state is not None:
            params["state"] = request.state
        params["iss"] = self.issuer
        return _with_query(request.redirect_uri, params)

    # The pending request waits in a sealed cookie while the person signs in (ADR 0113).

    def start_pending(self, request: AuthorizationRequest) -> tuple[PendingAuthorization, str]:
        """A new pending request with a new id, and its sealed text for the cookie."""
        pending = PendingAuthorization(request=request, pending_id=secrets.token_urlsafe(18))
        expires = self.clock() + PENDING_AUTHORIZATION_TTL
        sealed = self._seal(
            self._pending_key,
            {"q": request.parameters(), "n": pending.pending_id, "e": int(expires.timestamp())},
        )
        return pending, sealed

    def open_pending(self, sealed: str | None) -> PendingAuthorization | None:
        payload = self._open(self._pending_key, sealed or "")
        if payload is None or not isinstance(payload.get("q"), dict) or not isinstance(payload.get("n"), str):
            return None
        try:
            request = self.parse_authorization_request(
                {str(k): str(v) for k, v in payload["q"].items()}
            )
        except AuthorizationRequestError:
            return None
        return PendingAuthorization(request=request, pending_id=payload["n"])

    def seal_fresh_sign_in(self, fresh: FreshSignIn) -> str:
        """The sealed record of the Router Sign-in that the Sign-in Page made for one pending request."""
        expires = self.clock() + PENDING_AUTHORIZATION_TTL
        return self._seal(
            self._fresh_key,
            {
                "p": fresh.pending_id,
                "s": fresh.sign_in_id,
                "k": fresh.class_session_id,
                "m": fresh.login_method,
                "e": int(expires.timestamp()),
            },
        )

    def seal_notice(self, message: str, invite_code: str) -> str:
        """The sealed notice of a failed Google login for the Sign-in Page, with the Invite Code that the person typed."""
        expires = self.clock() + PENDING_AUTHORIZATION_TTL
        return self._seal(self._notice_key, {"n": message, "i": invite_code, "e": int(expires.timestamp())})

    def open_notice(self, sealed: str | None) -> tuple[str | None, str]:
        """The notice and the Invite Code of a sealed notice; a text that the router did not seal gives none."""
        payload = self._open(self._notice_key, sealed or "")
        if payload is None:
            return None, ""
        message, invite_code = payload.get("n"), payload.get("i")
        return (
            message if isinstance(message, str) and message else None,
            invite_code if isinstance(invite_code, str) else "",
        )

    def open_fresh_sign_in(self, sealed: str | None) -> FreshSignIn | None:
        payload = self._open(self._fresh_key, sealed or "")
        if payload is None:
            return None
        pending_id, sign_in_id = payload.get("p"), payload.get("s")
        class_session_id, login_method = payload.get("k"), payload.get("m")
        if not isinstance(pending_id, str) or not _is_int(sign_in_id):
            return None
        if class_session_id is not None and not _is_int(class_session_id):
            return None
        if login_method is not None and login_method not in LOGIN_METHODS:
            return None
        return FreshSignIn(
            pending_id=pending_id,
            sign_in_id=sign_in_id,
            class_session_id=class_session_id,
            login_method=login_method,
        )

    # Token endpoint

    def exchange(self, form: Mapping[str, str], authorization: str | None) -> dict[str, Any]:
        client = self._authenticate_client(form, authorization)
        grant_type = form.get("grant_type")
        if grant_type == "refresh_token":
            return self._refresh_classroom_token(client, form)
        if grant_type != "authorization_code":
            raise TokenRequestError("unsupported_grant_type", "grant_type must be authorization_code or refresh_token")
        code = form.get("code") or ""
        if not code:
            raise TokenRequestError("invalid_request", "code is required")
        verifier = form.get("code_verifier") or ""
        if not verifier:
            raise TokenRequestError("invalid_request", "code_verifier is required")
        grant = self._open(self._code_key, code)
        if grant is None or grant.get("c") != client.client_id:
            raise TokenRequestError("invalid_grant", "the code is invalid or expired")
        if not self.repo.try_consume_handoff_nonce(f"oauth-code:{grant['n']}"):
            raise TokenRequestError("invalid_grant", "the code was already used")
        if form.get("redirect_uri") != grant.get("r"):
            raise TokenRequestError("invalid_grant", "redirect_uri does not match the authorization request")
        challenge = b64url(hashlib.sha256(verifier.encode("ascii", "replace")).digest())
        if _PKCE_VALUE.fullmatch(verifier) is None or not hmac.compare_digest(challenge, str(grant.get("p"))):
            raise TokenRequestError("invalid_grant", "code_verifier does not match the code_challenge")
        nonce = grant.get("o") if isinstance(grant.get("o"), str) else None
        shape = _grant_shape(grant)
        if shape.gives_key:
            return self._classroom_token(client, grant, nonce)
        if shape.joins_as_student:
            return self._student_identity_token(client, grant, nonce)
        return self._teacher_token(client, int(grant["u"]), nonce, _sid(grant))

    def _refresh_classroom_token(self, client: OAuthClientSettings, form: Mapping[str, str]) -> dict[str, Any]:
        refresh_token = form.get("refresh_token") or ""
        if not refresh_token:
            raise TokenRequestError("invalid_request", "refresh_token is required")
        grant = self._open(self._refresh_key, refresh_token)
        if grant is None or grant.get("c") != client.client_id:
            raise TokenRequestError("invalid_grant", "the refresh token is invalid or expired")
        shape = _grant_shape(grant)
        # The same rule as the authorization request: the client may still ask for this scope.
        if not shape.gives_key or not _client_may_ask(client, shape):
            raise TokenRequestError("invalid_grant", f"the client may no longer ask for {shape.scope}")
        # A refresh is not an authentication, so its Student ID Token carries no nonce (OIDC Core §12.2).
        return self._classroom_token(client, grant, None)

    def _classroom_token(
        self, client: OAuthClientSettings, grant: Mapping[str, Any], nonce: str | None
    ) -> dict[str, Any]:
        """The classroom answer for a code or a refresh grant, with a Student ID Token when the scope gives one."""
        shape = _grant_shape(grant)
        login_method = _login_method(grant) if shape.gives_student_id_token else None
        # The client gets the key, so this counts as a use of it, as a Key Check does.
        seat = self._student_sitting(grant, record_use=True)
        refresh_grant: dict[str, Any] = {
            "c": client.client_id,
            "u": seat.user_id,
            "k": seat.session_id,
            "s": shape.scope,
            "e": int(seat.expires_at.timestamp()),
        }
        if login_method is not None:
            refresh_grant["m"] = login_method
        sid = _sid(grant)
        if sid is not None:
            # A refreshed Student ID Token keeps the sid of the sign-in (ADR 0114).
            refresh_grant["i"] = sid
        body: dict[str, Any] = {
            "access_token": self.repo.classroom_api_key(seat.user_id, seat.session_id),
            "token_type": "Bearer",
            "expires_in": seat.expires_in,
            "scope": shape.scope,
            "refresh_token": self._seal(self._refresh_key, refresh_grant),
        }
        if login_method is not None:
            body["id_token"] = self._student_id_token(client, seat, login_method, nonce, sid)
        return body

    def _student_identity_token(
        self, client: OAuthClientSettings, grant: Mapping[str, Any], nonce: str | None
    ) -> dict[str, Any]:
        """The `openid student` answer: a Student ID Token only, no key and no refresh token (ADR 0109)."""
        shape = _grant_shape(grant)
        login_method = _login_method(grant)
        # The key stays in the router, so this is not a use of it, as for the Student Check.
        seat = self._student_sitting(grant, record_use=False)
        return {
            "id_token": self._student_id_token(client, seat, login_method, nonce, _sid(grant)),
            "token_type": "Bearer",
            "expires_in": seat.expires_in,
            "scope": shape.scope,
        }

    def _student_sitting(self, grant: Mapping[str, Any], *, record_use: bool) -> _StudentSitting:
        """The student's sitting that the grant names, once the student passes the Key Check rule (ADR 0109)."""
        user_id, session_id = int(grant["u"]), int(grant["k"])
        now = self.clock()
        context, _reason = check_students_classroom_key(
            self.repo,
            user_id,
            session_id,
            now=now,
            record_use=record_use,
            last_used_write_interval=LAST_USED_WRITE_INTERVAL,
        )
        if context is None:
            raise TokenRequestError("invalid_grant", "the student's key for this sitting is no longer usable")
        class_id = int(context.class_id)
        sitting = next(
            (s for s in self.repo.list_class_sessions(class_id) if int(s["id"]) == session_id),
            None,
        )
        expires_at = parse_dt(sitting["expires_at"]) if sitting else None
        if sitting is None or expires_at is None:
            raise TokenRequestError("invalid_grant", "the sitting has no expiry")
        return _StudentSitting(user_id=user_id, class_id=class_id, sitting=sitting, expires_at=expires_at, now=now)

    def _student_id_token(
        self,
        client: OAuthClientSettings,
        seat: _StudentSitting,
        login_method: LoginMethod,
        nonce: str | None,
        sid: int | None,
    ) -> str:
        """The Student ID Token: display facts only, never an email, a Google subject, an Invite Code or a key.

        ``sid`` names the Router Sign-in that made the token (ADR 0114).
        """
        user = self.repo.get_user(seat.user_id) or {}
        klass = self.repo.get_class(seat.class_id) or {}
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": client.client_id,
            "sub": str(seat.user_id),
            "iat": int(seat.now.timestamp()),
            "exp": int(seat.expires_at.timestamp()),
            "name": str(user.get("name") or ""),
            "class_id": seat.class_id,
            "class_name": str(klass.get("name") or ""),
            "class_session_id": seat.session_id,
            "session_name": str(seat.sitting.get("name") or ""),
            "login_method": login_method,
        }
        if nonce is not None:
            claims["nonce"] = nonce
        if sid is not None:
            claims["sid"] = sid
        return self.signing_key.sign_jwt(claims)

    def _teacher_token(
        self, client: OAuthClientSettings, user_id: int, nonce: str | None, sid: int | None
    ) -> dict[str, Any]:
        user = self.repo.get_user(user_id)
        if user is None or not self.standings.is_teacher_or_admin(user_id):
            raise TokenRequestError("invalid_grant", "the user may no longer sign in as a teacher")
        now = self.clock()
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": client.client_id,
            "sub": str(int(user_id)),
            "name": str(user.get("name") or ""),
            "iat": int(now.timestamp()),
            "exp": int((now + ID_TOKEN_TTL).timestamp()),
        }
        if nonce is not None:
            claims["nonce"] = nonce
        if sid is not None:
            claims["sid"] = sid
        return {
            "id_token": self.signing_key.sign_jwt(claims),
            "token_type": "Bearer",
            "expires_in": int(ID_TOKEN_TTL.total_seconds()),
            "scope": SCOPE_TEACHER_IDENTITY,
        }

    def _authenticate_client(self, form: Mapping[str, str], authorization: str | None) -> OAuthClientSettings:
        basic_id: str | None = None
        basic_secret: str | None = None
        if authorization and authorization[:6].lower() == "basic ":
            try:
                decoded = base64.b64decode(authorization[6:].strip(), validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError):
                raise TokenRequestError("invalid_client", "unreadable Basic credentials", 401) from None
            if ":" not in decoded:
                raise TokenRequestError("invalid_client", "unreadable Basic credentials", 401)
            raw_id, raw_secret = decoded.split(":", 1)
            basic_id, basic_secret = unquote_plus(raw_id), unquote_plus(raw_secret)
        form_id = form.get("client_id") or None
        form_secret = form.get("client_secret") or None
        if basic_id is not None and form_secret is not None:
            raise TokenRequestError("invalid_request", "use one client authentication method")
        if basic_id is not None and form_id is not None and form_id != basic_id:
            raise TokenRequestError("invalid_client", "client_id does not match the credentials", 401)
        client_id = basic_id if basic_id is not None else form_id
        client = self.clients.find(client_id)
        if client is None:
            raise TokenRequestError("invalid_client", "unknown client", 401)
        if client.has_secret:
            presented = basic_secret if basic_id is not None else form_secret
            if not presented or not self._secret_matches(client, presented):
                raise TokenRequestError("invalid_client", "client authentication failed", 401)
        return client

    def _secret_matches(self, client: OAuthClientSettings, presented: str) -> bool:
        presented_digest = hashlib.sha256(presented.encode("utf-8")).digest()
        if client.client_secret_sha256:
            return hmac.compare_digest(presented_digest, bytes.fromhex(client.client_secret_sha256))
        stored = self.environ.get(client.client_secret_env) or ""
        if not stored:
            return False
        return hmac.compare_digest(presented_digest, hashlib.sha256(stored.encode("utf-8")).digest())

    # Signed payloads

    def _seal(self, key: bytes, payload: dict[str, Any]) -> str:
        return seal(key, payload)

    def _open(self, key: bytes, sealed: str) -> dict[str, Any] | None:
        """The payload of a sealed text (oauth_seals.py), or None once it has expired."""
        payload = open_seal(key, sealed)
        if payload is None or not isinstance(payload.get("e"), int):
            return None
        if self.clock().timestamp() >= payload["e"]:
            return None
        return payload


def _grant_shape(grant: Mapping[str, Any]) -> ScopeShape:
    # A refresh token from before ADR 0109 names no scope or an old name: the student authorizes again.
    shape = SCOPE_SHAPES.get(grant.get("s"))
    if shape is None:
        raise TokenRequestError("invalid_grant", "the grant names an unknown scope")
    return shape


def _login_method(grant: Mapping[str, Any]) -> LoginMethod:
    if grant.get("m") not in LOGIN_METHODS:
        raise TokenRequestError("invalid_grant", "the grant names no login method")
    return grant["m"]


def _sid(grant: Mapping[str, Any]) -> int | None:
    """The Router Sign-in id that a code or a refresh grant names, if any (ADR 0114)."""
    value = grant.get("i")
    return value if _is_int(value) else None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _client_may_ask(client: OAuthClientSettings, shape: ScopeShape) -> bool:
    """The client's configuration allows every token that the scope needs."""
    return shape.tokens <= frozenset(client.scopes)


def _redirect_uri_registered(requested: str, registered: tuple[str, ...]) -> bool:
    """Exact match, except that an `http` loopback URI may carry any port (RFC 8252 §7.3)."""
    if requested in registered:
        return True
    if not is_loopback_redirect_uri(requested):
        return False
    asked = urlsplit(requested)
    for uri in registered:
        if not is_loopback_redirect_uri(uri):
            continue
        known = urlsplit(uri)
        if (known.hostname, known.path, known.query) == (asked.hostname, asked.path, asked.query):
            return True
    return False


def _with_query(uri: str, params: dict[str, str]) -> str:
    parts = urlsplit(uri)
    query = parse_qsl(parts.query, keep_blank_values=True) + list(params.items())
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
