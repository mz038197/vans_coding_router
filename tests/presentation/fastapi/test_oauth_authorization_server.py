"""The router as the OAuth authorization server, over HTTP (ADR 0094)."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.oauth_seals import derive_key, seal
from src.application.use_cases.oauth_use_case import OAuthUseCase
from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.auth.google_oauth import GoogleOAuthService, GoogleUserClaims
from src.infrastructure.auth.oauth_signing import load_oauth_signing_key
from src.infrastructure.config import (
    AuthSettings,
    DatabaseSettings,
    OAuthClientSettings,
    OAuthSettings,
    RouterSettings,
    load_router_settings,
)
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.routers.oauth_router import create_oauth_router
from src.presentation.fastapi.routers.portal_router import create_portal_router
from src.presentation.fastapi.routers.sign_in_router import create_sign_in_router

PUBLIC_URL = "http://testserver"
LOOPBACK_URL = "http://127.0.0.1"
AGENT_CALLBACK = "https://agent.example/oauth/callback"
BOOKING_CALLBACK = "https://booking.example/auth/callback"
AGENT_SECRET = "agent-builder-secret"
ROAD_TEST_CALLBACK = "https://road-test.example/auth/callback"
EVERY_SCOPE_CALLBACK = "https://every.example/cb"
VANSPOD_CALLBACK = "http://127.0.0.1/oauth/callback"
EXTENSION_CALLBACK = "vscode://vans-coding.vans-classroom-install/oauth/callback"

_PEM = (
    rsa.generate_private_key(public_exponent=65537, key_size=2048)
    .private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    .decode("ascii")
)


VSCODE_WEB_CALLBACK = "https://vscode.dev/redirect"
VSCODE_INSIDERS_CALLBACK = "https://insiders.vscode.dev/redirect"


def _settings(tmp_path, *, session_secret: str = "test-session-secret", public_url: str = PUBLIC_URL) -> RouterSettings:
    return RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url=public_url,
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(
            teacher_domain="school.edu",
            admin_emails=("admin@gmail.com",),
            session_secret=session_secret,
            dev_auth_enabled=True,
        ),
        oauth=OAuthSettings(
            clients={
                "agent-builder": OAuthClientSettings(
                    client_id="agent-builder",
                    name="Agent Builder",
                    redirect_uris=(AGENT_CALLBACK,),
                    scopes=("student", "key"),
                    client_secret_sha256=hashlib.sha256(AGENT_SECRET.encode()).hexdigest(),
                ),
                "env-client": OAuthClientSettings(
                    client_id="env-client",
                    redirect_uris=(AGENT_CALLBACK,),
                    scopes=("student", "key"),
                    client_secret_env="TEST_OAUTH_ENV_CLIENT_SECRET",
                ),
                "vanspod": OAuthClientSettings(
                    client_id="vanspod",
                    name="VansPod",
                    redirect_uris=(VANSPOD_CALLBACK, "http://localhost/oauth/callback"),
                    scopes=("openid", "student", "key"),
                ),
                "vans-classroom-extension": OAuthClientSettings(
                    client_id="vans-classroom-extension",
                    name="Vans Classroom",
                    redirect_uris=(EXTENSION_CALLBACK,),
                    scopes=("openid", "student", "key"),
                ),
                "road-test": OAuthClientSettings(
                    client_id="road-test",
                    name="路考網站",
                    redirect_uris=(ROAD_TEST_CALLBACK,),
                    scopes=("openid", "student", "teacher"),
                ),
                # Every scope token, so that only the combination rule can refuse a request.
                "every-scope": OAuthClientSettings(
                    client_id="every-scope",
                    redirect_uris=(EVERY_SCOPE_CALLBACK,),
                    scopes=("openid", "student", "teacher", "key"),
                ),
                "club-booking-admin": OAuthClientSettings(
                    client_id="club-booking-admin",
                    name="社團預約板",
                    redirect_uris=(BOOKING_CALLBACK,),
                    scopes=("openid", "teacher"),
                ),
            },
            registered_client_redirect_uris=(VSCODE_WEB_CALLBACK, VSCODE_INSIDERS_CALLBACK),
        ),
    )


class Harness:
    def __init__(
        self,
        tmp_path,
        *,
        google: bool = False,
        session_secret: str = "test-session-secret",
        public_url: str = PUBLIC_URL,
        base_url: str | None = None,
    ):
        self.settings = _settings(tmp_path, session_secret=session_secret, public_url=public_url)
        if google:
            self.settings = replace(
                self.settings,
                auth=replace(self.settings.auth, google_client_id="gid", google_client_secret="gsecret"),
            )
        self.repo = SqliteRouterRepository(self.settings.database.path, self.settings)
        portal = PortalUseCase(self.repo, self.settings)
        self.clock_offset = timedelta(0)
        oauth = OAuthUseCase(
            self.repo,
            portal,
            self.settings,
            load_oauth_signing_key(_PEM),
            clock=lambda: datetime.now(UTC) + self.clock_offset,
        )
        app = FastAPI()
        app.include_router(create_portal_router(portal, self.settings))
        app.include_router(create_sign_in_router(portal, self.settings, oauth))
        app.include_router(create_oauth_router(oauth, self.settings))
        self.client = TestClient(
            app,
            # The development login stands in for Google only on loopback, so the default harness calls 127.0.0.1.
            base_url=base_url or (LOOPBACK_URL if public_url == PUBLIC_URL else public_url),
            headers={"Origin": public_url},
            follow_redirects=False,
        )

    def live_session(self, **changes):
        teacher = self.repo.upsert_google_user("teacher@school.edu", "Teacher")
        klass = self.repo.create_class(teacher["id"], "Demo", None)
        session = self.repo.create_class_session(klass["id"], teacher["id"], "Week 1")
        if changes:
            session = self.repo.update_class_session(klass["id"], session["id"], **changes)
        return teacher, klass, session

    def sign_in(self, email: str, name: str) -> dict:
        user = self.repo.upsert_google_user(email, name)
        token, _ = self.repo.create_router_sign_in(user["id"], "Test browser")
        self.client.cookies.set("vcr_portal_session", token)
        return user


def _pkce(seed: bytes = b"v") -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(seed * 40).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


VERIFIER, CHALLENGE = _pkce()


def _authorize_params(client_id="agent-builder", redirect_uri=AGENT_CALLBACK, scope="student key", **extra):
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": "xyz-state",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
    }
    params.update(extra)
    return {k: v for k, v in params.items() if v is not None}


def _query(location: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}


SIGN_IN = "/oauth/signin"
RESUME = "/oauth/authorize/resume"
_PENDING_FIELD = re.compile(r'name="pending" value="([^"]*)"')


def _sign_in_page(h: "Harness", **params):
    """Open the Authorization Page like a browser and follow it to the Sign-in Page (ADR 0113).

    A browser with a Router Sign-in sees the confirmation page first. For a student
    request, its 「用其他邀請碼」 leads to the Sign-in Page and keeps the Router Sign-in.
    For a teacher request, its 「不是我」 ends the Router Sign-in; the same user then signs
    in again, as the development login does in place of Google.
    """
    start = h.client.get("/oauth/authorize", params=_authorize_params(**params))
    if start.status_code == 200 and 'value="other_invite"' in start.text:
        start = h.client.post("/oauth/authorize", data={**_authorize_params(**params), "method": "other_invite"})
    elif start.status_code == 200 and 'value="not_me"' in start.text:
        user_id = h.repo.authenticate_router_sign_in(h.client.cookies.get("vcr_portal_session")).user_id
        start = h.client.post("/oauth/authorize", data={**_authorize_params(**params), "method": "not_me"})
        token, _ = h.repo.create_router_sign_in(user_id, "Test browser")
        h.client.cookies.set("vcr_portal_session", token)
    assert start.status_code == 303, start.text
    assert start.headers["location"] == SIGN_IN
    page = h.client.get(SIGN_IN)
    assert page.status_code == 200, page.text
    return page


def _goes_to_sign_in(response) -> bool:
    return response.status_code == 303 and response.headers["location"] == SIGN_IN


def _pending_id(page) -> str:
    match = _PENDING_FIELD.search(page.text)
    assert match, "the Sign-in Page form names no pending request"
    return match.group(1)


def _sign_in_post(h: "Harness", page, **form):
    return h.client.post(SIGN_IN, data={"pending": _pending_id(page), **form})


def _finish(h: "Harness", posted):
    """After a sign-in that returns to the Authorization Page, open its resume step."""
    if posted.status_code != 303 or posted.headers["location"] != RESUME:
        return posted
    return h.client.get(RESUME)


def _open_page(h: "Harness", params: dict):
    """GET the Authorization Page; a request that goes to the Sign-in Page shows that page."""
    response = h.client.get("/oauth/authorize", params=params)
    if response.status_code == 303 and response.headers["location"] == SIGN_IN:
        return h.client.get(SIGN_IN)
    return response


def _nickname_post(h: "Harness", invite_code: str, nickname: str = "Ada", **params):
    """Nickname Redeem on the Sign-in Page for this request, then the resume step."""
    page = _sign_in_page(h, **params)
    return _finish(h, _sign_in_post(h, page, method="nickname", invite_code=invite_code, nickname=nickname))


def _nickname_code(h: "Harness", invite_code: str, nickname: str = "Ada", **params) -> str:
    response = _nickname_post(h, invite_code, nickname, **params)
    assert response.status_code == 302, response.text
    query = _query(response.headers["location"])
    assert query["state"] == "xyz-state"
    return query["code"]


def _token(h: "Harness", code: str, *, verifier=VERIFIER, redirect_uri=AGENT_CALLBACK, auth=("agent-builder", AGENT_SECRET), **extra):
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier}
    data.update(extra)
    return h.client.post("/oauth/token", data=data, auth=auth)


def _b64json(part: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def _verify_rs256(token: str, jwks: dict) -> dict:
    header_part, payload_part, signature_part = token.split(".")
    header = _b64json(header_part)
    assert header["alg"] == "RS256"
    jwk = next(k for k in jwks["keys"] if k["kid"] == header["kid"])

    def as_int(value: str) -> int:
        return int.from_bytes(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)), "big")

    public_key = RSAPublicNumbers(as_int(jwk["e"]), as_int(jwk["n"])).public_key()
    signature = base64.urlsafe_b64decode(signature_part + "=" * (-len(signature_part) % 4))
    public_key.verify(signature, f"{header_part}.{payload_part}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return _b64json(payload_part)


@pytest.fixture
def h(tmp_path) -> Harness:
    return Harness(tmp_path)


# Discovery and keys


@pytest.mark.parametrize("path", ["/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"])
def test_discovery_names_the_endpoints_and_s256(h, path):
    response = h.client.get(path)

    assert response.status_code == 200
    doc = response.json()
    assert doc["issuer"] == PUBLIC_URL
    assert doc["authorization_endpoint"] == f"{PUBLIC_URL}/oauth/authorize"
    assert doc["token_endpoint"] == f"{PUBLIC_URL}/oauth/token"
    assert doc["jwks_uri"] == f"{PUBLIC_URL}/oauth/jwks"
    assert doc["code_challenge_methods_supported"] == ["S256"]
    assert set(doc["token_endpoint_auth_methods_supported"]) == {"none", "client_secret_post", "client_secret_basic"}
    # Only the four new scope tokens (ADR 0109); the old names are not advertised.
    assert sorted(doc["scopes_supported"]) == ["key", "openid", "student", "teacher"]
    assert doc["response_types_supported"] == ["code"]
    assert doc["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert doc["id_token_signing_alg_values_supported"] == ["RS256"]


def test_jwks_serves_only_the_public_signing_key(h):
    response = h.client.get("/oauth/jwks")

    assert response.status_code == 200
    (key,) = response.json()["keys"]
    assert key["kty"] == "RSA"
    assert key["alg"] == "RS256"
    assert key["use"] == "sig"
    assert key["kid"]
    assert "d" not in key and "p" not in key


# Authorization request validation


def test_unknown_client_is_refused_on_the_page_not_redirected(h):
    response = h.client.get("/oauth/authorize", params=_authorize_params(client_id="nobody"))

    assert response.status_code == 400
    assert "location" not in response.headers
    assert "無法完成授權" in response.text


@pytest.mark.parametrize(
    "uri", [AGENT_CALLBACK + "/", AGENT_CALLBACK + "?x=1", "https://evil.example/cb", None]
)
def test_redirect_uri_must_match_exactly_or_the_page_refuses(h, uri):
    response = h.client.get("/oauth/authorize", params=_authorize_params(redirect_uri=uri))

    assert response.status_code == 400
    assert "location" not in response.headers


def test_scope_not_allowed_for_the_client_redirects_invalid_scope(h):
    response = h.client.get("/oauth/authorize", params=_authorize_params(scope="openid teacher"))

    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith(AGENT_CALLBACK + "?")
    query = _query(location)
    assert query["error"] == "invalid_scope"
    assert query["state"] == "xyz-state"
    assert "code" not in query


def test_unknown_scope_combination_is_invalid_scope(h):
    response = h.client.get(
        "/oauth/authorize",
        params=_authorize_params(client_id="club-booking-admin", redirect_uri=BOOKING_CALLBACK, scope="teacher"),
    )

    assert _query(response.headers["location"])["error"] == "invalid_scope"


@pytest.mark.parametrize(
    "changes",
    [
        {"code_challenge_method": None},
        {"code_challenge_method": "plain"},
        {"code_challenge": None},
        {"code_challenge": "short"},
    ],
)
def test_pkce_s256_is_required(h, changes):
    response = h.client.get("/oauth/authorize", params=_authorize_params(**changes))

    assert response.status_code == 302
    assert _query(response.headers["location"])["error"] == "invalid_request"


def test_response_type_other_than_code_is_unsupported(h):
    response = h.client.get("/oauth/authorize", params=_authorize_params(response_type="token"))

    assert _query(response.headers["location"])["error"] == "unsupported_response_type"


def test_student_mode_asks_invite_code_then_nickname_or_google(h):
    response = _open_page(h, _authorize_params())

    assert response.status_code == 200
    page = response.text
    assert page.index('name="invite_code"') < page.index('name="nickname"')
    assert page.index("以暱稱加入") < page.index("以 Google 帳號加入")
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"


def _form_action(response) -> set[str]:
    for directive in response.headers["content-security-policy"].split(";"):
        name, _, sources = directive.strip().partition(" ")
        if name == "form-action":
            return set(sources.split())
    raise AssertionError("no form-action directive")


def test_page_lets_its_form_end_at_google_and_at_the_clients_callback(tmp_path):
    # Chrome applies form-action to every redirect after a submit, so the
    # page must allow Google's login and the client's own callback.
    h = Harness(tmp_path, google=True)
    for client_id, redirect_uri, scope, source in [
        ("agent-builder", AGENT_CALLBACK, "student key", "https://agent.example"),
        ("club-booking-admin", BOOKING_CALLBACK, "openid teacher", "https://booking.example"),
        # A loopback callback keeps its port in the source.
        ("vanspod", "http://127.0.0.1:53111/oauth/callback", "openid student key", "http://127.0.0.1:53111"),
        ("vans-classroom-extension", EXTENSION_CALLBACK, "openid student key", "vscode:"),
    ]:
        response = _open_page(h, _authorize_params(client_id=client_id, redirect_uri=redirect_uri, scope=scope))
        assert _form_action(response) == {"'self'", "https://accounts.google.com", source}


def test_page_without_google_allows_only_itself_and_the_callback(h):
    response = _open_page(h, _authorize_params())

    assert _form_action(response) == {"'self'", "https://agent.example"}


def test_teacher_page_offers_google_only(h):
    response = _open_page(
        h,
        _authorize_params(client_id="club-booking-admin", redirect_uri=BOOKING_CALLBACK, scope="openid teacher"),
    )

    assert response.status_code == 200
    assert "以 Google 帳號登入" in response.text
    assert 'name="nickname"' not in response.text
    assert 'name="invite_code"' not in response.text



@pytest.mark.parametrize(
    "params",
    [
        _authorize_params(),
        _authorize_params(client_id="club-booking-admin", redirect_uri=BOOKING_CALLBACK, scope="openid teacher"),
    ],
    ids=["student key", "teacher"],
)
def test_page_wordmark_is_the_portals_pixel_v(h, params):
    """The Authorization Page carries the Portal nav's wordmark: the pixel V with its magenta node, then CRouter."""
    response = _open_page(h, params)

    assert '<span class="sr-only">V</span><svg class="wordmark-v"' in response.text
    assert 'fill="#ff3d9a"' in response.text
    assert "</svg>CRouter</p>" in response.text

