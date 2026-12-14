"""The Router Sign-in cookie (ADR 0111, ADR 0113).

The browser holds only the token; the database holds its hash. The cookie keeps the
Portal Session name, so an existing sign-in continues after a deploy. It is host-only,
HttpOnly, SameSite=Lax and has no ``max_age``, so it ends when the browser closes.
"""

from __future__ import annotations

from fastapi import Request, Response

from src.presentation.fastapi.cookie_security import serves_https


def router_sign_in_cookie_name(public_url: str) -> str:
    """The Router Sign-in cookie; `__Host-` on HTTPS. It keeps the Portal Session name (ADR 0113)."""
    if serves_https(public_url):
        return "__Host-vcr_portal_session"
    return "vcr_portal_session"


def browser_description(user_agent: str) -> str:
    value = user_agent.lower()
    browser = (
        "Edge" if "edg/" in value else
        "Chrome" if "chrome/" in value else
        "Firefox" if "firefox/" in value else
        "Safari" if "safari/" in value else
        "Browser"
    )
    platform = (
        "Windows" if "windows" in value else
        "macOS" if "mac os" in value else
        "Android" if "android" in value else
        "iOS" if "iphone" in value or "ipad" in value else
        "Linux" if "linux" in value else
        "Unknown OS"
    )
    return f"{browser} on {platform}"


def request_browser_description(request: Request) -> str:
    return browser_description(request.headers.get("user-agent") or "")


def current_token(request: Request, public_url: str) -> str | None:
    return request.cookies.get(router_sign_in_cookie_name(public_url))


def forget_router_sign_in_cookie(response: Response, public_url: str) -> None:
    """Delete the Router Sign-in cookie after a Sign-out."""
    response.delete_cookie(
        router_sign_in_cookie_name(public_url),
        path="/",
        httponly=True,
        samesite="lax",
        secure=serves_https(public_url),
    )


def old_classroom_sign_in_cookie_name(public_url: str) -> str:
    """The Classroom Sign-in cookie of ADR 0108. The router never reads it (ADR 0113)."""
    if serves_https(public_url):
        return "__Host-vcr_classroom_sign_in"
    return "vcr_classroom_sign_in"


def forget_old_classroom_sign_in(response: Response, public_url: str) -> None:
    """Delete a Classroom Sign-in cookie from before ADR 0113.

    Source: VC-233 (ADR 0113). Delete this once no browser can still hold the cookie: it
    lasted until its sitting's end, so a few days after the deploy are enough.
    """
    response.delete_cookie(
        old_classroom_sign_in_cookie_name(public_url),
        path="/",
        httponly=True,
        samesite="lax",
        secure=serves_https(public_url),
    )


def set_router_sign_in_cookie(response: Response, token: str, public_url: str) -> None:
    # ADR 0111: no max_age, so the cookie ends when the browser closes.
    response.set_cookie(
        router_sign_in_cookie_name(public_url),
        token,
        httponly=True,
        samesite="lax",
        secure=serves_https(public_url),
        path="/",
    )
    response.delete_cookie("session_user_id", path="/")
