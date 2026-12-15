"""The Sign-in Page in Portal mode (ADR 0113, VC-231).

The tests act as a browser with FastAPI's TestClient: they read the page, post its
forms with the router's own Origin, follow the Google round trip with a fake Google,
and then use the Portal API with the cookie that the sign-in set.
"""

from __future__ import annotations

import re
import sqlite3
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.auth.google_oauth import GoogleOAuthService, GoogleUserClaims
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.presentation.fastapi.routers.portal_router import create_portal_router
from src.presentation.fastapi.routers.sign_in_router import create_sign_in_router

PUBLIC_URL = "http://testserver"
COOKIE = "vcr_portal_session"


def _settings(tmp_path, *, google: bool = True) -> RouterSettings:
    return RouterSettings(
        path=str(tmp_path / "router.yaml"),
        public_url=PUBLIC_URL,
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        auth=AuthSettings(
            teacher_domain="school.edu",
            admin_emails=("admin@school.edu",),
            session_secret="test-session-secret",
            google_client_id="gid" if google else "",
            google_client_secret="gsecret" if google else "",
            dev_auth_enabled=not google,
            open_registration=True,
        ),
    )


class Browser:
    def __init__(self, tmp_path, *, google: bool = True):
        self.settings = _settings(tmp_path, google=google)
        self.repo = SqliteRouterRepository(self.settings.database.path, self.settings)
        portal = PortalUseCase(self.repo, self.settings)
        app = FastAPI()
        app.include_router(create_portal_router(portal, self.settings))
        app.include_router(create_sign_in_router(portal, self.settings))
        self.client = TestClient(app, base_url=PUBLIC_URL, headers={"Origin": PUBLIC_URL}, follow_redirects=False)

    def class_session(self, class_name: str = "302 班", session_name: str = "第 3 堂"):
        teacher = self.repo.upsert_google_user("teacher@school.edu", "王老師")
        klass = self.repo.create_class(teacher["id"], class_name, None)
        return self.repo.create_class_session(klass["id"], teacher["id"], session_name)

    def post(self, **form):
        return self.client.post("/signin", data=form)

    def google(self, claims: GoogleUserClaims, *, invite_code: str | None = None):
        """Press a Google button on the Sign-in Page, pick an account, and come back."""
        form = {"method": "google"}
        if invite_code is not None:
            form["invite_code"] = invite_code
        started = self.post(**form)
        assert started.status_code == 303, started.text
        state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
        with patch.object(GoogleOAuthService, "exchange_code", new=AsyncMock(return_value=claims)):
            return self.client.get("/auth/google/callback", params={"code": "fake", "state": state})

    def signed_in_user_id(self) -> int | None:
        context = self.repo.authenticate_router_sign_in(self.client.cookies.get(COOKIE) or "")
        return context.user_id if context is not None else None


MING = GoogleUserClaims(email="ming@gmail.com", name="王小明", google_sub="sub-ming")
TEACHER = GoogleUserClaims(email="teacher@school.edu", name="王老師", google_sub="sub-teacher")


# The page


def test_the_sign_in_page_offers_google_and_an_invite_code_in_portal_mode(tmp_path):
    b = Browser(tmp_path)

    page = b.client.get("/signin")

    assert page.status_code == 200
    assert "CRouter</p>" in page.text  # the VCRouter wordmark above the form
    assert 'value="google"' in page.text
    assert "用邀請碼加入" in page.text
    assert 'name="invite_code"' in page.text
    assert 'value="nickname"' in page.text
    assert 'action="/signin"' in page.text


def _forms(page: str) -> list[str]:
    return re.findall(r"<form\b.*?</form>", page, flags=re.S)


def test_the_sign_in_page_has_one_google_button_that_takes_the_invite_code_along(tmp_path):
    """VC-249: one Google button. With an Invite Code it joins that sitting; without one it only signs in."""
    page = Browser(tmp_path).client.get("/signin").text

    assert page.count('value="google"') == 1
    assert "改用 Google 帳號加入" not in page
    [google_form] = [form for form in _forms(page) if 'value="google"' in form]
    assert 'name="invite_code"' in google_form
    # The Invite Code field is required for Nickname Redeem, but Google may go without it.
    assert re.search(r'<button[^>]*value="google"[^>]*formnovalidate', google_form)
    # Enter in a field presses the first button of the form: Nickname Redeem, not Google.
    assert google_form.index('value="nickname"') < google_form.index('value="google"')


def test_the_sign_in_page_keeps_the_two_students_reminder_next_to_google(tmp_path):
    page = Browser(tmp_path).client.get("/signin").text

    reminder = page.index("暱稱和 Google 帳號是兩位不同的學生")
    assert page.index('value="google"') < reminder
    # The reminder is not inside the 「用邀請碼加入」 block.
    assert page.index("</details>") < reminder


