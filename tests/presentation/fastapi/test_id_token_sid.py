"""Every ID token carries `sid`, the id of the Router Sign-in that made it (ADR 0114)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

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
from src.presentation.fastapi.routers.oauth_router import create_oauth_router
from src.presentation.fastapi.routers.portal_router import create_portal_router
from src.presentation.fastapi.routers.sign_in_router import create_sign_in_router

PUBLIC_URL = "http://testserver"
ROAD_TEST_CALLBACK = "https://road-test.example/auth/callback"
BOOKING_CALLBACK = "https://booking.example/auth/callback"
VANSPOD_CALLBACK = "http://127.0.0.1/oauth/callback"
SIGN_IN_COOKIE = "vcr_portal_session"
CONTRACT_DIR = Path(__file__).resolve().parents[3] / "docs" / "contracts" / "id-token"
_PENDING_FIELD = re.compile(r'name="pending" value="([^"]*)"')


def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(b"s" * 40).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


VERIFIER, CHALLENGE = _pkce()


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
                    "road-test": OAuthClientSettings(
                        client_id="road-test",
                        redirect_uris=(ROAD_TEST_CALLBACK,),
                        scopes=("openid", "student", "teacher"),
                    ),
                    "club-booking-admin": OAuthClientSettings(
                        client_id="club-booking-admin",
                        redirect_uris=(BOOKING_CALLBACK,),
                        scopes=("openid", "teacher"),
                    ),
                    "vanspod": OAuthClientSettings(
                        client_id="vanspod",
                        redirect_uris=(VANSPOD_CALLBACK,),
                        scopes=("openid", "student", "key"),
                    ),
                },
            ),
        )
        pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        self.repo = SqliteRouterRepository(settings.database.path, settings)
        portal = PortalUseCase(self.repo, settings)
        oauth = OAuthUseCase(self.repo, portal, settings, load_oauth_signing_key(pem.decode()))
        app = FastAPI()
        app.include_router(create_portal_router(portal, settings))
        app.include_router(create_sign_in_router(portal, settings, oauth))
        app.include_router(create_oauth_router(oauth, settings))
        self.client = TestClient(app, base_url=PUBLIC_URL, headers={"Origin": PUBLIC_URL}, follow_redirects=False)

    def sitting(self) -> dict:
        teacher = self.repo.upsert_google_user("owner@school.edu", "Owner")
        klass = self.repo.create_class(teacher["id"], "Demo", None)
        return self.repo.create_class_session(klass["id"], teacher["id"], "Week 1")

    def current_sid(self) -> int:
        context = self.repo.authenticate_router_sign_in(self.client.cookies.get(SIGN_IN_COOKIE) or "")
        assert context is not None
        return context.session_id

    def authorize(self, client_id: str, redirect_uri: str, scope: str):
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scope,
            "state": "st",
            "nonce": "n-0S6_WzA2Mj",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
        }
        return params, self.client.get("/oauth/authorize", params=params)

    def nickname_code(self, client_id: str, redirect_uri: str, scope: str, invite_code: str) -> str:
        """A fresh Nickname Redeem on the Sign-in Page, then straight back to the client (ADR 0113)."""
        _, start = self.authorize(client_id, redirect_uri, scope)
        assert start.status_code == 303, start.text
        page = self.client.get(start.headers["location"])
        pending = _PENDING_FIELD.search(page.text).group(1)
        posted = self.client.post(
            "/oauth/signin",
            data={"pending": pending, "method": "nickname", "invite_code": invite_code, "nickname": "Ada"},
        )
        assert posted.status_code == 303, posted.text
        resumed = self.client.get(posted.headers["location"])
        assert resumed.status_code == 302, resumed.text
        return _query(resumed.headers["location"])["code"]

    def token(self, client_id: str, redirect_uri: str, code: str) -> dict:
        response = self.client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": VERIFIER,
                "client_id": client_id,
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    def refresh(self, client_id: str, refresh_token: str) -> dict:
        response = self.client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id},
        )
        assert response.status_code == 200, response.text
        return response.json()


def _query(location: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}


def _claims(id_token: str) -> dict:
    payload = id_token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def _example(name: str) -> dict:
    return json.loads((CONTRACT_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def router(tmp_path) -> Router:
    return Router(tmp_path)


def test_the_student_id_token_names_the_router_sign_in_of_the_fresh_sign_in(router):
    session = router.sitting()

    code = router.nickname_code("road-test", ROAD_TEST_CALLBACK, "openid student", session["invite_code"])
    claims = _claims(router.token("road-test", ROAD_TEST_CALLBACK, code)["id_token"])

    assert claims["sid"] == router.current_sid()
    assert isinstance(claims["sid"], int)


def test_a_program_with_openid_student_key_also_gets_sid_and_keeps_it_on_refresh(router):
    session = router.sitting()

    code = router.nickname_code("vanspod", VANSPOD_CALLBACK, "openid student key", session["invite_code"])
    first = router.token("vanspod", VANSPOD_CALLBACK, code)
    refreshed = router.refresh("vanspod", first["refresh_token"])

    sid = router.current_sid()
    assert _claims(first["id_token"])["sid"] == sid
    assert _claims(refreshed["id_token"])["sid"] == sid


def test_the_teacher_id_token_names_the_router_sign_in_that_continued(router):
    teacher = router.repo.upsert_google_user("lin@school.edu", "林老師")
    token, sign_in = router.repo.create_router_sign_in(teacher["id"], "Test browser")
    router.client.cookies.set(SIGN_IN_COOKIE, token)
    params, page = router.authorize("club-booking-admin", BOOKING_CALLBACK, "openid teacher")
    assert page.status_code == 200, page.text

    confirmed = router.client.post("/oauth/authorize", data={**params, "method": "continue"})
    assert confirmed.status_code == 303, confirmed.text
    code = _query(confirmed.headers["location"])["code"]
    claims = _claims(router.token("club-booking-admin", BOOKING_CALLBACK, code)["id_token"])

    assert claims["sid"] == sign_in.session_id


def test_the_contract_examples_carry_an_integer_sid():
    assert isinstance(_example("student-claims.json")["sid"], int)
    assert isinstance(_example("teacher-claims.json")["sid"], int)


def test_discovery_lists_sid_as_a_claim(router):
    assert "sid" in router.client.get("/.well-known/openid-configuration").json()["claims_supported"]