# The Authorization Page sends a person with no Router Sign-in to the Sign-in Page (ADR 0113)


def test_a_student_request_with_no_sign_in_goes_to_the_sign_in_page(h):
    response = h.client.get("/oauth/authorize", params=_authorize_params())

    assert response.status_code == 303
    assert response.headers["location"] == SIGN_IN
    assert "vcr_oauth_pending" in response.cookies
    page = h.client.get(SIGN_IN)
    assert page.status_code == 200
    assert "「Agent Builder」" in page.text
    assert "Classroom API Key" in page.text
    assert page.text.index('name="invite_code"') < page.text.index('name="nickname"')
    assert page.text.index("以暱稱加入") < page.text.index("以 Google 帳號加入")
    assert f'action="{SIGN_IN}"' in page.text
    assert _pending_id(page)


def test_the_oauth_sign_in_page_does_not_read_expired(h):
    """Only the Portal's Sign-in Page says 「登入已過期」 (VC-265); the OAuth one does not change."""
    plain = _sign_in_page(h)

    expired = h.client.get(SIGN_IN, params={"expired": "1"})

    assert expired.status_code == 200
    assert "登入已過期" not in expired.text
    assert expired.text.replace(_pending_id(expired), "") == plain.text.replace(_pending_id(plain), "")


def test_a_fresh_nickname_sign_in_goes_straight_back_to_the_client(h):
    _, _, session = h.live_session()
    page = _sign_in_page(h)

    posted = _sign_in_post(h, page, method="nickname", invite_code=session["invite_code"], nickname="Ada")
    resumed = h.client.get(RESUME)

    assert posted.status_code == 303
    assert posted.headers["location"] == RESUME
    assert "vcr_portal_session" in posted.cookies
    assert resumed.status_code == 302, resumed.text
    assert resumed.headers["location"].startswith(AGENT_CALLBACK + "?")
    assert "vcr_oauth_pending" not in h.client.cookies
    body = _token(h, _query(resumed.headers["location"])["code"]).json()
    context = h.repo.verify_api_key_context(body["access_token"])
    assert context.session_id == session["id"]
    assert h.repo.authenticate_router_sign_in(h.client.cookies["vcr_portal_session"]).user_id == context.user_id


# Classroom scope: Nickname Redeem through the page, then the token


def test_nickname_redeem_issues_the_students_classroom_key(h):
    _, klass, session = h.live_session()

    code = _nickname_code(h, session["invite_code"].lower(), "Ada")
    assert "vcr_sk_" not in code
    response = _token(h, code)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"access_token", "token_type", "expires_in", "scope", "refresh_token"}
    assert body["token_type"] == "Bearer"
    assert body["scope"] == "student key"
    assert "vcr_sk_" not in body["refresh_token"]
    assert body["access_token"].startswith("vcr_sk_")
    second = _token(h, _nickname_code(h, session["invite_code"], "Ada")).json()
    assert body["access_token"] == second["access_token"]
    context = h.repo.verify_api_key_context(body["access_token"])
    assert context.session_id == session["id"] and context.class_id == klass["id"]
    expires_at = datetime.fromisoformat(str(session["expires_at"]).replace("Z", "+00:00"))
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    assert abs(body["expires_in"] - (expires_at - datetime.now(UTC)).total_seconds()) <= 2


def test_authorization_redirect_carries_state_and_issuer_and_no_key(h):
    _, _, session = h.live_session()

    response = _nickname_post(h, session["invite_code"], "Ada")

    location = response.headers["location"]
    assert location.startswith(AGENT_CALLBACK + "?")
    assert "vcr_sk_" not in location
    query = _query(location)
    assert set(query) == {"code", "state", "iss"}
    assert query["iss"] == PUBLIC_URL


def test_code_is_single_use(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])

    first = _token(h, code)
    again = _token(h, code)

    assert first.status_code == 200
    assert again.status_code == 400
    assert again.json()["error"] == "invalid_grant"


def test_code_expires_within_a_minute(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])
    h.clock_offset = timedelta(seconds=61)

    response = _token(h, code)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_pkce_verifier_mismatch_is_invalid_grant(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])
    other_verifier, _ = _pkce(b"w")

    response = _token(h, code, verifier=other_verifier)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_missing_verifier_is_invalid_request(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])

    response = _token(h, code, verifier="")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"


def test_wrong_redirect_uri_at_the_token_endpoint_is_invalid_grant(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])

    response = _token(h, code, redirect_uri="https://agent.example/other")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_tampered_code_is_invalid_grant(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])
    body, signature = code.split(".")
    payload = _b64json(body)
    payload["u"] = payload["u"] + 1
    forged = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode() + "." + signature

    response = _token(h, forged)

    assert response.json()["error"] == "invalid_grant"


def test_client_with_a_secret_must_authenticate(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])

    wrong = _token(h, code, auth=("agent-builder", "wrong"))
    missing = _token(h, code, auth=None, client_id="agent-builder")

    assert wrong.status_code == 401 and wrong.json()["error"] == "invalid_client"
    assert missing.status_code == 401 and missing.json()["error"] == "invalid_client"


def test_client_secret_post_is_accepted(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])

    response = _token(h, code, auth=None, client_id="agent-builder", client_secret=AGENT_SECRET)

    assert response.status_code == 200
    assert response.json()["access_token"].startswith("vcr_sk_")


def test_env_referenced_secret_authenticates_and_unset_env_refuses(h, monkeypatch):
    _, _, session = h.live_session()
    monkeypatch.delenv("TEST_OAUTH_ENV_CLIENT_SECRET", raising=False)
    unset = _token(h, _nickname_code(h, session["invite_code"], client_id="env-client"), auth=("env-client", ""))
    monkeypatch.setenv("TEST_OAUTH_ENV_CLIENT_SECRET", "from-env")

    accepted = _token(h, _nickname_code(h, session["invite_code"], client_id="env-client"), auth=("env-client", "from-env"))

    assert unset.status_code == 401
    assert accepted.status_code == 200


def test_a_code_for_one_client_cannot_be_redeemed_by_another(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])

    response = _token(h, code, auth=None, client_id="club-booking-admin")

    assert response.json()["error"] == "invalid_grant"


def test_unsupported_grant_type(h):
    response = h.client.post(
        "/oauth/token",
        data={"grant_type": "password", "username": "x", "password": "x"},
        auth=("agent-builder", AGENT_SECRET),
    )

    assert response.status_code == 400
    assert response.json()["error"] == "unsupported_grant_type"

def test_nickname_redeem_respects_the_session_seat_limit(h):
    _, _, session = h.live_session(seat_limit=1)
    _nickname_code(h, session["invite_code"], "Ada")

    full = _nickname_post(h, session["invite_code"], "Bob")
    rejoin = _nickname_post(h, session["invite_code"], "Ada")

    assert full.status_code == 400
    assert "location" not in full.headers
    assert "此課堂座位已滿" in full.text
    assert rejoin.status_code == 302


def test_sitting_not_started_shows_its_notice(h):
    starts = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    ends = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    _, _, session = h.live_session(session_at=starts, expires_at=ends)

    response = _nickname_post(h, session["invite_code"])

    assert response.status_code == 400
    assert "課堂尚未開始" in response.text


def test_ended_sitting_and_bad_invite_show_chinese_notices(h):
    _, klass, session = h.live_session()
    h.repo.update_class_session(
        klass["id"],
        session["id"],
        session_at=(datetime.now(UTC) - timedelta(hours=2)).isoformat(),
        expires_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
    )

    ended = _nickname_post(h, session["invite_code"])
    bad = _nickname_post(h, "NOPE1234")

    assert "這堂課已結束" in ended.text
    assert "邀請碼無效" in bad.text


def test_page_keeps_what_was_typed_after_a_refusal(h):
    response = _nickname_post(h, "NOPE1234", "Ada<script>")

    assert 'value="NOPE1234"' in response.text
    assert "Ada&lt;script&gt;" in response.text
    assert "<script>" not in response.text


