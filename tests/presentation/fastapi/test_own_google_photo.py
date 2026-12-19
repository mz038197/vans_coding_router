"""The Google photo address (ADR 0116): each Google login keeps it, and only the person gets it."""

from unittest.mock import AsyncMock, patch

import pytest

from src.infrastructure.auth.google_oauth import GoogleOAuthService, GoogleUserClaims
from tests.presentation.fastapi.test_sign_in_page import Browser

PHOTO = "https://photos.example.com/ming.png"


def _claims(picture: str | None, email: str = "ming@example.com") -> GoogleUserClaims:
    return GoogleUserClaims(email=email, name="王小明", google_sub="sub-ming", picture_url=picture)


def _own_photo(b: Browser) -> str | None:
    return b.client.get("/auth/me").json()["picture_url"]


def test_a_person_gets_the_own_photo_address_after_a_google_login(tmp_path):
    b = Browser(tmp_path)
    b.google(_claims(PHOTO))
    assert _own_photo(b) == PHOTO


def test_the_next_google_login_replaces_the_address(tmp_path):
    b = Browser(tmp_path)
    b.google(_claims(PHOTO))
    b.google(_claims("https://photos.example.com/new.png"))
    assert _own_photo(b) == "https://photos.example.com/new.png"


def test_a_google_login_without_a_photo_keeps_the_saved_address(tmp_path):
    b = Browser(tmp_path)
    b.google(_claims(PHOTO))
    b.google(_claims(None))
    assert _own_photo(b) == PHOTO


@pytest.mark.parametrize("address", ["http://photos.example.com/a.png", "javascript:alert(1)", "data:image/png;base64,AA", ""])
def test_the_router_keeps_only_an_https_address(tmp_path, address):
    b = Browser(tmp_path)
    b.google(_claims(PHOTO))
    b.google(_claims(address))
    assert _own_photo(b) == PHOTO


def test_a_nickname_student_has_no_photo(tmp_path):
    b = Browser(tmp_path)
    b.post(method="nickname", invite_code=b.class_session()["invite_code"], nickname="小明")
    assert _own_photo(b) is None


def test_an_admin_never_gets_the_photo_address_of_a_user(tmp_path):
    student = Browser(tmp_path)
    student.google(_claims(PHOTO))
    student_id = student.signed_in_user_id()
    admin = Browser(tmp_path)
    admin.google(_claims(None, email="admin@school.edu"))

    listing = admin.client.get("/admin/users")
    changed = admin.client.patch(f"/admin/users/{student_id}", json={"status": "active"})
    unchanged = admin.client.patch(f"/admin/users/{student_id}", json={})

    for answer in (listing, changed, unchanged):
        assert answer.status_code == 200
        assert "ming@example.com" in answer.text
        assert "picture_url" not in answer.text and PHOTO not in answer.text


def test_the_development_login_answer_has_no_photo_address(tmp_path):
    b = Browser(tmp_path, google=False)
    b.repo.upsert_google_user("ming@example.com", "王小明", picture_url=PHOTO)
    with patch("src.presentation.fastapi.routers.portal_router.is_loopback_host", return_value=True):
        answer = b.client.post("/auth/google", json={"email": "ming@example.com", "name": "王小明"})
    assert answer.status_code == 200
    assert PHOTO not in answer.text


class _TokenAnswer:
    def raise_for_status(self):
        return None

    def json(self):
        return {"id_token": "signed"}


@pytest.mark.asyncio
@pytest.mark.parametrize("picture", [PHOTO, None])
async def test_the_photo_address_comes_from_the_picture_claim(picture):
    service = GoogleOAuthService(client_id="gid", client_secret="s", redirect_uri="http://testserver/cb", session_secret="x")
    claims = {"sub": "1", "email": "ming@example.com", "email_verified": True, "name": "王小明"}
    if picture:
        claims["picture"] = picture
    with (
        patch("httpx.AsyncClient.post", new=AsyncMock(return_value=_TokenAnswer())),
        patch("src.infrastructure.auth.google_oauth.id_token.verify_oauth2_token", return_value=claims),
    ):
        assert (await service.exchange_code("code")).picture_url == picture
