"""`GET /oauth/logout`, the router's end-session endpoint (ADR 0114)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.per_minute_rate_limit import PerMinuteRateLimiter
from src.application.use_cases.key_check_use_case import KeyCheckUseCase
from src.application.use_cases.oauth_use_case import OAuthUseCase
from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.auth.oauth_signing import load_oauth_signing_key
from src.infrastructure.config import (
    AuthSettings,
    DatabaseSettings,
    OAuthClientSettings,
    OAuthSettings,
    RouterSettings,
)
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.routers.key_check_router import create_key_check_router
from src.presentation.fastapi.routers.logout_router import create_logout_router
from src.presentation.fastapi.routers.oauth_router import create_oauth_router

PUBLIC_URL = "http://testserver"
COOKIE = "vcr_portal_session"
SIGNED_OUT_SCREEN = "/portal"
WEBSITE_HOME = "https://booking.example/"
CREDENTIAL = "club-booking-board-credential-0123456789"
CONTRACT_DIR = Path(__file__).resolve().parents[3] / "docs" / "contracts" / "discovery"


class Router:
    def __init__(self, tmp_path):
        settings = RouterSettings(
            path=str(tmp_path / "router.yaml"),
            public_url=PUBLIC_URL,
            database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
            auth=AuthSettings(
                teacher_domain="school.edu",
                admin_emails=("admin@gmail.com",),
                session_secret="test-session-secret",
                dev_auth_enabled=True,
            ),
            oauth=OAuthSettings(
                clients={
                    "club-booking-admin": OAuthClientSettings(
                        client_id="club-booking-admin",
                        redirect_uris=(
                            "https://booking.example/auth/callback",
                            "https://booking-preview.example/auth/callback",
                        ),
                        scopes=("openid", "teacher"),
                    ),
                    "quizzes": OAuthClientSettings(
                        client_id="quizzes",
                        redirect_uris=("https://quizzes.example/auth/callback",),
                        scopes=("openid", "teacher"),
                    ),
                    "editor": OAuthClientSettings(
                        client_id="editor",
                        redirect_uris=("vscode://publisher.extension/oauth/callback",),
                        scopes=("openid", "student", "key"),
                    ),
                }
            ),
        )
        pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        self.repo = SqliteRouterRepository(settings.database.path, settings)
        portal = PortalUseCase(self.repo, settings)
        oauth = OAuthUseCase(self.repo, portal, settings, load_oauth_signing_key(pem.decode()))
        app = FastAPI()
        app.include_router(create_logout_router(portal, settings))
        app.include_router(create_oauth_router(oauth, settings))
        app.include_router(
            create_key_check_router(
                KeyCheckUseCase(self.repo),
                {hashlib.sha256(CREDENTIAL.encode()).hexdigest(): "club-booking-board"},
                PerMinuteRateLimiter(1000),
            )
        )
        self.client = TestClient(app, base_url=PUBLIC_URL, follow_redirects=False)

    def signed_in_teacher(self) -> tuple[dict, int]:
        teacher = self.repo.upsert_google_user("lin@school.edu", "林老師")
        token, sign_in = self.repo.create_router_sign_in(teacher["id"], "Test browser")
        self.client.cookies.set(COOKIE, token)
        return teacher, sign_in.sign_in_id

    def teacher_classes(self, user_id: int, sid: int) -> dict:
        return self.client.post(
            "/internal/teacher-classes",
            json={"user_id": user_id, "sid": sid},
            headers={"Authorization": f"Bearer {CREDENTIAL}"},
        ).json()


@pytest.fixture
def router(tmp_path) -> Router:
    return Router(tmp_path)


LOGOUT_PARAMS = {"client_id": "club-booking-admin", "post_logout_redirect_uri": WEBSITE_HOME}


def test_logout_ends_the_router_sign_in_and_every_website_follows(router):
    teacher, sid = router.signed_in_teacher()
    token = router.client.cookies.get(COOKIE)
    assert router.teacher_classes(teacher["id"], sid)["accepted"] is True

    response = router.client.get("/oauth/logout", params=LOGOUT_PARAMS)

    assert response.status_code == 303
    assert router.repo.authenticate_router_sign_in(token) is None
    assert router.teacher_classes(teacher["id"], sid)["reason"] == "signed_out"


def test_logout_deletes_the_cookie_and_returns_to_the_website_home_page(router):
    router.signed_in_teacher()

    response = router.client.get("/oauth/logout", params=LOGOUT_PARAMS)

    assert response.headers["location"] == WEBSITE_HOME
    set_cookie = response.headers.get("set-cookie", "")
    assert f"{COOKIE}=" in set_cookie
    assert "Max-Age=0" in set_cookie or "expires=Thu, 01 Jan 1970" in set_cookie
    assert response.headers["cache-control"] == "no-store"


def test_logout_needs_no_id_token_hint_and_no_parameters(router):
    _, sid = router.signed_in_teacher()
    token = router.client.cookies.get(COOKIE)

    response = router.client.get("/oauth/logout")

    assert response.status_code == 303
    assert response.headers["location"] == SIGNED_OUT_SCREEN
    assert router.repo.authenticate_router_sign_in(token) is None


def test_logout_without_a_router_sign_in_still_returns_to_the_website(router):
    response = router.client.get("/oauth/logout", params=LOGOUT_PARAMS)

    assert response.status_code == 303
    assert response.headers["location"] == WEBSITE_HOME


def test_logout_returns_to_the_home_page_of_each_registered_origin_of_the_client(router):
    home = "https://booking-preview.example/"
    params = {"client_id": "club-booking-admin", "post_logout_redirect_uri": home}

    assert router.client.get("/oauth/logout", params=params).headers["location"] == home


@pytest.mark.parametrize(
    ("client_id", "address"),
    [
        pytest.param("club-booking-admin", "https://evil.example/", id="another origin"),
        pytest.param("club-booking-admin", "https://quizzes.example/", id="the home page of another client"),
        pytest.param("club-booking-admin", "http://booking.example/", id="another scheme"),
        pytest.param("club-booking-admin", "https://booking.example:8443/", id="another port"),
        pytest.param("club-booking-admin", "https://booking.example.evil.example/", id="a longer host"),
        pytest.param("club-booking-admin", "https://booking.example@evil.example/", id="user info"),
        pytest.param("club-booking-admin", "https://booking.example/admin", id="another path"),
        pytest.param("club-booking-admin", "https://booking.example/?next=//evil.example", id="a query"),
        pytest.param("club-booking-admin", "//booking.example/", id="no scheme"),
        pytest.param("club-booking-admin", "", id="an empty address"),
        pytest.param("no-such-client", WEBSITE_HOME, id="an unknown client"),
        pytest.param("editor", "vscode://publisher.extension/", id="an editor link"),
    ],
)
def test_logout_goes_to_the_portal_for_any_other_address_and_still_signs_out(router, client_id, address):
    router.signed_in_teacher()
    token = router.client.cookies.get(COOKIE)

    response = router.client.get(
        "/oauth/logout", params={"client_id": client_id, "post_logout_redirect_uri": address}
    )

    assert response.status_code == 303
    assert response.headers["location"] == SIGNED_OUT_SCREEN
    assert router.repo.authenticate_router_sign_in(token) is None


def test_logout_goes_to_the_portal_for_a_registered_client(router):
    registered = router.client.post("/oauth/register", json={"redirect_uris": ["http://127.0.0.1/callback"]})
    assert registered.status_code == 201

    response = router.client.get(
        "/oauth/logout",
        params={
            "client_id": registered.json()["client_id"],
            "post_logout_redirect_uri": "http://127.0.0.1/",
        },
    )

    assert response.headers["location"] == SIGNED_OUT_SCREEN


def test_logout_ends_only_this_browsers_router_sign_in(router):
    teacher, sid = router.signed_in_teacher()
    _other_token, other = router.repo.create_router_sign_in(teacher["id"], "Other browser")

    router.client.get("/oauth/logout", params=LOGOUT_PARAMS)

    assert router.teacher_classes(teacher["id"], sid)["reason"] == "signed_out"
    assert router.teacher_classes(teacher["id"], other.sign_in_id)["accepted"] is True


def test_discovery_lists_the_logout_endpoint_as_end_session_endpoint(router):
    doc = router.client.get("/.well-known/openid-configuration").json()

    assert doc["end_session_endpoint"] == f"{PUBLIC_URL}/oauth/logout"


def test_discovery_matches_the_contract_example(router):
    example = json.loads((CONTRACT_DIR / "openid-configuration.json").read_text(encoding="utf-8"))
    doc = router.client.get("/.well-known/openid-configuration").json()

    assert set(doc) == set(example)
    base = example["issuer"]
    for name, value in example.items():
        if isinstance(value, str) and value.startswith(base):
            assert doc[name] == PUBLIC_URL + value[len(base):]
    assert set(example["claims_supported"]) == set(doc["claims_supported"])