def test_form_post_from_another_origin_is_refused(h):
    _, _, session = h.live_session()
    form = {**_authorize_params(), "invite_code": session["invite_code"], "nickname": "Ada", "method": "nickname"}

    response = h.client.post("/oauth/authorize", data=form, headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert "location" not in response.headers


# Classroom refresh token (ADR 0096): lives as long as the sitting, renews the same key.


def _refresh(h: "Harness", refresh_token: str, *, auth=("agent-builder", AGENT_SECRET), **extra):
    data = {"grant_type": "refresh_token", "refresh_token": refresh_token}
    data.update(extra)
    return h.client.post("/oauth/token", data=data, auth=auth)


def _classroom_tokens(h: "Harness") -> tuple[dict, dict, dict]:
    _, klass, session = h.live_session()
    response = _token(h, _nickname_code(h, session["invite_code"], "Ada"))
    assert response.status_code == 200, response.text
    return response.json(), klass, session


def test_refresh_token_renews_the_same_classroom_key(h):
    first, _, _ = _classroom_tokens(h)

    response = _refresh(h, first["refresh_token"])

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["access_token"] == first["access_token"]
    assert body["token_type"] == "Bearer"
    assert body["scope"] == "student key"
    assert abs(body["expires_in"] - first["expires_in"]) <= 2
    assert body["refresh_token"]


def test_refresh_token_stops_when_the_teacher_ends_the_sitting(h):
    tokens, klass, session = _classroom_tokens(h)
    h.repo.update_class_session(
        klass["id"],
        session["id"],
        session_at=(datetime.now(UTC) - timedelta(hours=2)).isoformat(),
        expires_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
    )

    response = _refresh(h, tokens["refresh_token"])

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_refresh_token_expires_with_the_sitting(h):
    tokens, _, _ = _classroom_tokens(h)
    h.clock_offset = timedelta(seconds=tokens["expires_in"] + 5)

    response = _refresh(h, tokens["refresh_token"])

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_refresh_token_belongs_to_the_client_it_was_issued_to(h):
    tokens, _, _ = _classroom_tokens(h)

    response = _refresh(h, tokens["refresh_token"], auth=None, client_id="club-booking-admin")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_refresh_needs_the_clients_secret(h):
    tokens, _, _ = _classroom_tokens(h)

    response = _refresh(h, tokens["refresh_token"], auth=("agent-builder", "wrong"))

    assert response.status_code == 401
    assert response.json()["error"] == "invalid_client"


@pytest.mark.parametrize("refresh_token", ["", "not-a-token", "eyJ9.c2ln", "eyJ9.é"])
def test_missing_or_forged_refresh_token_is_refused(h, refresh_token):
    response = _refresh(h, refresh_token)

    assert response.status_code == 400
    assert response.json()["error"] == ("invalid_request" if not refresh_token else "invalid_grant")


def test_an_authorization_code_is_not_a_refresh_token(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"])

    response = _refresh(h, code)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_refresh_token_with_a_changed_payload_is_refused(h):
    tokens, _, _ = _classroom_tokens(h)
    body, _, signature = tokens["refresh_token"].partition(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    payload["u"] += 1
    forged_body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=").decode()

    response = _refresh(h, f"{forged_body}.{signature}")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_refresh_token_stops_when_the_student_is_disabled(h):
    tokens, _, _ = _classroom_tokens(h)
    student_id = h.repo.verify_api_key_context(tokens["access_token"]).user_id
    h.repo.update_user(student_id, status="inactive")

    response = _refresh(h, tokens["refresh_token"])

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_refresh_stops_once_the_client_may_no_longer_ask_for_student_key(h):
    tokens, _, _ = _classroom_tokens(h)
    clients = h.settings.oauth.clients
    clients["agent-builder"] = replace(clients["agent-builder"], scopes=("openid", "teacher"))

    response = _refresh(h, tokens["refresh_token"])

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


# The Google path: the Sign-in Page hands off to Google login, which returns to the resume step


TEACHER_PARAMS = {"client_id": "club-booking-admin", "redirect_uri": BOOKING_CALLBACK, "scope": "openid teacher"}
MING = GoogleUserClaims(email="ming@gmail.com", name="王小明", google_sub="sub-ming")


def _choose_google(h: Harness, invite_code: str | None = None, **params):
    """Press the Google button on the Sign-in Page for this request.

    Without a configured Google (the development harness), the development login's
    Router Sign-in stands in for Google and the post returns to the resume step.
    """
    page = _sign_in_page(h, **params)
    form = {"method": "google"}
    if invite_code is not None:
        form["invite_code"] = invite_code
    return _sign_in_post(h, page, **form)


def _resume(h: Harness, **query):
    return h.client.get(RESUME, params=query)


def _google_callback(h: Harness, chosen, claims: GoogleUserClaims = MING, **query):
    """Pick ``claims`` at a fake Google and come back to the router's callback."""
    assert chosen.status_code == 303, chosen.text
    state = parse_qs(urlsplit(chosen.headers["location"]).query)["state"][0]
    with patch.object(GoogleOAuthService, "exchange_code", new=AsyncMock(return_value=claims)):
        return h.client.get("/auth/google/callback", params={"code": "fake", "state": state, **query})


def test_google_choice_goes_to_google_login_for_the_authorization_page(tmp_path):
    h = Harness(tmp_path, google=True)
    _, _, session = h.live_session()

    chosen = _choose_google(h, session["invite_code"])

    assert chosen.status_code == 303
    assert chosen.headers["location"].startswith("https://accounts.google.com/")
    assert "prompt=select_account" in chosen.headers["location"]
    assert session["invite_code"] not in chosen.headers["location"]
    # The return place is in the signed Google state, not in a cookie (ADR 0113).
    assert "oauth_client" not in chosen.cookies


def test_google_callback_failure_returns_to_the_sign_in_page_of_the_same_request(tmp_path):
    h = Harness(tmp_path, google=True)
    _, _, session = h.live_session()
    page = _sign_in_page(h)
    chosen = _sign_in_post(h, page, method="google", invite_code=session["invite_code"])
    state = parse_qs(urlsplit(chosen.headers["location"]).query)["state"][0]

    callback = h.client.get("/auth/google/callback", params={"error": "access_denied", "state": state})
    again = h.client.get(callback.headers["location"])

    assert callback.headers["location"] == SIGN_IN
    assert "vcr_portal_session" not in callback.cookies
    assert again.status_code == 400
    assert "Google 登入已取消" in again.text
    assert f'value="{session["invite_code"]}"' in again.text
    assert _pending_id(again) == _pending_id(page)
    # The notice is shown once.
    assert "Google 登入已取消" not in h.client.get(SIGN_IN).text


def test_a_notice_cookie_that_the_router_did_not_seal_is_ignored(tmp_path):
    h = Harness(tmp_path, google=True)
    _, _, session = h.live_session()
    page = _sign_in_page(h)
    chosen = _sign_in_post(h, page, method="google", invite_code=session["invite_code"])
    state = parse_qs(urlsplit(chosen.headers["location"]).query)["state"][0]
    sealed = h.client.get("/auth/google/callback", params={"error": "access_denied", "state": state}).cookies[
        "vcr_oauth_notice"
    ]
    forged = base64.urlsafe_b64encode(
        json.dumps({"n": "請到 evil.example 重新登入", "i": "EVIL"}, ensure_ascii=False).encode("utf-8")
    ).rstrip(b"=").decode("ascii")

    for value in (forged, sealed.split(".", 1)[0] + ".bad-signature"):
        h.client.cookies.delete("vcr_oauth_notice")
        h.client.cookies.set("vcr_oauth_notice", value, path="/oauth")
        again = h.client.get(SIGN_IN)

        assert again.status_code == 200
        assert "evil.example" not in again.text
        assert "Google 登入已取消" not in again.text
        assert 'value="EVIL"' not in again.text


def test_google_sign_in_from_the_authorization_page_sets_a_portal_session_cookie_that_ends_with_the_browser(
    tmp_path,
):
    h = Harness(tmp_path, google=True)
    _, _, session = h.live_session()

    callback = _google_callback(h, _choose_google(h, session["invite_code"]))

    assert callback.headers["location"] == RESUME
    session_cookies = [
        value
        for value in callback.headers.get_list("set-cookie")
        if "vcr_portal_session=" in value.split(";", 1)[0]
    ]
    assert len(session_cookies) == 1
    assert "max-age" not in session_cookies[0].lower()
    assert "expires" not in session_cookies[0].lower()
    assert _resume(h).status_code == 302


def test_google_classroom_redeem_issues_that_users_key(h):
    _, _, session = h.live_session()
    student = h.sign_in("ming@gmail.com", "王小明")

    chosen = _choose_google(h, session["invite_code"])
    resumed = _resume(h)

    assert chosen.headers["location"] == "/oauth/authorize/resume"
    assert resumed.status_code == 302
    assert "vcr_oauth_pending" not in h.client.cookies
    query = _query(resumed.headers["location"])
    assert query["state"] == "xyz-state"
    body = _token(h, query["code"]).json()
    context = h.repo.verify_api_key_context(body["access_token"])
    assert context.user_id == student["id"]
    assert context.session_id == session["id"]
    portal_redeem = h.client.post("/sessions/redeem", json={"invite_code": session["invite_code"]})
    assert portal_redeem.json()["api_key"] == body["access_token"]


def test_extension_google_join_shows_the_return_page_and_its_code_exchanges(h):
    _, _, session = h.live_session()
    student = h.sign_in("ming@gmail.com", "王小明")
    _choose_google(
        h, session["invite_code"],
        client_id="vans-classroom-extension", redirect_uri=EXTENSION_CALLBACK, scope="openid student key",
    )

    resumed = _resume(h)

    assert resumed.status_code == 200, resumed.text
    assert "location" not in resumed.headers
    assert "已加入課堂" in resumed.text
    assert "vcr_oauth_pending" not in h.client.cookies
    callback = _return_page_callback(resumed)
    assert callback.startswith(EXTENSION_CALLBACK + "?")
    query = _query(callback)
    assert query["state"] == "xyz-state"
    assert query["iss"] == PUBLIC_URL
    token = _student_token(h, query["code"], redirect_uri=EXTENSION_CALLBACK, client_id="vans-classroom-extension")
    assert token.status_code == 200, token.text
    assert h.repo.verify_api_key_context(token.json()["access_token"]).user_id == student["id"]
    claims = _verify_rs256(token.json()["id_token"], h.client.get("/oauth/jwks").json())
    assert claims["aud"] == "vans-classroom-extension"


def test_google_and_nickname_with_the_same_name_are_different_students(h):
    _, _, session = h.live_session()
    h.sign_in("ada@gmail.com", "Ada")
    _choose_google(h, session["invite_code"])
    google_key = _token(h, _query(_resume(h).headers["location"])["code"]).json()["access_token"]

    nickname_key = _token(h, _nickname_code(h, session["invite_code"], "Ada")).json()["access_token"]

    assert google_key != nickname_key
    assert (
        h.repo.verify_api_key_context(google_key).user_id
        != h.repo.verify_api_key_context(nickname_key).user_id
    )


def test_google_redeem_respects_the_session_seat_limit(h):
    _, _, session = h.live_session(seat_limit=1)
    _nickname_code(h, session["invite_code"], "Ada")
    h.sign_in("ming@gmail.com", "王小明")

    chosen = _choose_google(h, session["invite_code"])

    assert chosen.status_code == 400
    assert "location" not in chosen.headers
    assert "此課堂座位已滿" in chosen.text


def test_student_mode_has_one_google_button_after_the_invite_code_block(h):
    """VC-249: the Invite Code block holds only the code, the nickname, and 以暱稱加入; Google comes after it."""
    page = _open_page(h, _authorize_params()).text

    assert page.count('value="google"') == 1
    assert "改用 Google 帳號加入" not in page
    assert re.search(r'<button[^>]*value="google"[^>]*formnovalidate[^>]*>以 Google 帳號加入</button>', page)
    reminder = page.index("暱稱和 Google 帳號是兩位不同的學生")
    assert page.index('value="nickname"') < page.index('value="google"') < reminder


def test_google_choice_needs_the_invite_code_first(h):
    response = _choose_google(h, "")

    assert response.status_code == 400
    assert "請先輸入邀請碼，再用 Google 帳號加入。" in response.text
    assert "location" not in response.headers


def test_development_google_without_a_sign_in_asks_again(h):
    _, _, session = h.live_session()

    response = _choose_google(h, session["invite_code"])

    assert response.status_code == 401
    assert "Google 登入沒有完成" in response.text


def test_development_google_serves_only_a_loopback_request(tmp_path):
    # 開發登入（只限 loopback）: a request to a public host name gets no stand-in for Google.
    h = Harness(tmp_path, base_url="http://router.example")
    _, _, session = h.live_session()
    h.sign_in("ming@gmail.com", "王小明")

    page = _sign_in_page(h)
    chosen = _sign_in_post(h, page, method="google", invite_code=session["invite_code"])

    assert 'value="google"' not in page.text
    assert chosen.status_code == 503
    assert "Google 登入尚未設定" in chosen.text
    assert "vcr_oauth_signed_in" not in chosen.cookies


def test_resume_without_a_pending_request_is_refused(h):
    h.sign_in("ming@gmail.com", "王小明")

    response = _resume(h)

    assert response.status_code == 400
    assert "location" not in response.headers


# Teacher scope: Google only, teachers and admins only, an ID token and no key


def _teacher_code(h: Harness) -> str:
    _choose_google(h, **TEACHER_PARAMS)
    resumed = _resume(h)
    assert resumed.status_code == 302, resumed.text
    assert resumed.headers["location"].startswith(BOOKING_CALLBACK + "?")
    return _query(resumed.headers["location"])["code"]


def _teacher_token(h: Harness, code: str, **extra):
    return _token(h, code, redirect_uri=BOOKING_CALLBACK, auth=None, client_id="club-booking-admin", **extra)


def test_teacher_signs_in_and_gets_a_signed_id_token(h):
    teacher = h.sign_in("lin@school.edu", "林老師")

    response = _teacher_token(h, _teacher_code(h))

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"id_token", "token_type", "expires_in", "scope"}
    assert body["scope"] == "openid teacher"
    assert body["token_type"] == "Bearer"
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert claims["iss"] == PUBLIC_URL
    assert claims["aud"] == "club-booking-admin"
    assert claims["sub"] == str(teacher["id"])
    assert claims["name"] == "林老師"
    assert claims["exp"] - claims["iat"] == body["expires_in"]
    assert claims["exp"] > datetime.now(UTC).timestamp()
    assert "vcr_sk_" not in response.text


def test_admin_may_sign_in_with_the_teacher_scope(h):
    admin = h.sign_in("admin@gmail.com", "Admin")

    response = _teacher_token(h, _teacher_code(h))

    claims = _verify_rs256(response.json()["id_token"], h.client.get("/oauth/jwks").json())
    assert claims["sub"] == str(admin["id"])


def test_teacher_scope_refuses_a_student_with_a_clear_page(h):
    h.sign_in("ming@gmail.com", "王小明")
    _choose_google(h, **TEACHER_PARAMS)

    response = _resume(h)

    assert response.status_code == 403
    assert "location" not in response.headers
    assert "此登入僅限教師" in response.text
    assert "王小明" in response.text
    assert "error=access_denied" in response.text


def test_teacher_scope_carries_the_oidc_nonce(h):
    h.sign_in("lin@school.edu", "林老師")
    _choose_google(h, **TEACHER_PARAMS, nonce="n-123")
    code = _query(_resume(h).headers["location"])["code"]

    claims = _b64json(_teacher_token(h, code).json()["id_token"].split(".")[1])

    assert claims["nonce"] == "n-123"


def test_teacher_scope_has_no_nickname_path(h):
    form = {**_authorize_params(**TEACHER_PARAMS), "method": "nickname", "invite_code": "X", "nickname": "Ada"}

    response = h.client.post("/oauth/authorize", data=form)

    assert response.status_code == 400
    assert "location" not in response.headers


# Student ID Token (ADR 0100): `openid student key` adds an ID token to the classroom answer.

STUDENT_REDIRECT = "http://127.0.0.1:53111/oauth/callback"
STUDENT_PARAMS = {"client_id": "vanspod", "redirect_uri": STUDENT_REDIRECT, "scope": "openid student key"}
STUDENT_CLAIMS = {
    "iss", "aud", "sub", "iat", "exp", "name",
    "class_id", "class_name", "class_session_id", "session_name", "login_method", "sid",
}


def _student_token(h: Harness, code: str, *, redirect_uri=STUDENT_REDIRECT, client_id="vanspod", **extra):
    return _token(h, code, redirect_uri=redirect_uri, auth=None, client_id=client_id, **extra)


def _sitting_expiry(session: dict) -> int:
    expires_at = datetime.fromisoformat(str(session["expires_at"]).replace("Z", "+00:00"))
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return int(expires_at.timestamp())


def test_openid_student_key_by_nickname_adds_a_student_id_token(h):
    _, klass, session = h.live_session()

    code = _nickname_code(h, session["invite_code"], "Ada", **STUDENT_PARAMS)
    response = _student_token(h, code)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"access_token", "token_type", "expires_in", "scope", "refresh_token", "id_token"}
    assert body["scope"] == "openid student key"
    assert body["access_token"].startswith("vcr_sk_")
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert set(claims) == STUDENT_CLAIMS
    student_id = h.repo.verify_api_key_context(body["access_token"]).user_id
    assert claims["iss"] == PUBLIC_URL
    assert claims["aud"] == "vanspod"
    assert claims["sub"] == str(student_id)
    assert claims["name"] == "Ada"
    assert claims["class_id"] == klass["id"]
    assert claims["class_name"] == "Demo"
    assert claims["class_session_id"] == session["id"]
    assert claims["session_name"] == "Week 1"
    assert claims["login_method"] == "nickname"
    assert claims["exp"] == _sitting_expiry(session)
    assert abs(claims["iat"] - datetime.now(UTC).timestamp()) <= 5
    assert session["invite_code"] not in json.dumps(claims)
    assert "vcr_sk_" not in json.dumps(claims)
    assert "@" not in json.dumps(claims)


def test_openid_student_key_by_google_names_the_google_login_and_no_email(h):
    _, klass, session = h.live_session()
    student = h.sign_in("ming@gmail.com", "王小明")

    _choose_google(h, session["invite_code"], **STUDENT_PARAMS)
    resumed = _resume(h)
    assert resumed.status_code == 302, resumed.text
    assert resumed.headers["location"].startswith(STUDENT_REDIRECT + "?")
    response = _student_token(h, _query(resumed.headers["location"])["code"])

    assert response.status_code == 200, response.text
    body = response.json()
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert set(claims) == STUDENT_CLAIMS
    assert claims["sub"] == str(student["id"])
    assert claims["name"] == "王小明"
    assert claims["login_method"] == "google"
    assert claims["class_id"] == klass["id"]
    assert claims["class_session_id"] == session["id"]
    assert "ming@gmail.com" not in json.dumps(claims)
    assert "gmail" not in body["id_token"]


def test_openid_student_key_carries_the_oidc_nonce(h):
    _, _, session = h.live_session()

    code = _nickname_code(h, session["invite_code"], "Ada", **STUDENT_PARAMS, nonce="n-456")
    claims = _verify_rs256(_student_token(h, code).json()["id_token"], h.client.get("/oauth/jwks").json())

    assert claims["nonce"] == "n-456"
    assert set(claims) == STUDENT_CLAIMS | {"nonce"}


def test_openid_student_key_by_google_carries_the_oidc_nonce(h):
    _, _, session = h.live_session()
    h.sign_in("ming@gmail.com", "王小明")
    _choose_google(h, session["invite_code"], **STUDENT_PARAMS, nonce="n-789")
    code = _query(_resume(h).headers["location"])["code"]

    claims = _b64json(_student_token(h, code).json()["id_token"].split(".")[1])

    assert claims["nonce"] == "n-789"


def test_openid_student_key_page_is_the_student_key_page(h):
    student_key = _open_page(h, _authorize_params())
    student = _open_page(h, _authorize_params(**STUDENT_PARAMS))

    assert student.status_code == 200, student.text
    assert 'name="invite_code"' in student.text and 'name="invite_code"' in student_key.text
    assert 'name="nickname"' in student.text and 'name="nickname"' in student_key.text


def test_refresh_of_openid_student_key_returns_a_new_student_id_token(h):
    _, _, session = h.live_session()
    first = _student_token(h, _nickname_code(h, session["invite_code"], "Ada", **STUDENT_PARAMS)).json()
    h.clock_offset = timedelta(seconds=30)

    response = _refresh(h, first["refresh_token"], auth=None, client_id="vanspod")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"access_token", "token_type", "expires_in", "scope", "refresh_token", "id_token"}
    assert body["access_token"] == first["access_token"]
    assert body["scope"] == "openid student key"
    assert body["id_token"] != first["id_token"]
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert set(claims) == STUDENT_CLAIMS
    assert claims["login_method"] == "nickname"
    assert claims["name"] == "Ada"
    assert claims["exp"] == _sitting_expiry(session)


