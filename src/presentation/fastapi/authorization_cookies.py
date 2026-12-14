"""The cookies that carry one authorization request through the Sign-in Page (ADR 0113).

All of them live under ``/oauth``, so only the Authorization Page and the Sign-in Page for
an OAuth Client read them. Each is HttpOnly and lasts as long as a pending request.

- ``PENDING_COOKIE``: the sealed pending request and its id. It never goes into an address.
- ``FRESH_SIGN_IN_COOKIE``: the sealed record of the Router Sign-in that the Sign-in Page
  made for that pending request. Only the router writes it; no address parameter or form
  field can stand in for it.
- ``NOTICE_COOKIE``: the sealed note of why a Google login for the request failed, and the
  Invite Code that the person typed. The Google callback cannot read the pending request, so
  it leaves this note for the Sign-in Page to show.
"""

from __future__ import annotations

from fastapi import Request, Response

from src.application.use_cases.oauth_use_case import PENDING_AUTHORIZATION_TTL, OAuthUseCase

PENDING_COOKIE = "vcr_oauth_pending"
FRESH_SIGN_IN_COOKIE = "vcr_oauth_signed_in"
NOTICE_COOKIE = "vcr_oauth_notice"
COOKIE_PATH = "/oauth"


def set_authorization_cookie(response: Response, name: str, value: str, *, secure: bool) -> None:
    response.set_cookie(
        name,
        value,
        max_age=int(PENDING_AUTHORIZATION_TTL.total_seconds()),
        path=COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=secure,
    )


def forget_authorization_cookies(response: Response, *names: str) -> None:
    for name in names or (PENDING_COOKIE, FRESH_SIGN_IN_COOKIE, NOTICE_COOKIE):
        response.delete_cookie(name, path=COOKIE_PATH)


def set_notice(response: Response, oauth: OAuthUseCase, message: str, invite_code: str, *, secure: bool) -> None:
    set_authorization_cookie(response, NOTICE_COOKIE, oauth.seal_notice(message, invite_code), secure=secure)


def read_notice(request: Request, oauth: OAuthUseCase) -> tuple[str | None, str]:
    """The notice and the Invite Code that a failed Google login left, if any. A cookie that the router did not seal gives none."""
    return oauth.open_notice(request.cookies.get(NOTICE_COOKIE))