def test_the_sign_in_page_does_not_show_the_login_network(tmp_path):
    page = Browser(tmp_path).client.get("/signin")

    assert "loginNetwork" not in page.text
    assert "login-network" not in page.text


def test_other_sites_cannot_frame_the_sign_in_page(tmp_path):
    page = Browser(tmp_path).client.get("/signin")

    policy = page.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in policy
    assert "form-action 'self' https://accounts.google.com" in policy
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["cache-control"] == "no-store"


def test_without_google_the_sign_in_page_offers_only_the_invite_code(tmp_path):
    page = Browser(tmp_path, google=False).client.get("/signin")

    assert 'value="nickname"' in page.text
    assert 'value="google"' not in page.text


# After the Portal ends a Router Sign-in (VC-261, VC-265)

EXPIRED = "登入已過期，請重新登入"


def test_the_sign_in_page_says_the_sign_in_expired_for_expired_1(tmp_path):
    page = Browser(tmp_path).client.get("/signin?expired=1").text

    assert EXPIRED in page
    assert page.index(EXPIRED) < page.index("<form")


def test_the_sign_in_page_says_nothing_about_expiry_without_expired_1(tmp_path):
    b = Browser(tmp_path)

    for address in ("/signin", "/signin?expired=0", "/signin?expired=true", "/signin?expired=", "/signin?expired=11"):
        assert EXPIRED not in b.client.get(address).text, address


def test_after_expiry_the_sign_in_page_shows_nothing_from_the_address_and_returns_to_the_portal(tmp_path):
    """Open redirect regression (VC-265): expired=1 is only a switch."""
    b = Browser(tmp_path)
    session = b.class_session()
    query = "expired=1&next=https://evil.example/&return=//evil.example/&redirect_uri=https://evil.example/"

    page = b.client.get(f"/signin?{query}").text
    signed_in = b.client.post(
        f"/signin?{query}",
        data={"method": "nickname", "invite_code": session["invite_code"], "nickname": "小明"},
    )
    google = b.client.post(f"/signin?{query}", data={"method": "google"})
    state = parse_qs(urlsplit(google.headers["location"]).query)["state"][0]
    with patch.object(GoogleOAuthService, "exchange_code", new=AsyncMock(return_value=MING)):
        callback = b.client.get(
            f"/auth/google/callback?{query}", params={"code": "fake", "state": state}
        )

    assert EXPIRED in page
    assert "evil.example" not in page
    assert 'action="/signin"' in page
    assert signed_in.headers["location"] == "/portal"
    assert callback.headers["location"] == "/portal"


# The Origin of each form post


def test_a_cross_origin_post_is_refused(tmp_path):
    b = Browser(tmp_path)
    session = b.class_session()

    for origin in ("https://evil.example", ""):
        refused = b.client.post(
            "/signin",
            data={"method": "nickname", "invite_code": session["invite_code"], "nickname": "小明"},
            headers={"Origin": origin},
        )
        assert refused.status_code == 403
        assert COOKIE not in refused.cookies
    assert b.post(method="google").status_code == 303
    assert b.client.post("/signin", data={"method": "google"}, headers={"Origin": "https://evil.example"}).status_code == 403


# Nickname Redeem


def test_a_nickname_sign_in_makes_a_router_sign_in_and_a_seat_and_returns_to_the_portal(tmp_path):
    b = Browser(tmp_path)
    session = b.class_session()

    signed_in = b.post(method="nickname", invite_code=session["invite_code"], nickname="小明")

    assert signed_in.status_code == 303
    assert signed_in.headers["location"] == "/portal"
    cookie = next(v for v in signed_in.headers.get_list("set-cookie") if v.startswith(f"{COOKIE}="))
    assert "HttpOnly" in cookie and "max-age" not in cookie.lower()
    sittings = b.client.get("/me/sittings").json()["items"]
    assert [(s["class_session_id"], s["display_name"]) for s in sittings] == [(session["id"], "小明")]
    devices = b.client.get("/auth/sessions").json()["items"]
    assert len(devices) == 1 and devices[0]["current"]


def test_a_refused_nickname_sign_in_shows_the_page_again_with_the_notice(tmp_path):
    b = Browser(tmp_path)

    refused = b.post(method="nickname", invite_code="NOPE42", nickname="小明")

    assert refused.status_code == 400
    assert "邀請碼無效" in refused.text
    assert 'value="NOPE42"' in refused.text
    assert 'value="小明"' in refused.text
    assert COOKIE not in refused.cookies


def test_each_sign_in_makes_a_new_token(tmp_path):
    b = Browser(tmp_path)
    session = b.class_session()

    first = b.post(method="nickname", invite_code=session["invite_code"], nickname="小明").cookies[COOKIE]
    second = b.post(method="nickname", invite_code=session["invite_code"], nickname="小明").cookies[COOKIE]

    assert first != second