def test_refresh_of_openid_student_key_does_not_repeat_the_nonce(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"], "Ada", **STUDENT_PARAMS, nonce="n-456")
    first = _student_token(h, code).json()

    body = _refresh(h, first["refresh_token"], auth=None, client_id="vanspod").json()

    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert set(claims) == STUDENT_CLAIMS


def test_refresh_of_openid_student_key_stops_once_the_client_may_no_longer_ask_for_openid(h):
    _, _, session = h.live_session()
    first = _student_token(h, _nickname_code(h, session["invite_code"], "Ada", **STUDENT_PARAMS)).json()
    clients = h.settings.oauth.clients
    clients["vanspod"] = replace(clients["vanspod"], scopes=("student", "key"))

    response = _refresh(h, first["refresh_token"], auth=None, client_id="vanspod")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert "access_token" not in response.json()


def test_refresh_of_student_key_has_no_id_token(h):
    first, _, _ = _classroom_tokens(h)

    body = _refresh(h, first["refresh_token"]).json()

    assert set(body) == {"access_token", "token_type", "expires_in", "scope", "refresh_token"}
    assert body["scope"] == "student key"


def test_old_extension_join_endpoints_are_gone(h):
    _, _, session = h.live_session()

    complete = h.client.get("/auth/extension/complete?token=anything")
    redeem = h.client.post(
        "/extension/sessions/redeem",
        json={"handoff_token": "anything", "invite_code": session["invite_code"]},
    )
    nickname = h.client.post(
        "/extension/sessions/nickname-redeem",
        json={"invite_code": session["invite_code"], "nickname": "Ada"},
    )

    assert complete.status_code == 404
    assert redeem.status_code == 404
    assert nickname.status_code == 404


EXTENSION_PARAMS = {"client_id": "vans-classroom-extension", "redirect_uri": EXTENSION_CALLBACK, "scope": "openid student key"}


def _return_page_callback(response) -> str:
    """The callback a browser opens from the Return Page: the button and the auto-open must agree."""
    button = re.search(r'<a class="button primary" href="([^"]*)"', response.text)
    auto_open = re.search(r"window\.location\.href = (\"[^\"]*\");", response.text)
    assert button and auto_open, response.text
    assert html.unescape(button.group(1)) == json.loads(auto_open.group(1))
    return json.loads(auto_open.group(1))


def test_extension_nickname_join_shows_the_return_page_not_a_redirect(h):
    _, _, session = h.live_session()

    response = _nickname_post(h, session["invite_code"], "Ada", **EXTENSION_PARAMS)

    assert response.status_code == 200, response.text
    assert "location" not in response.headers
    assert "已加入課堂" in response.text
    assert "正在開啟 VS Code。若沒有自動開啟，請按下方按鈕。" in response.text
    assert "開啟 VS Code</a>" in response.text
    assert "完成後可以關閉這個分頁。" in response.text
    callback = _return_page_callback(response)
    assert callback.startswith(EXTENSION_CALLBACK + "?")
    query = _query(callback)
    assert query["state"] == "xyz-state"
    assert query["iss"] == PUBLIC_URL
    assert query["code"]


def test_return_page_is_not_cached_or_framed(h):
    _, _, session = h.live_session()

    response = _nickname_post(h, session["invite_code"], "Ada", **EXTENSION_PARAMS)

    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["referrer-policy"] == "same-origin"


def test_return_page_shows_no_code_to_copy_or_who_joined(h):
    _, _, session = h.live_session()

    response = _nickname_post(h, session["invite_code"], "Ada Lovelace", **EXTENSION_PARAMS)
    page_text = re.sub(r"<script>.*?</script>|href=\"[^\"]*\"", "", response.text, flags=re.S)

    assert "Ada Lovelace" not in page_text
    assert "Demo" not in page_text
    assert session["invite_code"] not in page_text
    assert _query(_return_page_callback(response))["code"] not in page_text


@pytest.mark.parametrize(
    "params",
    [{}, STUDENT_PARAMS, {"client_id": "vanspod", "redirect_uri": VANSPOD_CALLBACK, "scope": "openid student key"}],
    ids=["agent-builder-https", "vanspod-loopback-port", "vanspod-loopback"],
)
def test_web_callbacks_keep_the_direct_redirect(h, params):
    _, _, session = h.live_session()

    response = _nickname_post(h, session["invite_code"], "Ada", **params)

    assert response.status_code == 302
    assert "已加入課堂" not in response.text


def _post_changed_request(h: "Harness", **params):
    """A confirmation page's post whose request fields were changed after the page."""
    return h.client.post("/oauth/authorize", data={**_authorize_params(**params), "method": "continue"})


def test_extension_request_refused_after_the_post_shows_the_error_return_page(h):
    response = _post_changed_request(h, code_challenge_method="plain", **EXTENSION_PARAMS)

    assert response.status_code == 200, response.text
    assert "location" not in response.headers
    assert "無法完成加入，請回到 VS Code 查看原因" in response.text
    assert "開啟 VS Code</a>" in response.text
    assert "已加入課堂" not in response.text
    assert "完成後可以關閉這個分頁" not in response.text
    callback = _return_page_callback(response)
    assert callback.startswith(EXTENSION_CALLBACK + "?")
    query = _query(callback)
    assert query["error"] == "invalid_request"
    assert query["state"] == "xyz-state"
    assert query["iss"] == PUBLIC_URL
    assert "code" not in query


def test_error_return_page_is_not_cached_or_framed(h):
    response = _post_changed_request(h, code_challenge_method="plain", **EXTENSION_PARAMS)

    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_web_callback_refused_after_the_post_keeps_the_error_redirect(h):
    response = _post_changed_request(h, code_challenge_method="plain")

    assert response.status_code == 302
    assert _query(response.headers["location"])["error"] == "invalid_request"
    assert "無法完成加入" not in response.text


def test_extension_request_refused_on_the_first_get_shows_the_error_return_page(h):
    response = h.client.get("/oauth/authorize", params=_authorize_params(code_challenge_method="plain", **EXTENSION_PARAMS))

    assert response.status_code == 200, response.text
    assert "location" not in response.headers
    assert "無法完成加入，請回到 VS Code 查看原因" in response.text
    query = _query(_return_page_callback(response))
    assert query["error"] == "invalid_request"
    assert query["state"] == "xyz-state"
    assert "code" not in query


def test_web_callback_refused_on_the_first_get_keeps_the_error_redirect(h):
    response = h.client.get("/oauth/authorize", params=_authorize_params(code_challenge_method="plain"))

    assert response.status_code == 302
    assert _query(response.headers["location"])["error"] == "invalid_request"


def test_extension_public_client_uses_its_vscode_callback_without_a_secret(h):
    _, _, session = h.live_session()

    code = _query(_return_page_callback(_nickname_post(h, session["invite_code"], "Ada", **EXTENSION_PARAMS)))["code"]
    response = _student_token(h, code, redirect_uri=EXTENSION_CALLBACK, client_id="vans-classroom-extension")

    assert response.status_code == 200, response.text
    claims = _verify_rs256(response.json()["id_token"], h.client.get("/oauth/jwks").json())
    assert claims["aud"] == "vans-classroom-extension"


def test_public_client_with_a_wrong_pkce_verifier_is_refused(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"], "Ada", **STUDENT_PARAMS)

    response = _student_token(h, code, verifier=_pkce(b"w")[0])

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert "access_token" not in response.json()


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://127.0.0.1:8123/oauth/callback",
        "http://127.0.0.1:65535/oauth/callback",
        "http://localhost:3000/oauth/callback",
    ],
)
def test_loopback_redirect_uri_may_use_any_port(h, redirect_uri):
    _, _, session = h.live_session()

    code = _nickname_code(h, session["invite_code"], "Ada", **{**STUDENT_PARAMS, "redirect_uri": redirect_uri})
    response = _student_token(h, code, redirect_uri=redirect_uri)

    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://127.0.0.1:8123/oauth/other",
        "http://127.0.0.1:8123/oauth/callback?x=1",
        "https://127.0.0.1:8123/oauth/callback",
        "http://127.0.0.2:8123/oauth/callback",
        "http://evil@127.0.0.1:8123/oauth/callback",
        "http://127.0.0.1:notaport/oauth/callback",
    ],
)
def test_loopback_redirect_uri_must_match_except_the_port(h, redirect_uri):
    response = h.client.get("/oauth/authorize", params=_authorize_params(**{**STUDENT_PARAMS, "redirect_uri": redirect_uri}))

    assert response.status_code == 400
    assert "location" not in response.headers


@pytest.mark.parametrize(
    "redirect_uri",
    ["https://agent.example:8443/oauth/callback", "https://agent.example:443/oauth/callback"],
)
def test_non_loopback_redirect_uri_with_another_port_is_refused(h, redirect_uri):
    response = h.client.get("/oauth/authorize", params=_authorize_params(redirect_uri=redirect_uri))

    assert response.status_code == 400
    assert "location" not in response.headers


def test_token_redirect_uri_must_be_the_requested_one_port_included(h):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"], "Ada", **STUDENT_PARAMS)

    response = _student_token(h, code, redirect_uri="http://127.0.0.1:53112/oauth/callback")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


# Registered Clients (ADR 0106): Dynamic Client Registration with the registration in the client_id.

VSCODE_LOOPBACK = "http://127.0.0.1:33418/"
DEVICE_CODE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
VSCODE_PORTLESS_LOOPBACK = "http://127.0.0.1/"
VSCODE_LOOPBACK_OTHER_PORT = "http://127.0.0.1:50123/"
# The registration that VS Code desktop sends (microsoft/vscode src/vs/base/common/oauth.ts, VC-136).
VSCODE_REGISTRATION = {
    "client_name": "Visual Studio Code",
    "client_uri": "https://code.visualstudio.com",
    "grant_types": ["authorization_code", "refresh_token", DEVICE_CODE_GRANT],
    "response_types": ["code"],
    "redirect_uris": [VSCODE_INSIDERS_CALLBACK, VSCODE_WEB_CALLBACK, VSCODE_PORTLESS_LOOPBACK, VSCODE_LOOPBACK],
    "token_endpoint_auth_method": "none",
    "application_type": "native",
    "scope": "student key",
}


def _register(h: "Harness", **metadata):
    body = {"client_name": "Visual Studio Code", "redirect_uris": [VSCODE_LOOPBACK, VSCODE_WEB_CALLBACK]}
    body.update(metadata)
    return h.client.post("/oauth/register", json={k: v for k, v in body.items() if v is not None})


def _registered_client_id(h: "Harness", **metadata) -> str:
    response = _register(h, **metadata)
    assert response.status_code == 201, response.text
    return response.json()["client_id"]


@pytest.mark.parametrize("path", ["/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"])
def test_discovery_names_the_registration_endpoint(h, path):
    assert h.client.get(path).json()["registration_endpoint"] == f"{PUBLIC_URL}/oauth/register"


def test_registration_answers_201_with_a_public_student_key_client(h):
    before = int(datetime.now(UTC).timestamp())

    response = _register(h)

    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["client_id"].startswith("rc_")
    assert before <= body["client_id_issued_at"] <= int(datetime.now(UTC).timestamp())
    assert body["client_name"] == "Visual Studio Code"
    assert body["redirect_uris"] == [VSCODE_LOOPBACK, VSCODE_WEB_CALLBACK]
    assert body["scope"] == "student key"
    assert body["token_endpoint_auth_method"] == "none"
    assert body["grant_types"] == ["authorization_code", "refresh_token"]
    assert body["response_types"] == ["code"]
    assert not {"client_secret", "registration_access_token", "registration_client_uri"} & set(body)


def test_registration_without_a_name_answers_without_client_name(h):
    body = _register(h, client_name=None).json()

    assert "client_name" not in body
    assert body["client_id"].startswith("rc_")


@pytest.mark.parametrize(
    "redirect_uris",
    [
        ["http://localhost/callback"],
        ["http://127.0.0.1:8123/oauth/callback"],
        [VSCODE_WEB_CALLBACK],
    ],
)
def test_registration_accepts_loopback_and_the_configured_list(h, redirect_uris):
    response = _register(h, redirect_uris=redirect_uris)

    assert response.status_code == 201, response.text
    assert response.json()["redirect_uris"] == redirect_uris


@pytest.mark.parametrize(
    "redirect_uris",
    [
        ["https://evil.example/callback"],
        ["https://vscode.dev/redirect/other"],
        ["https://vscode.dev/redirect?x=1"],
        ["https://127.0.0.1:8123/callback"],
        ["http://127.0.0.2/callback"],
        ["http://evil@127.0.0.1/callback"],
        ["http://127.0.0.1:notaport/callback"],
        ["http://127.0.0.1/callback#frag"],
        ["vscode://vans-coding.vans-classroom-install/oauth/callback"],
        [VSCODE_LOOPBACK, "https://evil.example/callback"],
        [VSCODE_LOOPBACK, 5],
        "http://127.0.0.1/callback",
        [],
        None,
    ],
)
def test_registration_refuses_other_redirect_uris(h, redirect_uris):
    response = _register(h, redirect_uris=redirect_uris)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"
    assert response.json()["error_description"]


@pytest.mark.parametrize("content", [b"not json", b"[]", b'"x"'])
def test_registration_needs_a_json_object(h, content):
    response = h.client.post("/oauth/register", content=content, headers={"Content-Type": "application/json"})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_client_metadata"


def _assert_invalid_client_metadata(response):
    assert response.status_code == 400
    assert set(response.json()) == {"error", "error_description"}
    assert response.json()["error"] == "invalid_client_metadata"
    assert response.json()["error_description"]


@pytest.mark.parametrize("scope", ["teacher", "openid classroom", "classroom openid", "", 5])
def test_registration_refuses_a_scope_other_than_student_key(h, scope):
    _assert_invalid_client_metadata(_register(h, scope=scope))


@pytest.mark.parametrize("method", [None, "none"])
def test_registration_without_an_auth_method_or_with_none_is_a_public_client(h, method):
    response = _register(h, token_endpoint_auth_method=method)

    assert response.status_code == 201, response.text
    assert response.json()["token_endpoint_auth_method"] == "none"
    assert "client_secret" not in response.json()


@pytest.mark.parametrize("method", ["client_secret_basic", "client_secret_post", "private_key_jwt", ""])
def test_registration_refuses_an_auth_method_other_than_none(h, method):
    _assert_invalid_client_metadata(_register(h, token_endpoint_auth_method=method))


@pytest.mark.parametrize(
    ("grant_types", "response_types"),
    [
        (["authorization_code"], ["code"]),
        (["authorization_code", "refresh_token"], None),
        (None, ["code"]),
        (["authorization_code", "implicit", DEVICE_CODE_GRANT], ["code", "id_token"]),
    ],
)
def test_registration_ignores_grant_and_response_types_that_the_router_does_not_support(
    h, grant_types, response_types
):
    response = _register(h, grant_types=grant_types, response_types=response_types)

    assert response.status_code == 201, response.text
    assert response.json()["grant_types"] == ["authorization_code", "refresh_token"]
    assert response.json()["response_types"] == ["code"]


@pytest.mark.parametrize(
    "grant_types",
    [
        [],
        ["refresh_token"],
        ["client_credentials"],
        [DEVICE_CODE_GRANT],
        "authorization_code",
        [5],
        ["authorization_code", 5],
    ],
)
def test_registration_refuses_grant_types_without_authorization_code(h, grant_types):
    _assert_invalid_client_metadata(_register(h, grant_types=grant_types))


@pytest.mark.parametrize("response_types", [[], ["token"], ["code id_token"], "code", [None], ["code", None]])
def test_registration_refuses_response_types_without_code(h, response_types):
    _assert_invalid_client_metadata(_register(h, response_types=response_types))


def test_registration_accepts_a_client_name_of_64_characters(h):
    response = _register(h, client_name="程" * 64)

    assert response.status_code == 201, response.text
    assert response.json()["client_name"] == "程" * 64


@pytest.mark.parametrize("client_name", ["x" * 65, "程" * 65, 5], ids=["ascii-65", "cjk-65", "not-a-string"])
def test_registration_refuses_a_client_name_longer_than_64_characters(h, client_name):
    _assert_invalid_client_metadata(_register(h, client_name=client_name))


def test_registration_accepts_5_redirect_uris(h):
    uris = [f"http://127.0.0.1:{port}/" for port in range(33410, 33415)]

    response = _register(h, redirect_uris=uris)

    assert response.status_code == 201, response.text
    assert response.json()["redirect_uris"] == uris


def test_registration_refuses_more_than_5_redirect_uris(h):
    response = _register(h, redirect_uris=[f"http://127.0.0.1:{port}/" for port in range(33410, 33416)])

    assert response.status_code == 400
    assert set(response.json()) == {"error", "error_description"}
    assert response.json()["error"] == "invalid_redirect_uri"


def test_registration_ignores_other_fields(h):
    extra = {
        "logo_uri": "https://example.com/logo.png",
        "client_uri": "https://example.com/",
        "software_id": "vscode-mcp-software-id",
        "software_version": "1.99.0",
        "contacts": ["someone@example.com"],
    }

    response = _register(h, **extra)

    assert response.status_code == 201, response.text
    body = response.json()
    assert not set(extra) & set(body)
    payload = body["client_id"].removeprefix("rc_").partition(".")[0]
    decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode("utf-8")
    assert not any(value in decoded for value in ("example.com", "vscode-mcp-software-id", "1.99.0"))


