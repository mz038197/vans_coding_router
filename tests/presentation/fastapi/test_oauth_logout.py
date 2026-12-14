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
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.routers.key_check_router import create_key_check_router
from src.presentation.fastapi.routers.logout_router import create_logout_router
from src.presentation.fastapi.routers.oauth_router import create_oauth_router

PUBLIC_URL = "http://testserver"
COOKIE = "vcr_portal_session"
GOOGLE_LOGOUT = "https://accounts.google.com/Logout"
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
        return teacher, sign_in.session_id

    def teacher_classes(self, user_id: int, sid: int) -> dict:
        return self.client.post(
            "/internal/teacher-classes",
            json={"user_id": user_id, "sid": sid},
            headers={"Authorization": f"Bearer {CREDENTIAL}"},
        ).json()


@pytest.fixture
def router(tmp_path) -> Router:
    return Router(tmp_path)


LOGOUT_PARAMS = {"client_id": "club-booking-admin", "post_logout_redirect_uri": "https://booking.example/"}


def test_logout_ends_the_router_sign_in_and_every_website_follows(router):
    teacher, sid = router.signed_in_teacher()
    token = router.client.cookies.get(COOKIE)
    assert router.teacher_classes(teacher["id"], sid)["accepted"] is True

    response = router.client.get("/oauth/logout", params=LOGOUT_PARAMS)

    assert response.status_code == 303
    assert router.repo.authenticate_router_sign_in(token) is None
    assert router.teacher_classes(teacher["id"], sid)["reason"] == "signed_out"


def test_logout_deletes_the_cookie_and_goes_to_google_not_back_to_the_website(router):
    router.signed_in_teacher()

    response = router.client.get("/oauth/logout", params=LOGOUT_PARAMS)

    assert response.headers["location"] == GOOGLE_LOGOUT
    set_cookie = response.headers.get("set-cookie", "")
    assert f"{COOKIE}=" in set_cookie
    assert "Max-Age=0" in set_cookie or "expires=Thu, 01 Jan 1970" in set_cookie
    assert response.headers["cache-control"] == "no-store"


def test_logout_needs_no_id_token_hint_and_no_parameters(router):
    _, sid = router.signed_in_teacher()
    token = router.client.cookies.get(COOKIE)

    response = router.client.get("/oauth/logout")

    assert response.status_code == 303
    assert response.headers["location"] == GOOGLE_LOGOUT
    assert router.repo.authenticate_router_sign_in(token) is None


def test_logout_without_a_router_sign_in_still_goes_to_google(router):
    response = router.client.get("/oauth/logout", params=LOGOUT_PARAMS)

    assert response.status_code == 303
    assert response.headers["location"] == GOOGLE_LOGOUT


def test_logout_ends_only_this_browsers_router_sign_in(router):
    teacher, sid = router.signed_in_teacher()
    _other_token, other = router.repo.create_router_sign_in(teacher["id"], "Other browser")

    router.client.get("/oauth/logout", params=LOGOUT_PARAMS)

    assert router.teacher_classes(teacher["id"], sid)["reason"] == "signed_out"
    assert router.teacher_classes(teacher["id"], other.session_id)["accepted"] is True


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