def test_a_nickname_of_another_class_is_another_user_and_signs_out_the_first(tmp_path):
    b = Browser(tmp_path)
    first_class = b.class_session("302 班")
    other_class = b.class_session("305 班")
    b.post(method="nickname", invite_code=first_class["invite_code"], nickname="小明")
    first_token = b.client.cookies.get(COOKIE)
    first_user = b.signed_in_user_id()

    b.post(method="nickname", invite_code=other_class["invite_code"], nickname="小明")

    assert b.signed_in_user_id() not in (None, first_user)
    assert b.repo.authenticate_router_sign_in(first_token) is None
    with sqlite3.connect(b.settings.database.path) as conn:
        events = [row[0] for row in conn.execute("SELECT event_type FROM portal_session_events WHERE event_type LIKE 'session_revoked_%'")]
    assert events == ["session_revoked_switch_user"]


# Google


def test_google_without_an_invite_code_signs_in_and_returns_to_the_portal(tmp_path):
    b = Browser(tmp_path)

    callback = b.google(MING)

    assert callback.status_code == 302
    assert callback.headers["location"] == "/portal"
    assert b.client.get("/auth/me").json()["email"] == "ming@gmail.com"
    assert b.client.get("/me/sittings").json()["items"] == []


def test_google_login_always_asks_for_an_account(tmp_path):
    b = Browser(tmp_path)

    started = b.post(method="google")

    query = parse_qs(urlsplit(started.headers["location"]).query)
    assert started.headers["location"].startswith("https://accounts.google.com/")
    assert query["prompt"] == ["select_account"]


def test_google_with_an_invite_code_also_takes_the_seat(tmp_path):
    b = Browser(tmp_path)
    session = b.class_session()

    callback = b.google(MING, invite_code=session["invite_code"])

    assert callback.headers["location"] == "/portal"
    sittings = b.client.get("/me/sittings").json()["items"]
    assert [s["class_session_id"] for s in sittings] == [session["id"]]


def test_the_invite_code_never_goes_into_the_address(tmp_path):
    b = Browser(tmp_path)
    session = b.class_session()

    started = b.post(method="google", invite_code=session["invite_code"])

    assert session["invite_code"] not in started.headers["location"]


def test_a_refused_invite_code_after_google_shows_the_sign_in_page_with_the_notice(tmp_path):
    b = Browser(tmp_path)

    callback = b.google(MING, invite_code="NOPE42")

    assert callback.status_code == 400
    assert "邀請碼無效" in callback.text
    assert 'value="NOPE42"' in callback.text
    assert "frame-ancestors 'none'" in callback.headers["content-security-policy"]


def test_a_cancelled_google_login_shows_the_sign_in_page_with_the_notice(tmp_path):
    b = Browser(tmp_path)
    started = b.post(method="google")
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]

    callback = b.client.get("/auth/google/callback", params={"error": "access_denied", "state": state})

    assert callback.status_code == 400
    assert "Google 登入已取消" in callback.text
    assert COOKIE not in callback.cookies


def test_a_google_callback_with_a_forged_state_does_not_sign_in(tmp_path):
    b = Browser(tmp_path)
    b.post(method="google")

    with patch.object(GoogleOAuthService, "exchange_code", new=AsyncMock(return_value=MING)):
        callback = b.client.get("/auth/google/callback", params={"code": "fake", "state": "a:b:portal:c"})

    assert callback.status_code == 400
    assert "Google 登入狀態驗證失敗" in callback.text
    assert b.signed_in_user_id() is None


# The place to return to


def test_the_sign_in_page_never_returns_to_an_address_from_the_request(tmp_path):
    b = Browser(tmp_path)
    session = b.class_session()

    signed_in = b.client.post(
        "/signin?next=https://evil.example/&return=https://evil.example/&redirect_uri=https://evil.example/",
        data={
            "method": "nickname",
            "invite_code": session["invite_code"],
            "nickname": "小明",
            "next": "https://evil.example/",
            "return_to": "//evil.example/",
        },
    )

    assert signed_in.headers["location"] == "/portal"


def test_the_google_state_names_the_return_place_and_not_a_cookie(tmp_path):
    b = Browser(tmp_path)

    login = b.client.get("/auth/google/login", params={"client": "https://evil.example/"})
    for_authorize = b.client.get("/auth/google/login", params={"client": "authorize"})

    assert "oauth_client" not in login.cookies
    assert "oauth_client" not in for_authorize.cookies
    with patch.object(GoogleOAuthService, "exchange_code", new=AsyncMock(return_value=MING)):
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        b.client.cookies.set("oauth_state", state)
        to_portal = b.client.get("/auth/google/callback", params={"code": "fake", "state": state})
        state = parse_qs(urlsplit(for_authorize.headers["location"]).query)["state"][0]
        b.client.cookies.set("oauth_state", state)
        to_authorize = b.client.get("/auth/google/callback", params={"code": "fake", "state": state})

    assert to_portal.headers["location"] == "/portal"
    # The Authorization Page's Google login starts on its own Sign-in Page, which names the
    # pending request (VC-232). No address parameter can send a sign-in there.
    assert to_authorize.headers["location"] == "/portal"