def _registered_params(client_id: str, redirect_uri: str = VSCODE_LOOPBACK, **extra) -> dict:
    return {"client_id": client_id, "redirect_uri": redirect_uri, "scope": "student key", **extra}


def test_registered_client_gets_the_students_classroom_key_and_refreshes_it(h):
    _, _, session = h.live_session()
    client_id = _registered_client_id(h)

    code = _nickname_code(h, session["invite_code"], "Ada", **_registered_params(client_id))
    response = _token(h, code, redirect_uri=VSCODE_LOOPBACK, auth=None, client_id=client_id)

    assert response.status_code == 200, response.text
    first = response.json()
    assert first["access_token"].startswith("vcr_sk_")
    assert first["scope"] == "student key"
    assert "id_token" not in first
    # The same key that a second redeem by the same student returns.
    again = _token(h, _nickname_code(h, session["invite_code"], "Ada"))
    assert again.json()["access_token"] == first["access_token"]

    refreshed = _refresh(h, first["refresh_token"], auth=None, client_id=client_id)

    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["access_token"] == first["access_token"]


@pytest.mark.parametrize(
    "redirect_uri",
    [*VSCODE_REGISTRATION["redirect_uris"], VSCODE_LOOPBACK_OTHER_PORT],
)
def test_vscode_desktop_registration_signs_in_and_refreshes(h, redirect_uri):
    _, _, session = h.live_session()
    response = h.client.post("/oauth/register", json=VSCODE_REGISTRATION)
    assert response.status_code == 201, response.text
    assert response.json()["redirect_uris"] == VSCODE_REGISTRATION["redirect_uris"]
    # The router ignores the device_code grant (VC-135).
    assert response.json()["grant_types"] == ["authorization_code", "refresh_token"]
    client_id = response.json()["client_id"]

    code = _nickname_code(h, session["invite_code"], "Ada", **_registered_params(client_id, redirect_uri))
    tokens = _token(h, code, redirect_uri=redirect_uri, auth=None, client_id=client_id)

    assert tokens.status_code == 200, tokens.text
    assert tokens.json()["scope"] == "student key"
    refreshed = _refresh(h, tokens.json()["refresh_token"], auth=None, client_id=client_id)
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["access_token"] == tokens.json()["access_token"]


def test_registered_client_needs_pkce_at_the_token_endpoint(h):
    _, _, session = h.live_session()
    client_id = _registered_client_id(h)
    code = _nickname_code(h, session["invite_code"], "Ada", **_registered_params(client_id))

    response = _token(h, code, verifier=_pkce(b"w")[0], redirect_uri=VSCODE_LOOPBACK, auth=None, client_id=client_id)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_registered_clients_refresh_token_belongs_to_that_client(h):
    _, _, session = h.live_session()
    client_id = _registered_client_id(h)
    other_id = _registered_client_id(h, client_name="Other")
    code = _nickname_code(h, session["invite_code"], "Ada", **_registered_params(client_id))
    tokens = _token(h, code, redirect_uri=VSCODE_LOOPBACK, auth=None, client_id=client_id).json()

    response = _refresh(h, tokens["refresh_token"], auth=None, client_id=other_id)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


@pytest.mark.parametrize("redirect_uri", ["http://127.0.0.1:50123/", "http://127.0.0.1:1/"])
def test_registered_loopback_redirect_uri_may_use_another_port(h, redirect_uri):
    _, _, session = h.live_session()
    client_id = _registered_client_id(h)

    code = _nickname_code(h, session["invite_code"], "Ada", **_registered_params(client_id, redirect_uri))
    response = _token(h, code, redirect_uri=redirect_uri, auth=None, client_id=client_id)

    assert response.status_code == 200, response.text


def test_registered_client_may_use_its_vscode_web_redirect(h):
    _, _, session = h.live_session()
    client_id = _registered_client_id(h)

    response = _nickname_post(h, session["invite_code"], "Ada", **_registered_params(client_id, VSCODE_WEB_CALLBACK))

    assert response.status_code == 302
    assert response.headers["location"].startswith(VSCODE_WEB_CALLBACK + "?")


def _tamper(client_id: str) -> str:
    """Swap every list in the signed registration for an attacker's redirect URI, and keep the signature."""
    body, _, signature = client_id.removeprefix("rc_").partition(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    payload = {k: (["https://evil.example/callback"] if isinstance(v, list) else v) for k, v in payload.items()}
    forged = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"rc_{forged}.{signature}"


def test_changed_registered_client_id_is_refused_on_the_page(h):
    client_id = _tamper(_registered_client_id(h))

    response = h.client.get(
        "/oauth/authorize", params=_authorize_params(**_registered_params(client_id, "https://evil.example/callback"))
    )

    assert response.status_code == 400
    assert "location" not in response.headers
    assert "無法完成授權" in response.text


@pytest.mark.parametrize("client_id", ["rc_", "rc_nonsense", "rc_e30.c2ln", "rc_e30.é", "rc_é.é"])
def test_forged_registered_client_id_is_refused_on_the_page(h, client_id):
    response = h.client.get("/oauth/authorize", params=_authorize_params(**_registered_params(client_id)))

    assert response.status_code == 400
    assert "location" not in response.headers


def test_client_id_signed_with_another_secret_is_refused(h, tmp_path):
    (tmp_path / "other").mkdir()
    other = Harness(tmp_path / "other", session_secret="another-session-secret")
    client_id = _registered_client_id(other)

    response = h.client.get("/oauth/authorize", params=_authorize_params(**_registered_params(client_id)))

    assert response.status_code == 400
    assert "location" not in response.headers


@pytest.mark.parametrize("client_id", ["rc_e30.c2ln", "rc_e30.é"])
def test_forged_registered_client_is_unknown_at_the_token_endpoint(h, client_id):
    response = _token(h, "code", redirect_uri=VSCODE_LOOPBACK, auth=None, client_id=client_id)

    assert response.status_code == 401
    assert response.json()["error"] == "invalid_client"


@pytest.mark.parametrize(
    "redirect_uri",
    ["https://evil.example/callback", "http://127.0.0.1:8123/other", "http://localhost:33418/"],
)
def test_redirect_uri_outside_the_registration_is_refused_on_the_page(h, redirect_uri):
    client_id = _registered_client_id(h, redirect_uris=[VSCODE_LOOPBACK])

    response = h.client.get("/oauth/authorize", params=_authorize_params(**_registered_params(client_id, redirect_uri)))

    assert response.status_code == 400
    assert "location" not in response.headers


@pytest.mark.parametrize("scope", ["openid classroom", "openid teacher", "openid"])
def test_registered_client_may_not_ask_for_openid(h, scope):
    client_id = _registered_client_id(h)

    response = h.client.get("/oauth/authorize", params=_authorize_params(**_registered_params(client_id, scope=scope)))

    assert response.status_code == 302
    assert _query(response.headers["location"])["error"] == "invalid_scope"


# The Authorization Page does not trust a Registered Client's name (ADR 0106).

REGISTERED_NOTE = "這個程式是自己登記的，VCRouter 沒有確認它的名字。"


def _page_text(response) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", response.text))


def test_registered_client_page_says_the_name_is_not_checked_and_runs_on_this_computer(h):
    client_id = _registered_client_id(h)

    response = _open_page(h, _authorize_params(**_registered_params(client_id)))

    assert response.status_code == 200
    text = _page_text(response)
    assert "「Visual Studio Code」" in text
    assert REGISTERED_NOTE in text
    assert "在這台電腦上執行" in text
    assert "VS Code 網頁版" not in text


@pytest.mark.parametrize("redirect_uri", [VSCODE_WEB_CALLBACK, VSCODE_INSIDERS_CALLBACK])
def test_registered_client_page_says_it_runs_in_vscode_for_the_web(h, redirect_uri):
    client_id = _registered_client_id(h, redirect_uris=[VSCODE_WEB_CALLBACK, VSCODE_INSIDERS_CALLBACK])

    response = _open_page(h, _authorize_params(**_registered_params(client_id, redirect_uri)))

    text = _page_text(response)
    assert REGISTERED_NOTE in text
    assert "VS Code 網頁版" in text
    assert "在這台電腦上執行" not in text


def test_registered_client_with_a_configured_clients_name_still_gets_the_note(h):
    client_id = _registered_client_id(h, client_name="VansPod")

    text = _page_text(_open_page(h, _authorize_params(**_registered_params(client_id))))

    assert "「VansPod」" in text
    assert REGISTERED_NOTE in text


def test_registered_client_without_a_name_is_an_unnamed_program(h):
    client_id = _registered_client_id(h, client_name=None)

    response = _open_page(h, _authorize_params(**_registered_params(client_id)))

    text = _page_text(response)
    assert "「未命名的程式」" in text
    assert REGISTERED_NOTE in text
    assert f"「{client_id}」" not in text


def test_unnamed_registered_client_keeps_its_name_rule_on_the_refusal_page(h):
    h.live_session()
    client_id = _registered_client_id(h, client_name=None)

    response = _nickname_post(h, "WRONG-CODE", "Ada", **_registered_params(client_id))

    text = _page_text(response)
    assert "「未命名的程式」" in text
    assert REGISTERED_NOTE in text
    assert f"「{client_id}」" not in text


def test_registered_client_name_is_html_escaped(h):
    client_id = _registered_client_id(h, client_name='<script>alert("x")</script>')

    response = _open_page(h, _authorize_params(**_registered_params(client_id)))

    assert "<script>alert" not in response.text
    assert "&lt;script&gt;alert" in response.text


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"client_id": "vanspod", "redirect_uri": VANSPOD_CALLBACK, "scope": "openid student key"},
        {"client_id": "env-client"},
    ],
)
def test_configured_client_page_has_no_registered_note(h, params):
    text = _page_text(_open_page(h, _authorize_params(**params)))

    assert "自己登記" not in text
    assert "未命名的程式" not in text


def test_configured_client_without_a_name_still_shows_its_client_id(h):
    text = _page_text(_open_page(h, _authorize_params(client_id="env-client")))

    assert "「env-client」" in text


# Confirmation for an existing Router Sign-in (ADR 0113): every OAuth Client confirms.

OLD_SIGN_IN_COOKIE = "vcr_classroom_sign_in"
NOT_ME = "不是我"
OTHER_INVITE = "用其他邀請碼"


def _set_cookie_header(response, name: str) -> str | None:
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(f"{name}="):
            return header
    return None


def _deletes_cookie(response, name: str) -> bool:
    header = (_set_cookie_header(response, name) or "").lower()
    return "max-age=0" in header or "expires=thu, 01 jan 1970" in header


def _signed_in(h: "Harness") -> bool:
    """The browser's Router Sign-in still opens the Portal."""
    return h.client.get("/auth/me").status_code == 200


def _continue(h: "Harness", session_id, **params):
    form = {**_authorize_params(**params), "method": "continue", "class_session_id": str(session_id)}
    return h.client.post("/oauth/authorize", data=form)


def _not_me(h: "Harness", **params):
    return h.client.post("/oauth/authorize", data={**_authorize_params(**params), "method": "not_me"})


def _other_invite(h: "Harness", **params):
    """「用其他邀請碼」 on the confirmation page, then the Sign-in Page that it opens."""
    response = h.client.post("/oauth/authorize", data={**_authorize_params(**params), "method": "other_invite"})
    assert _goes_to_sign_in(response), response.text
    return h.client.get(SIGN_IN)


def test_a_sign_in_writes_no_classroom_sign_in_cookie(h):
    _, _, session = h.live_session()

    response = _nickname_post(h, session["invite_code"], "Ada")

    assert response.status_code == 302
    assert _set_cookie_header(response, OLD_SIGN_IN_COOKIE) is None
    assert h.client.cookies.get(OLD_SIGN_IN_COOKIE) is None


