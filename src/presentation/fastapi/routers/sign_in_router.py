"""The Sign-in Page and the Google login (ADR 0113).

The Sign-in Page answers only who the person is. Its result is a Router Sign-in, and a
seat too when the person typed an Invite Code. It then returns the person to a place
from a fixed list of router paths. The request never names an address.

Portal mode (VC-231): Google, or 「用邀請碼加入」 followed by Nickname Redeem or Google.
The return place is ``/portal``.

The Google login keeps its return place in the signed Google state (``RETURN_PLACES``),
in place of the old ``oauth_client`` cookie. Each Google login asks for an account
(``prompt=select_account``, ``google_oauth.py``).
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter, Cookie, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from src.application.use_cases.portal_use_case import PortalUseCase
from src.application.use_cases.sign_in_use_case import SignInUseCase
from src.infrastructure.auth.google_oauth import GoogleOAuthService
from src.infrastructure.config import RouterSettings
from src.presentation.fastapi import oauth_pages
from src.presentation.fastapi.cookie_security import serves_https
from src.presentation.fastapi.router_sign_in_cookie import (
    current_token,
    request_browser_description,
    set_router_sign_in_cookie,
)

logger = logging.getLogger(__name__)

SIGN_IN_PATH = oauth_pages.SIGN_IN_PATH
PORTAL_PATH = "/portal"
OAUTH_AUTHORIZE_RESUME_PATH = "/oauth/authorize/resume"
GOOGLE_LOGIN_ORIGIN = "https://accounts.google.com"

# The only places that a sign-in returns to. The Google state names a key, never an address.
RETURN_PORTAL = "portal"
RETURN_AUTHORIZE = "authorize"
RETURN_PLACES = {
    RETURN_PORTAL: PORTAL_PATH,
    RETURN_AUTHORIZE: OAUTH_AUTHORIZE_RESUME_PATH,
}

STATE_COOKIE = "oauth_state"
# The Invite Code that a Portal-mode Google sign-in redeems after Google. It stays out of the address.
INVITE_COOKIE = "vcr_sign_in_invite"
_GOOGLE_COOKIE_PATH = "/auth/google"
_GOOGLE_COOKIE_AGE = 600
# The cookie that named the return place before ADR 0113. The router deletes it and never reads it.
_OLD_CLIENT_COOKIE = "oauth_client"

_PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
}


def create_sign_in_router(portal_use_case: PortalUseCase, settings: RouterSettings) -> APIRouter:
    router = APIRouter(tags=["Sign-in"])
    public_url = settings.public_url.rstrip("/")
    secure_cookie = serves_https(public_url)
    sign_ins = SignInUseCase(portal_use_case)
    google = GoogleOAuthService(
        client_id=settings.auth.google_client_id,
        client_secret=settings.auth.google_client_secret,
        redirect_uri=f"{public_url}/auth/google/callback",
        session_secret=settings.auth.session_secret,
    )

    def headers() -> dict[str, str]:
        sources = ["'self'"]
        if google.is_configured():
            sources.append(GOOGLE_LOGIN_ORIGIN)
        return {**_PAGE_HEADERS, "Content-Security-Policy": f"frame-ancestors 'none'; form-action {' '.join(sources)}"}

    def page(*, error: str | None = None, status_code: int = 200, invite_code: str = "", nickname: str = "") -> HTMLResponse:
        content = oauth_pages.sign_in_page(
            google=google.is_configured(), error=error, invite_code=invite_code, nickname=nickname
        )
        return HTMLResponse(content, status_code=status_code, headers=headers())

    def signed_in(response: Response, token: str) -> Response:
        set_router_sign_in_cookie(response, token, public_url)
        return response

    def to_google(return_to: str, invite_code: str | None, status_code: int) -> RedirectResponse:
        state = google.create_state(return_to)
        redirect = RedirectResponse(url=google.authorize_url(state), status_code=status_code, headers=_PAGE_HEADERS)
        redirect.set_cookie(
            STATE_COOKIE, state, httponly=True, samesite="lax", max_age=_GOOGLE_COOKIE_AGE, secure=secure_cookie
        )
        if invite_code:
            redirect.set_cookie(
                INVITE_COOKIE,
                invite_code,
                httponly=True,
                samesite="lax",
                max_age=_GOOGLE_COOKIE_AGE,
                secure=secure_cookie,
                path=_GOOGLE_COOKIE_PATH,
            )
        else:
            redirect.delete_cookie(INVITE_COOKIE, path=_GOOGLE_COOKIE_PATH)
        redirect.delete_cookie(_OLD_CLIENT_COOKIE)
        return redirect

    def forget_google_round_trip(response: Response) -> Response:
        response.delete_cookie(STATE_COOKIE)
        response.delete_cookie(INVITE_COOKIE, path=_GOOGLE_COOKIE_PATH)
        response.delete_cookie(_OLD_CLIENT_COOKIE)
        return response

    @router.get(SIGN_IN_PATH, response_class=HTMLResponse)
    async def sign_in_page():
        return page()

    @router.post(SIGN_IN_PATH, response_class=HTMLResponse)
    async def sign_in_submit(request: Request):
        # Another site must not sign a person in as someone else (and so sign out the current person).
        if request.headers.get("origin", "").rstrip("/") != public_url:
            return HTMLResponse(
                oauth_pages.refusal_page("不允許的請求來源。"), status_code=403, headers=headers()
            )
        form = await request.form()
        method = str(form.get("method") or "")
        invite_code = str(form.get("invite_code") or "").strip()
        nickname = str(form.get("nickname") or "")

        if method == "nickname":
            try:
                token, _ = sign_ins.sign_in_with_nickname(
                    invite_code, nickname, request_browser_description(request), current_token(request, public_url)
                )
            except ValueError as exc:
                return page(error=str(exc), status_code=400, invite_code=invite_code, nickname=nickname)
            return signed_in(RedirectResponse(PORTAL_PATH, status_code=303, headers=_PAGE_HEADERS), token)
        if method == "google":
            if not google.is_configured():
                return page(error="Google 登入尚未設定。", status_code=503, invite_code=invite_code)
            return to_google(RETURN_PORTAL, invite_code or None, status_code=303)
        return page(error="請選擇登入方式。", status_code=400, invite_code=invite_code, nickname=nickname)

    @router.get("/auth/google/login")
    async def google_login_start(client: str | None = Query(default=None)):
        """The Google login with no form. ``client=authorize`` returns to the Authorization Page."""
        if not google.is_configured():
            return Response("Google OAuth 尚未設定", status_code=503)
        return_to = RETURN_AUTHORIZE if (client or "").strip().lower() == RETURN_AUTHORIZE else RETURN_PORTAL
        return to_google(return_to, None, status_code=302)

    @router.get("/auth/google/callback")
    async def google_login_callback(
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
        oauth_state: str | None = Cookie(default=None),
    ):
        return_to = google.state_return(state) if state and state == oauth_state else None
        invite_code = request.cookies.get(INVITE_COOKIE, "") if return_to == RETURN_PORTAL else ""

        def failed(message: str) -> Response:
            if return_to == RETURN_AUTHORIZE:
                response: Response = RedirectResponse(
                    f"{OAUTH_AUTHORIZE_RESUME_PATH}?login_error={quote(message)}", status_code=302
                )
            else:
                response = page(error=message, status_code=400, invite_code=invite_code)
            return forget_google_round_trip(response)

        if error:
            return failed("Google 登入已取消")
        if not code or not state or not oauth_state:
            return failed("Google 登入參數不完整")
        if return_to is None:
            return failed("Google 登入狀態驗證失敗")
        try:
            claims = await google.exchange_code(code)
            user = portal_use_case.google_login(claims.email, claims.name, claims.google_sub)
        except ValueError as exc:
            return failed(str(exc))
        except Exception:
            logger.exception("Google login callback failed")
            return failed("Google 登入失敗，請稍後再試")

        token, _ = sign_ins.sign_in_with_google(
            int(user["id"]), request_browser_description(request), current_token(request, public_url)
        )
        response: Response = RedirectResponse(RETURN_PLACES[return_to], status_code=302)
        if invite_code:
            try:
                sign_ins.google_redeem(int(user["id"]), invite_code)
            except ValueError as exc:
                # The person is signed in; the page shows why the seat failed, with the code to fix.
                response = page(error=str(exc), status_code=400, invite_code=invite_code)
        return forget_google_round_trip(signed_in(response, token))

    return router