def test_an_old_oauth_client_cookie_does_not_change_the_return_place(tmp_path):
    b = Browser(tmp_path)
    login = b.client.get("/auth/google/login")
    state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
    b.client.cookies.set("oauth_client", "authorize")

    with patch.object(GoogleOAuthService, "exchange_code", new=AsyncMock(return_value=MING)):
        callback = b.client.get("/auth/google/callback", params={"code": "fake", "state": state})

    assert callback.headers["location"] == "/portal"


# The Portal student page is the same for both kinds of students


def _student_page(b: Browser) -> dict:
    me = b.client.get("/auth/me").json()
    sittings = b.client.get("/me/sittings").json()["items"]
    key = b.client.post(f"/me/sittings/{sittings[0]['class_session_id']}/api-key")
    logs = b.client.get("/me/prompt-logs")
    devices = b.client.get("/auth/sessions").json()["items"]
    teacher = b.client.get("/teacher/classes")
    return {
        "me_keys": sorted(me),
        "standing": me["standing"],
        "sittings": [(sorted(s), s["class_name"], s["session_name"]) for s in sittings],
        "key_status": key.status_code,
        "key_fields": sorted(key.json()),
        "logs_status": logs.status_code,
        "logs_keys": sorted(logs.json()),
        "devices": [sorted(d) for d in devices],
        "teacher_status": teacher.status_code,
    }


def test_a_nickname_student_and_a_google_student_get_the_same_student_page(tmp_path):
    (tmp_path / "nickname").mkdir()
    (tmp_path / "google").mkdir()
    nickname = Browser(tmp_path / "nickname")
    google = Browser(tmp_path / "google")
    nickname_session = nickname.class_session()
    google_session = google.class_session()

    nickname.post(method="nickname", invite_code=nickname_session["invite_code"], nickname="小明")
    google.google(MING, invite_code=google_session["invite_code"])

    assert _student_page(nickname) == _student_page(google)
    assert _student_page(nickname)["key_status"] == 200
    assert _student_page(nickname)["teacher_status"] == 403


# The Portal's invite card for a nickname student


def test_a_nickname_student_uses_the_invite_card_for_a_sitting_of_the_own_class(tmp_path):
    b = Browser(tmp_path)
    first = b.class_session("302 班", "第 3 堂")
    klass_id = first["class_id"]
    teacher = b.repo.get_user_by_email("teacher@school.edu")
    second = b.repo.create_class_session(klass_id, teacher["id"], "第 4 堂")
    b.post(method="nickname", invite_code=first["invite_code"], nickname="小明")

    redeemed = b.client.post("/sessions/redeem", json={"invite_code": second["invite_code"]})

    assert redeemed.status_code == 200, redeemed.text
    sittings = b.client.get("/me/sittings").json()["items"]
    assert sorted(s["class_session_id"] for s in sittings) == sorted([first["id"], second["id"]])
    assert {s["display_name"] for s in sittings} == {"小明"}


def test_a_nickname_student_cannot_use_the_invite_card_for_another_class(tmp_path):
    b = Browser(tmp_path)
    first = b.class_session("302 班")
    other = b.class_session("305 班")
    b.post(method="nickname", invite_code=first["invite_code"], nickname="小明")

    refused = b.client.post("/sessions/redeem", json={"invite_code": other["invite_code"]})

    assert refused.status_code == 400
    assert "暱稱" in refused.json()["detail"]
    sittings = b.client.get("/me/sittings").json()["items"]
    assert [s["class_session_id"] for s in sittings] == [first["id"]]


def test_a_google_student_uses_the_invite_card_for_any_class(tmp_path):
    b = Browser(tmp_path)
    first = b.class_session("302 班")
    other = b.class_session("305 班")
    b.google(MING, invite_code=first["invite_code"])

    redeemed = b.client.post("/sessions/redeem", json={"invite_code": other["invite_code"]})

    assert redeemed.status_code == 200


# The Portal's sign-out does not change


def test_the_portal_sign_out_revokes_the_router_sign_in_and_names_the_google_sign_out(tmp_path):
    b = Browser(tmp_path)
    b.google(TEACHER)
    token = b.client.cookies.get(COOKIE)

    signed_out = b.client.post("/auth/logout")

    assert signed_out.json()["google_logout_url"] == "https://accounts.google.com/Logout"
    assert b.repo.authenticate_router_sign_in(token) is None