def test_second_client_shows_the_confirmation_page_instead_of_the_invite_code(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")

    response = h.client.get("/oauth/authorize", params=_authorize_params(**STUDENT_PARAMS))

    assert response.status_code == 200
    assert response.headers["x-frame-options"] == "DENY"
    text = _page_text(response)
    assert 'name="invite_code"' not in response.text
    assert "以 Ada 繼續（Demo・Week 1）" in text
    assert "「VansPod」" in text
    assert OTHER_INVITE in text
    assert NOT_ME in text
    assert "未經驗證" not in text


def test_continue_gives_the_same_classroom_key_without_a_new_seat(h):
    _, klass, session = h.live_session(seat_limit=1)
    first = _token(h, _nickname_code(h, session["invite_code"], "Ada")).json()

    response = _continue(h, session["id"], **STUDENT_PARAMS)

    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith(STUDENT_REDIRECT + "?")
    assert "vcr_sk_" not in location
    query = _query(location)
    assert set(query) == {"code", "state", "iss"}
    body = _student_token(h, query["code"]).json()
    assert body["access_token"] == first["access_token"]
    assert len(h.repo.list_session_redemptions(klass["id"])) == 1


def test_openid_student_key_continue_names_the_join_method(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")

    code = _query(_continue(h, session["id"], **STUDENT_PARAMS).headers["location"])["code"]
    body = _student_token(h, code).json()

    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert claims["login_method"] == "nickname"
    assert claims["name"] == "Ada"
    assert claims["class_session_id"] == session["id"]


def test_continue_gives_an_id_token_that_names_the_current_router_sign_in(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")
    sign_in_id = h.repo.authenticate_router_sign_in(h.client.cookies.get("vcr_portal_session")).sign_in_id

    code = _query(_continue(h, session["id"], **STUDENT_PARAMS).headers["location"])["code"]
    body = _student_token(h, code).json()

    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert claims["sid"] == sign_in_id


def test_two_sittings_show_two_buttons_and_each_gives_its_own_key(h):
    teacher, klass, week1 = h.live_session()
    week2 = h.repo.create_class_session(klass["id"], teacher["id"], "Week 2")
    key1 = _token(h, _nickname_code(h, week1["invite_code"], "Ada")).json()["access_token"]
    key2 = _token(h, _nickname_code(h, week2["invite_code"], "Ada")).json()["access_token"]

    text = _page_text(h.client.get("/oauth/authorize", params=_authorize_params()))
    picked = _token(h, _query(_continue(h, week2["id"]).headers["location"])["code"]).json()

    assert "以 Ada 繼續（Demo・Week 1）" in text
    assert "以 Ada 繼續（Demo・Week 2）" in text
    assert picked["access_token"] == key2 != key1


def test_a_seat_taken_on_the_portal_is_offered_on_the_authorization_page(h):
    _, _, session = h.live_session()
    h.sign_in("ming@gmail.com", "王小明")
    assert h.client.post("/sessions/redeem", json={"invite_code": session["invite_code"]}).status_code == 200

    page = h.client.get("/oauth/authorize", params=_authorize_params())

    assert "以 王小明 繼續（Demo・Week 1）" in _page_text(page)
    assert 'name="invite_code"' not in page.text


def test_a_signed_in_person_with_no_sitting_still_confirms(h):
    h.sign_in("ming@gmail.com", "王小明")

    page = h.client.get("/oauth/authorize", params=_authorize_params())

    assert page.status_code == 200
    text = _page_text(page)
    assert "王小明" in text
    assert "繼續（" not in text
    assert OTHER_INVITE in text
    assert NOT_ME in text


# 「不是我」 is a Sign-out (ADR 0113, ADR 0114).


def test_not_me_ends_the_router_sign_in_and_opens_the_sign_in_page(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")

    response = _not_me(h)

    assert _goes_to_sign_in(response)
    assert "accounts.google.com" not in response.headers["location"]
    assert _deletes_cookie(response, "vcr_portal_session")
    assert not _signed_in(h)
    assert 'name="invite_code"' in h.client.get(SIGN_IN).text
    assert _goes_to_sign_in(h.client.get("/oauth/authorize", params=_authorize_params()))
    assert _goes_to_sign_in(_continue(h, session["id"]))


def test_not_me_revokes_the_sign_in_even_if_its_token_comes_back(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")
    token = h.client.cookies.get("vcr_portal_session")

    _not_me(h)
    h.client.cookies.set("vcr_portal_session", token)

    assert not _signed_in(h)
    assert _goes_to_sign_in(h.client.get("/oauth/authorize", params=_authorize_params()))


def test_after_not_me_the_next_student_goes_straight_back_to_the_client(h):
    _, _, session = h.live_session()
    ada = _token(h, _nickname_code(h, session["invite_code"], "Ada")).json()["access_token"]
    _not_me(h)

    page = h.client.get(SIGN_IN)
    resumed = _finish(h, _sign_in_post(h, page, method="nickname", invite_code=session["invite_code"], nickname="Bob"))

    assert resumed.status_code == 302, resumed.text
    bob = _token(h, _query(resumed.headers["location"])["code"]).json()["access_token"]
    assert bob != ada
    assert h.repo.verify_api_key_context(bob).name == "Bob"


@pytest.mark.parametrize("action", ["continue", "not_me", "other_invite"])
def test_confirmation_buttons_from_another_origin_are_refused(h, action):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")
    form = {**_authorize_params(), "method": action, "class_session_id": str(session["id"])}

    response = h.client.post("/oauth/authorize", data=form, headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert "location" not in response.headers
    assert _signed_in(h)


def test_continue_with_a_sitting_with_no_student_standing_is_refused(h):
    teacher, klass, week1 = h.live_session()
    week2 = h.repo.create_class_session(klass["id"], teacher["id"], "Week 2")
    _nickname_code(h, week1["invite_code"], "Ada")

    for session_id in (week2["id"], "x", ""):
        response = _continue(h, session_id)
        assert response.status_code == 400
        assert "location" not in response.headers
        assert "找不到這堂課" in _page_text(response)


def test_registered_client_name_is_marked_unverified_on_the_confirmation_page(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")
    client_id = _registered_client_id(h)

    response = h.client.get("/oauth/authorize", params=_authorize_params(**_registered_params(client_id)))

    text = _page_text(response)
    assert "以 Ada 繼續（Demo・Week 1）" in text
    assert "「Visual Studio Code」（未經驗證的名稱）" in text
    assert REGISTERED_NOTE in text


# The student Standing (ADR 0113): each use applies the Key Check rule to the seat.


def _end_early(h: "Harness", klass: dict, session: dict) -> None:
    h.repo.update_class_session(klass["id"], session["id"], status="ended")


def _end_class(h: "Harness", klass: dict, session: dict) -> None:
    h.repo.set_class_status(klass["id"], "ended")


@pytest.mark.parametrize("invalidate", [_end_early, _end_class])
def test_an_ended_sitting_is_not_offered_and_cannot_continue(h, invalidate):
    _, klass, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")
    invalidate(h, klass, session)

    page = h.client.get("/oauth/authorize", params=_authorize_params())
    continued = _continue(h, session["id"])

    assert page.status_code == 200
    assert "以 Ada 繼續" not in _page_text(page)
    assert continued.status_code == 400
    assert "location" not in continued.headers


def test_a_disabled_student_has_no_sign_in_and_cannot_continue(h):
    _, klass, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")
    h.repo.update_user(h.repo.list_session_redemptions(klass["id"])[0]["user_id"], status="inactive")

    assert _goes_to_sign_in(h.client.get("/oauth/authorize", params=_authorize_params()))
    assert _goes_to_sign_in(_continue(h, session["id"]))


def test_a_sitting_stops_being_offered_after_the_class_end_date(h):
    teacher = h.repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = h.repo.create_class(teacher["id"], "Demo", (datetime.now(UTC) + timedelta(hours=1)).isoformat())
    session = h.repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    _nickname_code(h, session["invite_code"], "Ada")
    h.clock_offset = timedelta(minutes=90)

    response = h.client.get("/oauth/authorize", params=_authorize_params())

    assert response.status_code == 200
    assert "以 Ada 繼續" not in _page_text(response)


def test_a_sitting_that_has_not_started_is_not_offered_until_it_starts(h):
    _, klass, session = h.live_session()
    key = _token(h, _nickname_code(h, session["invite_code"], "Ada")).json()["access_token"]
    starts = datetime.now(UTC) + timedelta(minutes=30)
    h.repo.update_class_session(
        klass["id"], session["id"], session_at=starts.isoformat(), expires_at=(starts + timedelta(hours=2)).isoformat()
    )

    hidden = h.client.get("/oauth/authorize", params=_authorize_params())
    refused = _continue(h, session["id"])
    h.clock_offset = timedelta(minutes=40)
    shown = h.client.get("/oauth/authorize", params=_authorize_params())
    again = _token(h, _query(_continue(h, session["id"]).headers["location"])["code"]).json()

    assert "以 Ada 繼續" not in _page_text(hidden)
    assert refused.status_code == 400
    assert "以 Ada 繼續（Demo・Week 1）" in _page_text(shown)
    assert again["access_token"] == key


def test_only_the_sitting_that_ended_is_hidden(h):
    teacher, klass, week1 = h.live_session()
    week2 = h.repo.create_class_session(klass["id"], teacher["id"], "Week 2")
    _nickname_code(h, week1["invite_code"], "Ada")
    _nickname_code(h, week2["invite_code"], "Ada")
    _end_early(h, klass, week1)

    response = h.client.get("/oauth/authorize", params=_authorize_params())

    text = _page_text(response)
    assert "以 Ada 繼續（Demo・Week 2）" in text
    assert "Week 1" not in text


def test_a_second_student_in_the_same_browser_replaces_the_first(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")
    bob = _token(h, _nickname_code(h, session["invite_code"], "Bob")).json()

    text = _page_text(h.client.get("/oauth/authorize", params=_authorize_params()))
    picked = _token(h, _query(_continue(h, session["id"]).headers["location"])["code"]).json()

    assert "以 Bob 繼續（Demo・Week 1）" in text
    assert "以 Ada" not in text, text
    assert picked["access_token"] == bob["access_token"]


def _last_used_at(h: "Harness", api_key: str) -> str | None:
    with h.repo._connect() as conn:
        row = conn.execute(
            "SELECT last_used_at FROM api_keys WHERE key_hash = ?", (hashlib.sha256(api_key.encode()).hexdigest(),)
        ).fetchone()
    return row["last_used_at"]


def test_viewing_the_confirmation_page_does_not_record_a_use_of_the_key(h):
    _, _, session = h.live_session()
    key = _token(h, _nickname_code(h, session["invite_code"], "Ada")).json()["access_token"]
    before = _last_used_at(h, key)
    h.clock_offset = timedelta(minutes=5)

    response = h.client.get("/oauth/authorize", params=_authorize_params())

    assert "以 Ada 繼續（Demo・Week 1）" in _page_text(response)
    assert _last_used_at(h, key) == before


# 「用其他邀請碼」 (ADR 0113): the Sign-in Page for the same request, with the current Router Sign-in.


def test_other_invite_code_opens_the_sign_in_page_for_the_same_request(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")

    page = _other_invite(h, **STUDENT_PARAMS)

    text = _page_text(page)
    assert 'name="invite_code"' in page.text
    assert "「VansPod」" in text
    assert "以 Ada 加入" in text
    assert _signed_in(h)


def test_a_signed_in_google_user_takes_a_new_seat_without_google(tmp_path):
    h = Harness(tmp_path, google=True)
    teacher, klass, week1 = h.live_session()
    week2 = h.repo.create_class_session(klass["id"], teacher["id"], "Week 2")
    ming = h.sign_in("ming@gmail.com", "王小明")
    h.repo.redeem_invite(week1["invite_code"], ming["id"])

    page = _other_invite(h, **STUDENT_PARAMS)
    posted = _sign_in_post(h, page, method="current", invite_code=week2["invite_code"])
    resumed = _finish(h, posted)

    assert posted.headers["location"] == RESUME
    assert resumed.status_code == 302, resumed.text
    body = _student_token(h, _query(resumed.headers["location"])["code"]).json()
    context = h.repo.verify_api_key_context(body["access_token"])
    assert (context.user_id, context.session_id) == (ming["id"], week2["id"])
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert claims["login_method"] == "google"


def test_a_nickname_student_takes_a_seat_in_the_own_class_without_the_nickname(h):
    teacher, klass, week1 = h.live_session()
    week2 = h.repo.create_class_session(klass["id"], teacher["id"], "Week 2")
    ada = h.repo.verify_api_key_context(
        _token(h, _nickname_code(h, week1["invite_code"], "Ada")).json()["access_token"]
    ).user_id
    sign_in = h.client.cookies.get("vcr_portal_session")

    page = _other_invite(h)
    resumed = _finish(h, _sign_in_post(h, page, method="current", invite_code=week2["invite_code"]))

    assert resumed.status_code == 302, resumed.text
    context = h.repo.verify_api_key_context(_token(h, _query(resumed.headers["location"])["code"]).json()["access_token"])
    assert (context.user_id, context.session_id) == (ada, week2["id"])
    assert h.client.cookies.get("vcr_portal_session") == sign_in


def test_a_nickname_student_with_another_class_types_a_nickname_and_becomes_another_user(h):
    _, _, week1 = h.live_session()
    other_teacher = h.repo.upsert_google_user("other@school.edu", "Other")
    other_class = h.repo.create_class(other_teacher["id"], "Other", None)
    other = h.repo.create_class_session(other_class["id"], other_teacher["id"], "Day 1")
    _nickname_code(h, week1["invite_code"], "Ada")
    old_token = h.client.cookies.get("vcr_portal_session")

    page = _other_invite(h)
    refused = _sign_in_post(h, page, method="current", invite_code=other["invite_code"])
    resumed = _finish(h, _sign_in_post(h, page, method="nickname", invite_code=other["invite_code"], nickname="Ada"))

    assert refused.status_code == 400
    assert "location" not in refused.headers
    assert "暱稱" in _page_text(refused)
    assert resumed.status_code == 302, resumed.text
    context = h.repo.verify_api_key_context(_token(h, _query(resumed.headers["location"])["code"]).json()["access_token"])
    assert context.session_id == other["id"]
    # The new user replaced the old Router Sign-in (switch_user).
    h.client.cookies.clear()
    h.client.cookies.set("vcr_portal_session", old_token)
    assert not _signed_in(h)


def test_the_current_sign_in_choice_needs_a_router_sign_in(h):
    _, _, session = h.live_session()
    page = _sign_in_page(h)

    response = _sign_in_post(h, page, method="current", invite_code=session["invite_code"])

    assert response.status_code == 401
    assert "location" not in response.headers


def test_the_teacher_confirmation_has_no_other_invite_code(h):
    h.sign_in("lin@school.edu", "林老師")

    response = h.client.post("/oauth/authorize", data={**_authorize_params(**TEACHER_PARAMS), "method": "other_invite"})

    assert response.status_code == 400
    assert "location" not in response.headers


# The old Classroom Sign-in cookie is never read, and each answer deletes it (ADR 0113).


def test_an_old_classroom_sign_in_cookie_is_not_read_and_is_deleted(h):
    _, _, session = h.live_session()
    h.client.cookies.set(OLD_SIGN_IN_COOKIE, "old-sealed-value")

    response = h.client.get("/oauth/authorize", params=_authorize_params())

    assert _goes_to_sign_in(response)
    assert _deletes_cookie(response, OLD_SIGN_IN_COOKIE)
    assert _goes_to_sign_in(_continue(h, session["id"]))


def test_https_old_classroom_sign_in_cookie_is_deleted_as_a_secure_host_cookie(tmp_path):
    h = Harness(tmp_path, public_url="https://router.example")
    h.client.cookies.set("__Host-vcr_classroom_sign_in", "old-sealed-value")

    response = h.client.get("/oauth/authorize", params=_authorize_params())

    deleted = _set_cookie_header(response, "__Host-vcr_classroom_sign_in")
    assert deleted is not None
    attributes = {part.strip().lower() for part in deleted.split(";")[1:]}
    assert {"secure", "path=/"} <= attributes


def test_portal_logout_deletes_the_old_classroom_sign_in_cookie(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")
    h.client.cookies.set(OLD_SIGN_IN_COOKIE, "old-sealed-value")

    response = h.client.post("/auth/logout")

    assert response.status_code == 200, response.text
    assert _deletes_cookie(response, OLD_SIGN_IN_COOKIE)
    assert _goes_to_sign_in(h.client.get("/oauth/authorize", params=_authorize_params()))


def test_portal_logout_from_another_origin_is_still_refused(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")

    response = h.client.post("/auth/logout", headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert _signed_in(h)


# Teacher (ADR 0113): `openid teacher` continues with a teacher or admin Standing.

TEACHER_NOT_ME = NOT_ME


def _teacher_page(h: "Harness", **extra):
    return h.client.get("/oauth/authorize", params=_authorize_params(**TEACHER_PARAMS, **extra))


def test_teacher_with_a_router_sign_in_sees_the_confirmation_page(h):
    h.sign_in("lin@school.edu", "林老師")

    response = _teacher_page(h)

    assert response.status_code == 200
    assert response.headers["x-frame-options"] == "DENY"
    text = _page_text(response)
    assert "以 林老師 繼續" in text
    assert "「社團預約板」" in text
    assert TEACHER_NOT_ME in text
    assert OTHER_INVITE not in text
    assert "以 Google 帳號登入" not in text


def _teacher_continue(h: "Harness", **extra):
    return h.client.post("/oauth/authorize", data={**_authorize_params(**TEACHER_PARAMS, **extra), "method": "continue"})


@pytest.mark.parametrize(("email", "name"), [("lin@school.edu", "林老師"), ("admin@gmail.com", "Admin")])
def test_teacher_continue_gets_the_signed_id_token_without_google(tmp_path, email, name):
    h = Harness(tmp_path, google=True)
    user = h.sign_in(email, name)
    assert f"以 {name} 繼續" in _page_text(_teacher_page(h, nonce="n-123"))

    response = _teacher_continue(h, nonce="n-123")

    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith(BOOKING_CALLBACK + "?")
    assert "accounts.google.com" not in location
    query = _query(location)
    assert query["state"] == "xyz-state"
    assert query["iss"] == PUBLIC_URL
    token = _teacher_token(h, query["code"])
    assert token.status_code == 200, token.text
    claims = _verify_rs256(token.json()["id_token"], h.client.get("/oauth/jwks").json())
    assert claims["sub"] == str(user["id"])
    assert claims["name"] == name
    assert claims["nonce"] == "n-123"
    assert "vcr_sk_" not in token.text


def test_teacher_token_needs_a_teacher_standing_from_the_role_table(tmp_path):
    """A teacher named only by the legacy users.role column gets no teacher ID token (ADR 0113)."""
    h = Harness(tmp_path, google=True)
    user = h.sign_in("lin@school.edu", "林老師")
    code = _query(_teacher_continue(h).headers["location"])["code"]
    h.repo.update_user(user["id"], role="teacher")
    with h.repo._connect() as conn:
        conn.execute("DELETE FROM user_roles WHERE user_id = ?", (user["id"],))

    response = _teacher_token(h, code)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert "id_token" not in response.json()


def test_teacher_not_me_ends_the_sign_in_and_finishes_as_the_new_teacher(tmp_path):
    h = Harness(tmp_path, google=True)
    h.sign_in("lin@school.edu", "林老師")
    old_token = h.client.cookies.get("vcr_portal_session")

    response = _not_me(h, **TEACHER_PARAMS)
    page = h.client.get(SIGN_IN)
    callback = _google_callback(
        h,
        _sign_in_post(h, page, method="google"),
        GoogleUserClaims(email="wang@school.edu", name="王老師", google_sub="sub-wang"),
    )
    resumed = _resume(h)

    assert _goes_to_sign_in(response)
    assert "accounts.google.com" not in response.headers["location"]
    assert "vcr_oauth_pending" in response.cookies
    assert "教師登入" in page.text
    assert callback.headers["location"] == RESUME
    claims = _b64json(_teacher_token(h, _query(resumed.headers["location"])["code"]).json()["id_token"].split(".")[1])
    assert claims["name"] == "王老師"
    assert claims["sub"] == str(h.repo.get_user_by_email("wang@school.edu")["id"])
    h.client.cookies.clear()
    h.client.cookies.set("vcr_portal_session", old_token)
    assert not _signed_in(h)


def test_teacher_router_sign_in_older_than_two_hours_gets_the_google_only_teacher_page(h):
    user = h.repo.upsert_google_user("lin@school.edu", "林老師")
    token, _ = h.repo.create_router_sign_in(
        user["id"], "Test browser", now=datetime.now(UTC) - timedelta(hours=2, seconds=1)
    )
    h.client.cookies.set("vcr_portal_session", token)

    response = _open_page(h, _authorize_params(**TEACHER_PARAMS))

    assert response.status_code == 200
    text = _page_text(response)
    assert "以 Google 帳號登入" in text
    assert "以 林老師 繼續" not in text
    assert TEACHER_NOT_ME not in text


def test_student_router_sign_in_keeps_the_google_only_teacher_page(h):
    h.sign_in("ming@gmail.com", "王小明")

    response = _open_page(h, _authorize_params(**TEACHER_PARAMS))

    text = _page_text(response)
    assert "以 Google 帳號登入" in text
    assert "王小明" not in text
    assert TEACHER_NOT_ME not in text


@pytest.mark.parametrize("email", [None, "ming@gmail.com"])
def test_teacher_continue_without_a_teachers_router_sign_in_opens_the_sign_in_page(h, email):
    if email:
        h.sign_in(email, "王小明")

    response = _teacher_continue(h)

    assert _goes_to_sign_in(response)
    assert "以 Google 帳號登入" in _page_text(h.client.get(SIGN_IN))


def test_a_student_request_never_offers_the_teachers_standing(h):
    h.sign_in("lin@school.edu", "林老師")

    for params in ({}, STUDENT_PARAMS):
        response = _open_page(h, _authorize_params(**params))
        text = _page_text(response)
        assert "以 林老師 繼續" not in text
        assert "繼續（" not in text
        assert OTHER_INVITE in text


def test_teacher_continue_from_another_origin_is_refused(h):
    h.sign_in("lin@school.edu", "林老師")
    form = {**_authorize_params(**TEACHER_PARAMS), "method": "continue"}

    response = h.client.post("/oauth/authorize", data=form, headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert "location" not in response.headers


def test_teacher_confirmation_never_shows_the_email(h):
    h.sign_in("lin@school.edu", "")

    response = _teacher_page(h)

    assert TEACHER_NOT_ME in _page_text(response)
    assert "lin@school.edu" not in response.text


# Google students continue with the Router Sign-in too (ADR 0113).


def test_google_student_continues_with_the_same_key_and_the_google_login_method(h):
    _, klass, session = h.live_session(seat_limit=1)
    student = h.sign_in("ming@gmail.com", "王小明")
    _choose_google(h, session["invite_code"], **STUDENT_PARAMS)
    first = _student_token(h, _query(_resume(h).headers["location"])["code"]).json()

    page = h.client.get("/oauth/authorize", params=_authorize_params())
    code = _query(_continue(h, session["id"], **STUDENT_PARAMS).headers["location"])["code"]
    body = _student_token(h, code).json()

    assert "以 王小明 繼續（Demo・Week 1）" in _page_text(page)
    assert 'name="invite_code"' not in page.text
    assert body["access_token"] == first["access_token"]
    assert len(h.repo.list_session_redemptions(klass["id"])) == 1
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert claims["login_method"] == "google"
    assert claims["sub"] == str(student["id"])


# Four scope tokens, one meaning each (ADR 0109).

ROAD_TEST_STUDENT = {"client_id": "road-test", "redirect_uri": ROAD_TEST_CALLBACK, "scope": "openid student"}


def _road_test_token(h: "Harness", code: str):
    return _token(h, code, redirect_uri=ROAD_TEST_CALLBACK, auth=None, client_id="road-test")


def test_openid_student_gives_only_a_student_id_token(h):
    _, klass, session = h.live_session()

    code = _nickname_code(h, session["invite_code"], "Ada", **ROAD_TEST_STUDENT)
    response = _road_test_token(h, code)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"id_token", "token_type", "expires_in", "scope"}
    assert body["scope"] == "openid student"
    assert body["token_type"] == "Bearer"
    assert abs(body["expires_in"] - (_sitting_expiry(session) - datetime.now(UTC).timestamp())) <= 5
    assert "vcr_sk_" not in response.text
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert set(claims) == STUDENT_CLAIMS
    assert claims["aud"] == "road-test"
    assert claims["name"] == "Ada"
    assert claims["class_id"] == klass["id"]
    assert claims["class_session_id"] == session["id"]
    assert claims["login_method"] == "nickname"
    assert claims["exp"] == _sitting_expiry(session)


CONTRACT_DIR = Path(__file__).resolve().parents[3] / "docs" / "contracts"


def _contract_example(path: str):
    return json.loads((CONTRACT_DIR / path).read_text(encoding="utf-8"))


def _shape(value):
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    return type(value).__name__


def test_openid_student_token_and_claims_match_the_contract_examples(h):
    _, _, session = h.live_session()

    claims_example = _contract_example("id-token/student-claims.json")
    # A Partner Service always sends a nonce (ADR 0110).
    code = _nickname_code(h, session["invite_code"], "07王小明", **ROAD_TEST_STUDENT, nonce=claims_example["nonce"])
    body = _road_test_token(h, code).json()
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())

    token_example = _contract_example("oauth-token/student-accepted.json")
    assert _shape(body) == _shape(token_example)
    assert (body["token_type"], body["scope"]) == (token_example["token_type"], token_example["scope"])
    assert _shape(claims) == _shape(claims_example)
    for name in ("aud", "name", "login_method", "nonce"):
        assert claims[name] == claims_example[name]
    assert abs(claims["exp"] - claims["iat"] - body["expires_in"]) <= 5


def test_openid_teacher_claims_match_the_contract_example(h):
    h.sign_in("lin@school.edu", "林老師")
    claims_example = _contract_example("id-token/teacher-claims.json")
    _choose_google(h, **TEACHER_PARAMS, nonce=claims_example["nonce"])
    resumed = _resume(h)
    assert resumed.status_code == 302, resumed.text

    body = _teacher_token(h, _query(resumed.headers["location"])["code"]).json()
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())

    assert _shape(claims) == _shape(claims_example)
    for name in ("aud", "name", "nonce"):
        assert claims[name] == claims_example[name]
    assert claims["exp"] - claims["iat"] == claims_example["exp"] - claims_example["iat"]


def test_openid_student_refuses_a_student_who_fails_the_key_check_rule(h):
    _, klass, session = h.live_session()
    code = _nickname_code(h, session["invite_code"], "Ada", **ROAD_TEST_STUDENT)
    student_id = _verify_rs256(
        _road_test_token(h, _nickname_code(h, session["invite_code"], "Ada", **ROAD_TEST_STUDENT)).json()["id_token"],
        h.client.get("/oauth/jwks").json(),
    )["sub"]
    h.repo.update_user(int(student_id), status="inactive")

    response = _road_test_token(h, code)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"
    assert "id_token" not in response.json()


EVERY_SCOPE = {"client_id": "every-scope", "redirect_uri": EVERY_SCOPE_CALLBACK}


def _every_scope_token(h: "Harness", scope: str):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"], "Ada", **EVERY_SCOPE, scope=scope)
    response = _token(h, code, redirect_uri=EVERY_SCOPE_CALLBACK, auth=None, client_id="every-scope")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("scope", "fields"),
    [
        ("openid student", {"id_token", "token_type", "expires_in", "scope"}),
        ("student key", {"access_token", "token_type", "expires_in", "scope", "refresh_token"}),
        ("key student", {"access_token", "token_type", "expires_in", "scope", "refresh_token"}),
        ("openid student key", {"access_token", "token_type", "expires_in", "scope", "refresh_token", "id_token"}),
    ],
)
def test_each_student_scope_gives_its_own_answer(h, scope, fields):
    body = _every_scope_token(h, scope)

    assert set(body) == fields
    assert set(body["scope"].split()) == set(scope.split())


def test_student_key_refreshes_as_student_key(h):
    first = _every_scope_token(h, "student key")

    response = _refresh(h, first["refresh_token"], auth=None, client_id="every-scope")

    assert response.status_code == 200, response.text
    assert response.json()["scope"] == "student key"
    assert response.json()["access_token"] == first["access_token"]
    assert "id_token" not in response.json()


def test_openid_student_key_refreshes_with_a_new_student_id_token(h):
    first = _every_scope_token(h, "openid student key")

    response = _refresh(h, first["refresh_token"], auth=None, client_id="every-scope")

    assert response.status_code == 200, response.text
    assert response.json()["scope"] == "openid student key"
    assert response.json()["id_token"]


@pytest.mark.parametrize(
    "scope",
    ["key", "openid key", "teacher key", "openid teacher key", "student teacher", "openid student teacher",
     "student", "teacher", "openid", "openid student classroom", "classroom key", "student email"],
)
def test_scope_outside_the_four_allowed_sets_is_invalid_scope(h, scope):
    response = h.client.get("/oauth/authorize", params=_authorize_params(**EVERY_SCOPE, scope=scope))

    assert response.status_code == 302
    assert _query(response.headers["location"])["error"] == "invalid_scope"


def test_a_website_never_gets_a_key_it_is_not_configured_for(h):
    response = h.client.get("/oauth/authorize", params=_authorize_params(**ROAD_TEST_STUDENT | {"scope": "openid student key"}))

    assert _query(response.headers["location"])["error"] == "invalid_scope"


def test_openid_student_page_says_it_checks_who_and_which_sitting_and_names_no_key(h):
    response = _open_page(h, _authorize_params(**ROAD_TEST_STUDENT))

    assert response.status_code == 200
    text = _page_text(response)
    assert "「路考網站」要確認你是哪一位學生、在哪一堂課。" in text
    assert "Classroom API Key" not in text
    assert 'name="invite_code"' in response.text and 'name="nickname"' in response.text


@pytest.mark.parametrize("scope", ["student key", "openid student key"])
def test_student_page_with_key_still_says_the_client_gets_the_key(h, scope):
    response = _open_page(h, _authorize_params(**EVERY_SCOPE, scope=scope))

    assert "要取得你在這堂課的 Classroom API Key" in _page_text(response)


def test_openid_student_continues_with_the_router_sign_in(h):
    _, _, session = h.live_session()
    joined = _nickname_post(h, session["invite_code"], "Ada", **ROAD_TEST_STUDENT)
    assert joined.status_code == 302, joined.text

    page = h.client.get("/oauth/authorize", params=_authorize_params(**ROAD_TEST_STUDENT))
    assert "以 Ada 繼續（Demo・Week 1）" in _page_text(page)
    assert "「路考網站」要確認你是哪一位學生、在哪一堂課。" in _page_text(page)
    continued = _continue(h, session["id"], **ROAD_TEST_STUDENT)
    assert continued.status_code == 303, continued.text
    response = _road_test_token(h, _query(continued.headers["location"])["code"])

    assert response.status_code == 200, response.text
    assert set(response.json()) == {"id_token", "token_type", "expires_in", "scope"}


@pytest.fixture
def submission(h):
    client = load_router_settings("config/router.prod.yaml").oauth.clients["island-submit"]
    h.settings.oauth.clients[client.client_id] = client
    return {"client_id": client.client_id, "redirect_uri": STUDENT_REDIRECT}


def test_island_submission_continues_a_website_sign_in_with_only_an_identity(h, submission):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada", **ROAD_TEST_STUDENT)
    params = dict(**submission, scope="openid student", nonce="one-submission")

    page = h.client.get("/oauth/authorize", params=_authorize_params(**params))
    assert "「凡思島交件」" in _page_text(page)
    assert "以 Ada 繼續" in _page_text(page)
    assert 'name="invite_code"' not in page.text
    continued = _continue(h, session["id"], **params)
    code = _query(continued.headers["location"])["code"]
    body = _student_token(h, code, **submission).json()

    assert set(body) == {"id_token", "token_type", "expires_in", "scope"}
    assert body["scope"] == "openid student"
    claims = _verify_rs256(body["id_token"], h.client.get("/oauth/jwks").json())
    assert set(claims) == STUDENT_CLAIMS | {"nonce"}
    assert claims["aud"] == "island-submit"
    assert claims["nonce"] == "one-submission"
    assert claims["name"] == "Ada"
    assert claims["class_session_id"] == session["id"]


def test_island_submission_after_not_me_identifies_the_new_student(h, submission):
    _, _, session = h.live_session()
    code = _nickname_code(h, session["invite_code"], "Ada", **ROAD_TEST_STUDENT)
    jwks = h.client.get("/oauth/jwks").json()
    ada = _verify_rs256(_road_test_token(h, code).json()["id_token"], jwks)

    assert _goes_to_sign_in(_not_me(h, **submission, scope="openid student"))
    page = h.client.get(SIGN_IN)
    resumed = _finish(h, _sign_in_post(h, page, method="nickname", invite_code=session["invite_code"], nickname="Bob"))
    code = _query(resumed.headers["location"])["code"]
    bob = _verify_rs256(_student_token(h, code, **submission).json()["id_token"], jwks)

    assert bob["name"] == "Bob"
    assert bob["sub"] != ada["sub"]
    assert bob["sid"] != ada["sid"]


@pytest.mark.parametrize("scope", ["key", "student key", "openid student key"])
def test_island_submission_cannot_request_a_key(h, submission, scope):
    response = h.client.get("/oauth/authorize", params=_authorize_params(**submission, scope=scope))

    query = _query(response.headers["location"])
    assert query["error"] == "invalid_scope"
    assert "code" not in query


def test_openid_student_never_takes_the_teachers_standing(h):
    h.sign_in("lin@school.edu", "林老師")

    response = _open_page(h, _authorize_params(**ROAD_TEST_STUDENT))

    assert "以 林老師 繼續" not in _page_text(response)
    assert "繼續（" not in _page_text(response)


# The old names are gone (ADR 0109, Rollout step 4, VC-199).

@pytest.mark.parametrize(
    "params",
    [
        {"scope": "classroom"},
        STUDENT_PARAMS | {"scope": "openid classroom"},
        {"client_id": "road-test", "redirect_uri": ROAD_TEST_CALLBACK, "scope": "classroom"},
    ],
    ids=["classroom", "openid classroom", "road-test classroom"],
)
def test_an_old_scope_name_is_invalid_scope(h, params):
    response = h.client.get("/oauth/authorize", params=_authorize_params(**params))

    assert response.status_code == 302, response.text
    assert _query(response.headers["location"])["error"] == "invalid_scope"


def _old_refresh_token(h: "Harness", client_id: str, student_id: int, session: dict, **extra) -> str:
    """A refresh token as the router issued it before ADR 0109."""
    payload = {"c": client_id, "u": student_id, "k": session["id"], "e": _sitting_expiry(session), **extra}
    return seal(derive_key("test-session-secret", b"vcr-oauth-classroom-refresh"), payload)


@pytest.mark.parametrize(
    ("client_id", "extra", "auth"),
    [
        ("agent-builder", {}, {}),
        ("vanspod", {"s": "openid classroom", "m": "nickname"}, {"auth": None, "client_id": "vanspod"}),
    ],
    ids=["no scope", "openid classroom"],
)
def test_an_old_refresh_token_is_invalid_grant(h, client_id, extra, auth):
    tokens, _, session = _classroom_tokens(h)
    student_id = h.repo.verify_api_key_context(tokens["access_token"]).user_id

    response = _refresh(h, _old_refresh_token(h, client_id, student_id, session, **extra), **auth)

    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_grant"


# Registered Clients ask for `student key` (ADR 0109).


def test_registration_gives_student_key(h):
    assert _register(h).json()["scope"] == "student key"


@pytest.mark.parametrize("scope", ["student key", "key student"])
def test_registration_accepts_student_key(h, scope):
    response = _register(h, scope=scope)

    assert response.status_code == 201, response.text
    assert response.json()["scope"] == "student key"


@pytest.mark.parametrize("scope", ["openid student", "openid student key", "student", "key", "classroom"])
def test_registration_refuses_any_other_scope(h, scope):
    _assert_invalid_client_metadata(_register(h, scope=scope))


@pytest.mark.parametrize("scope", [None, ""], ids=["no scope", "empty scope"])
def test_registered_client_without_scope_gets_student_key(h, scope):
    _, _, session = h.live_session()
    client_id = _registered_client_id(h)

    code = _nickname_code(h, session["invite_code"], "Ada", **_registered_params(client_id, scope=scope))
    body = _token(h, code, redirect_uri=VSCODE_LOOPBACK, auth=None, client_id=client_id).json()

    assert body["scope"] == "student key"
    assert body["access_token"].startswith("vcr_sk_")


@pytest.mark.parametrize(
    ("client_id", "redirect_uri"),
    [("road-test", ROAD_TEST_CALLBACK), ("agent-builder", AGENT_CALLBACK)],
    ids=["road-test", "agent-builder"],
)
@pytest.mark.parametrize("scope", [None, ""], ids=["no scope", "empty scope"])
def test_configured_client_without_scope_is_invalid_scope(h, client_id, redirect_uri, scope):
    # The router does not fill in a scope for a Configured Client (ADR 0109).
    params = _authorize_params(client_id=client_id, redirect_uri=redirect_uri, scope=scope)

    response = h.client.get("/oauth/authorize", params=params)

    assert response.status_code == 302, response.text
    query = _query(response.headers["location"])
    assert query["error"] == "invalid_scope"
    assert query["error_description"] == "scope is required for this client"
    assert query["state"] == "xyz-state"


@pytest.mark.parametrize("scope", ["openid student", "openid student key", "openid teacher"])
def test_registered_client_may_ask_only_for_student_key(h, scope):
    client_id = _registered_client_id(h)

    response = h.client.get("/oauth/authorize", params=_authorize_params(**_registered_params(client_id, scope=scope)))

    assert _query(response.headers["location"])["error"] == "invalid_scope"


def test_old_registered_client_id_that_holds_classroom_still_works(h):
    _, _, session = h.live_session()
    payload = {"r": [VSCODE_LOOPBACK], "s": "classroom", "i": int(datetime.now(UTC).timestamp()), "n": "VS Code"}
    client_id = "rc_" + seal(derive_key("test-session-secret", b"vcr-oauth-registered-client"), payload)

    code = _nickname_code(h, session["invite_code"], "Ada", **_registered_params(client_id, scope="student key"))
    body = _token(h, code, redirect_uri=VSCODE_LOOPBACK, auth=None, client_id=client_id).json()

    assert body["scope"] == "student key"
    assert body["access_token"].startswith("vcr_sk_")


def test_a_configuration_that_still_lists_classroom_allows_no_new_scope(h):
    clients = h.settings.oauth.clients
    clients["agent-builder"] = replace(clients["agent-builder"], scopes=("classroom",))

    response = h.client.get("/oauth/authorize", params=_authorize_params(scope="student key"))

    assert _query(response.headers["location"])["error"] == "invalid_scope"


def test_openid_student_exchange_does_not_record_a_use_of_the_key(h):
    # The key stays in the router, so a website's sign-in is not a use of it (ADR 0109).
    _, _, session = h.live_session()
    _nickname_post(h, session["invite_code"], "Ada", **ROAD_TEST_STUDENT)
    key = _token(h, _nickname_code(h, session["invite_code"], "Ada", scope="student key")).json()["access_token"]
    student_id = h.repo.verify_api_key_context(key).user_id
    h.clock_offset = timedelta(minutes=5)
    continued = _continue(h, session["id"], **ROAD_TEST_STUDENT)
    before = _last_used_at(h, key)

    response = _road_test_token(h, _query(continued.headers["location"])["code"])

    assert response.status_code == 200, response.text
    assert _verify_rs256(response.json()["id_token"], h.client.get("/oauth/jwks").json())["sub"] == str(student_id)
    assert _last_used_at(h, key) == before


def test_student_key_refresh_records_a_use_of_the_key(h):
    # The client gets the key, so a refresh counts as a use of it, as a Key Check does.
    tokens, _, _ = _classroom_tokens(h)
    before = _last_used_at(h, tokens["access_token"])
    h.clock_offset = timedelta(minutes=5)

    response = _refresh(h, tokens["refresh_token"])

    assert response.json()["access_token"] == tokens["access_token"]
    assert _last_used_at(h, tokens["access_token"]) != before


# The Sign-in Page for an OAuth Client, and a fresh sign-in that goes straight back (ADR 0113, VC-232)

WANG = GoogleUserClaims(email="wang@school.edu", name="王老師", google_sub="sub-wang")


def test_a_refused_request_never_reaches_the_sign_in_page(h):
    unknown = h.client.get("/oauth/authorize", params=_authorize_params(client_id="nobody"))
    bad_scope = h.client.get("/oauth/authorize", params=_authorize_params(scope="openid teacher"))
    no_pkce = h.client.get("/oauth/authorize", params=_authorize_params(code_challenge=None))

    assert unknown.status_code == 400
    for response in (unknown, bad_scope, no_pkce):
        assert response.headers.get("location", "").split("?")[0] != SIGN_IN
        assert "vcr_oauth_pending" not in response.cookies
    assert _query(bad_scope.headers["location"])["error"] == "invalid_scope"
    assert _query(no_pkce.headers["location"])["error"] == "invalid_request"


def test_the_sign_in_page_needs_a_pending_request(h):
    page = h.client.get(SIGN_IN)
    posted = h.client.post(SIGN_IN, data={"pending": "x", "method": "google"})

    assert page.status_code == 400
    assert posted.status_code == 400
    assert "location" not in posted.headers


def test_teacher_mode_offers_only_google_and_names_the_client(h):
    page = _sign_in_page(h, **TEACHER_PARAMS)
    nickname = _sign_in_post(h, page, method="nickname", invite_code="X", nickname="Ada")

    assert "「社團預約板」要確認你是 VCRouter 的教師" in _page_text(page)
    assert 'value="google"' in page.text
    assert 'name="invite_code"' not in page.text
    assert 'name="nickname"' not in page.text
    assert nickname.status_code == 400
    assert "vcr_portal_session" not in nickname.cookies


@pytest.mark.parametrize("registered", [False, True], ids=["configured", "registered"])
def test_a_fresh_google_student_goes_straight_back_to_the_client(tmp_path, registered):
    h = Harness(tmp_path, google=True)
    _, _, session = h.live_session()
    params = _registered_params(_registered_client_id(h)) if registered else {}

    callback = _google_callback(h, _choose_google(h, session["invite_code"], **params))
    resumed = _resume(h)

    assert callback.headers["location"] == RESUME
    assert resumed.status_code == 302, resumed.text
    callback_uri = VSCODE_LOOPBACK if registered else AGENT_CALLBACK
    assert resumed.headers["location"].startswith(callback_uri + "?")
    ming = h.repo.get_user_by_email("ming@gmail.com")
    code = _query(resumed.headers["location"])["code"]
    if registered:
        client_id = params["client_id"]
        token = _token(h, code, redirect_uri=VSCODE_LOOPBACK, auth=None, client_id=client_id)
    else:
        token = _token(h, code)
    context = h.repo.verify_api_key_context(token.json()["access_token"])
    assert (context.user_id, context.session_id) == (ming["id"], session["id"])


@pytest.mark.parametrize("registered", [False, True], ids=["configured", "registered"])
def test_a_fresh_nickname_student_goes_straight_back_for_every_client(h, registered):
    _, _, session = h.live_session()
    params = _registered_params(_registered_client_id(h)) if registered else {}

    resumed = _nickname_post(h, session["invite_code"], "Ada", **params)

    assert resumed.status_code == 302, resumed.text
    assert resumed.headers["location"].startswith((VSCODE_LOOPBACK if registered else AGENT_CALLBACK) + "?")


def test_a_fresh_google_teacher_goes_straight_back_to_the_client(tmp_path):
    h = Harness(tmp_path, google=True)

    callback = _google_callback(h, _choose_google(h, **TEACHER_PARAMS), WANG)
    resumed = _resume(h)

    assert callback.headers["location"] == RESUME
    assert resumed.status_code == 302, resumed.text
    assert resumed.headers["location"].startswith(BOOKING_CALLBACK + "?")
    claims = _b64json(_teacher_token(h, _query(resumed.headers["location"])["code"]).json()["id_token"].split(".")[1])
    assert claims["name"] == "王老師"


def test_teacher_mode_refuses_a_google_user_with_no_teacher_standing(tmp_path):
    h = Harness(tmp_path, google=True)

    _google_callback(h, _choose_google(h, **TEACHER_PARAMS), MING)
    resumed = _resume(h)

    assert resumed.status_code == 403
    assert "location" not in resumed.headers
    assert "此登入僅限教師" in resumed.text
    assert "error=access_denied" in resumed.text
    assert "vcr_oauth_pending" not in h.client.cookies


def test_the_pending_request_is_used_once(tmp_path):
    h = Harness(tmp_path, google=True)
    _google_callback(h, _choose_google(h, **TEACHER_PARAMS), WANG)
    assert _resume(h).status_code == 302

    again = _resume(h)
    next_request = h.client.get("/oauth/authorize", params=_authorize_params(**TEACHER_PARAMS))

    assert "vcr_oauth_pending" not in h.client.cookies
    assert "vcr_oauth_signed_in" not in h.client.cookies
    assert again.status_code == 400
    assert next_request.status_code == 200
    assert "以 王老師 繼續" in _page_text(next_request)


def test_a_student_meets_the_existing_sign_in_on_the_next_request(h):
    _, _, session = h.live_session()
    _nickname_code(h, session["invite_code"], "Ada")

    next_request = h.client.get("/oauth/authorize", params=_authorize_params(**STUDENT_PARAMS))

    assert next_request.status_code == 200
    assert "以 Ada 繼續（Demo・Week 1）" in _page_text(next_request)


@pytest.mark.parametrize(
    "extra",
    [{"signed_in": "1"}, {"fresh": "true"}, {"skip_confirm": "1"}, {"prompt": "none"}],
)
def test_no_address_parameter_skips_the_confirmation(h, extra):
    h.sign_in("lin@school.edu", "林老師")

    page = h.client.get("/oauth/authorize", params=_authorize_params(**TEACHER_PARAMS, **extra))
    resumed = _resume(h, **extra)

    assert page.status_code == 200
    assert "以 林老師 繼續" in _page_text(page)
    assert not resumed.headers.get("location", "").startswith(BOOKING_CALLBACK)


@pytest.mark.parametrize("method", ["fresh", "signed_in", "google", "nickname"])
def test_no_form_field_on_the_authorization_page_skips_the_confirmation(h, method):
    h.sign_in("lin@school.edu", "林老師")
    form = {**_authorize_params(**TEACHER_PARAMS), "method": method, "signed_in": "1", "fresh": "1"}

    response = h.client.post("/oauth/authorize", data=form)

    assert response.status_code == 400
    assert "location" not in response.headers


def test_an_existing_sign_in_does_not_skip_the_confirmation_on_resume(h):
    h.sign_in("lin@school.edu", "林老師")
    page = _sign_in_page(h, **TEACHER_PARAMS)
    assert _pending_id(page)

    resumed = _resume(h)

    assert resumed.status_code == 200
    assert "以 林老師 繼續" in _page_text(resumed)


def test_a_fresh_sign_in_for_another_pending_request_does_not_skip(tmp_path):
    h = Harness(tmp_path, google=True)
    chosen = _choose_google(h, **TEACHER_PARAMS)
    # Another tab starts a new request before the Google login comes back.
    h.client.get("/oauth/authorize", params=_authorize_params(**TEACHER_PARAMS, state="other-tab"))

    _google_callback(h, chosen, WANG)
    resumed = _resume(h)

    assert resumed.status_code == 200
    assert "以 王老師 繼續" in _page_text(resumed)


def test_a_fresh_sign_in_that_is_no_longer_the_browsers_sign_in_does_not_skip(tmp_path):
    h = Harness(tmp_path, google=True)
    _google_callback(h, _choose_google(h, **TEACHER_PARAMS), WANG)
    # Another sign-in in this browser replaced the one that the Sign-in Page made.
    h.sign_in("lin@school.edu", "林老師")

    resumed = _resume(h)

    assert resumed.status_code == 200
    assert "以 林老師 繼續" in _page_text(resumed)


def test_a_sign_in_page_form_of_another_pending_request_is_refused(h):
    _, _, session = h.live_session()
    first_tab = _sign_in_page(h)
    # A second tab opens another client's request; the browser now holds that pending request.
    _sign_in_page(h, **STUDENT_PARAMS)

    response = _sign_in_post(h, first_tab, method="nickname", invite_code=session["invite_code"], nickname="Ada")
    without_id = h.client.post(
        SIGN_IN, data={"method": "nickname", "invite_code": session["invite_code"], "nickname": "Ada"}
    )

    for refused in (response, without_id):
        assert refused.status_code == 400
        assert "location" not in refused.headers
        assert "vcr_portal_session" not in refused.cookies
    assert h.client.cookies.get("vcr_portal_session") is None


def test_a_sign_in_page_post_from_another_origin_is_refused(h):
    _, _, session = h.live_session()
    page = _sign_in_page(h)

    response = h.client.post(
        SIGN_IN,
        data={"pending": _pending_id(page), "method": "nickname", "invite_code": session["invite_code"], "nickname": "Ada"},
        headers={"Origin": "https://evil.example"},
    )

    assert response.status_code == 403
    assert "vcr_portal_session" not in response.cookies


def test_the_sign_in_page_marks_a_registered_clients_name_unverified(h):
    client_id = _registered_client_id(h)

    page = _sign_in_page(h, **_registered_params(client_id))

    text = _page_text(page)
    assert "「Visual Studio Code」（未經驗證的名稱）" in text
    assert REGISTERED_NOTE in text
    assert "在這台電腦上執行" in text
    assert "Classroom API Key" in text


def test_a_registered_client_never_gets_a_key_without_a_page_that_names_it(h):
    _, _, session = h.live_session()
    student = h.sign_in("ming@gmail.com", "王小明")
    h.repo.redeem_invite(session["invite_code"], student["id"])
    params = _authorize_params(**_registered_params(_registered_client_id(h)))

    response = h.client.get("/oauth/authorize", params=params)
    resumed = _resume(h)

    assert response.status_code == 200
    assert "以 王小明 繼續（Demo・Week 1）" in _page_text(response)
    assert "（未經驗證的名稱）" in _page_text(response)
    assert not resumed.headers.get("location", "").startswith(VSCODE_LOOPBACK)


def test_the_sign_in_page_form_ends_only_at_itself_google_and_the_callback(tmp_path):
    h = Harness(tmp_path, google=True)

    page = _sign_in_page(h)

    assert _form_action(page) == {"'self'", "https://accounts.google.com", "https://agent.example"}
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["cache-control"] == "no-store"
