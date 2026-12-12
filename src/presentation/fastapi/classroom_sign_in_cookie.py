"""The Classroom Sign-in cookie (ADR 0108): host-only, HttpOnly, SameSite=Lax, path `/`.

Both the OAuth router and the Portal router (logout) use these helpers, so the name
and the attributes live in one place.
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import Response

from src.application.use_cases.classroom_sign_in import SealedSignIns
from src.presentation.fastapi.cookie_security import serves_https


def classroom_sign_in_cookie_name(public_url: str) -> str:
    """The Classroom Sign-in cookie; `__Host-` on HTTPS, as the Portal Session cookie."""
    if serves_https(public_url):
        return "__Host-vcr_classroom_sign_in"
    return "vcr_classroom_sign_in"


def read_classroom_sign_ins(request: Request, public_url: str) -> str | None:
    return request.cookies.get(classroom_sign_in_cookie_name(public_url))


def write_classroom_sign_ins(response: Response, public_url: str, sealed: SealedSignIns) -> None:
    """Write the cookie, or delete it when the list is empty. No Domain: host-only."""
    if sealed.value is None or sealed.expires_at is None:
        forget_classroom_sign_ins(response, public_url)
        return
    response.set_cookie(
        classroom_sign_in_cookie_name(public_url),
        sealed.value,
        expires=sealed.expires_at,
        path="/",
        httponly=True,
        samesite="lax",
        secure=serves_https(public_url),
    )


def forget_classroom_sign_ins(response: Response, public_url: str) -> None:
    """Remove every Classroom Sign-in from this browser ("不是我", Portal logout)."""
    response.delete_cookie(
        classroom_sign_in_cookie_name(public_url),
        path="/",
        httponly=True,
        samesite="lax",
        secure=serves_https(public_url),
    )
