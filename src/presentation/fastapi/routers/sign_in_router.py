"""The Sign-in Page and the Google login (ADR 0113).

The Sign-in Page answers only who the person is. Its result is a Router Sign-in, and a
seat too when the person typed an Invite Code. It then returns the person to a place
from a fixed list of router paths. The request never names an address.

Three modes, set by the place that sent the person:

- **Portal mode** (``/signin``, VC-231): 「用邀請碼加入」 with Nickname Redeem, and one
  Google button (VC-249). Google with an Invite Code also takes the seat; with no code it
  only signs in. The return place is ``/portal``.
- **student mode** and **teacher mode** (``/oauth/signin``, VC-232): the Authorization Page
  sent the person for one pending request, and the request's scope sets the mode. Student
  mode offers the Invite Code, then Nickname Redeem or Google; Google also needs the
  Invite Code. Teacher mode offers only Google. The page names the OAuth Client and what it gets. Each form carries the id of the
  pending request, and a post with another id is refused. After the sign-in, the router
  records the new Router Sign-in for that pending request and returns to the Authorization
  Page's resume step. A person who is already signed in (「用其他邀請碼」, VC-233) may also
  take the seat as that user, with no Google and no nickname (``method=current``); a
  nickname student does so only in the own Class.

The Google login keeps its return place in the signed Google state (``RETURN_PLACES``),
in place of the old ``oauth_client`` cookie. For the Authorization Page, the state also
names the pending request. Each Google login asks for an account
(``prompt=select_account``, ``google_oauth.py``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import APIRouter, Cookie, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from src.application.use_cases.oauth_use_case import FreshSignIn, OAuthUseCase, PendingAuthorization
from src.application.use_cases.portal_use_case import PortalUseCase
from src.application.use_cases.sign_in_use_case import Seat, SignedIn, SignInUseCase
from src.domain.entities.auth import SIGN_IN_GOOGLE, SIGN_IN_NICKNAME
from src.infrastructure.auth.google_oauth import GoogleOAuthService
from src.infrastructure.config import RouterSettings
from src.presentation.fastapi import oauth_pages
from src.presentation.fastapi.authorization_cookies import (
    FRESH_SIGN_IN_COOKIE,
    NOTICE_COOKIE,
    PENDING_COOKIE,
    forget_authorization_cookies,
    read_notice,
    set_authorization_cookie,
    set_notice,
)
from src.presentation.fastapi.cookie_security import serves_https
from src.presentation.fastapi.router_sign_in_cookie import (
    current_token,
    request_browser_description,
    set_router_sign_in_cookie,
)
from src.presentation.fastapi.routers.oauth_router import form_page_headers
from src.presentation.fastapi.routers.portal_router import is_loopback_host

logger = logging.getLogger(__name__)

SIGN_IN_PATH = oauth_pages.SIGN_IN_PATH
AUTHORIZE_SIGN_IN_PATH = oauth_pages.AUTHORIZE_SIGN_IN_PATH
PORTAL_PATH = "/portal"
OAUTH_AUTHORIZE_RESUME_PATH = "/oauth/authorize/resume"
GOOGLE_LOGIN_ORIGIN = "https://accounts.google.com"

# The only places that a sign-in returns to. The Google state names a key, never an address.
# For the Authorization Page the key is "authorize.<pending id>".
RETURN_PORTAL = "portal"
RETURN_AUTHORIZE = "authorize"
RETURN_PLACES = {
    RETURN_PORTAL: PORTAL_PATH,
    RETURN_AUTHORIZE: OAUTH_AUTHORIZE_RESUME_PATH,
}

STATE_COOKIE = "oauth_state"
# The Invite Code that a Google sign-in (Portal mode or student mode) redeems after Google. It stays out of the address.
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


def _refusal(message: str, status_code: int = 400) -> HTMLResponse:
    return HTMLResponse(oauth_pages.refusal_page(message), status_code=status_code, headers=_PAGE_HEADERS)


_PENDING_GONE = "這次授權已逾時或無效，請回到原本的應用程式重新開始。"
_OTHER_PENDING = "這個登入頁屬於另一個授權請求，請回到原本的應用程式重新開始。"
_OTHER_ORIGIN = "不允許的請求來源。"


def _from_other_site(request: Request, public_url: str) -> bool:
    """A post from another site. It must not sign a person in as someone else (and so sign out the current person)."""
    return request.headers.get("origin", "").rstrip("/") != public_url


def _sign_in_with_nickname(
    sign_ins: SignInUseCase, request: Request, public_url: str, invite_code: str, nickname: str
) -> SignedIn:
    """Nickname Redeem, then a new Router Sign-in for this browser. A refusal raises ValueError with its notice."""
    return sign_ins.sign_in_with_nickname(
        invite_code, nickname, request_browser_description(request), current_token(request, public_url)
    )


def _fresh_sign_in(pending_id: str, sign_in_id: int, seat: Seat | None, sign_in_method: str) -> FreshSignIn:
    """The Router Sign-in that the Sign-in Page made for one pending request; for a student, also the seat and the method."""
    return FreshSignIn(
        pending_id=pending_id,
        sign_in_id=sign_in_id,
        class_session_id=seat.class_session_id if seat else None,
        sign_in_method=sign_in_method if seat else None,
    )


def create_sign_in_router(
    portal_use_case: PortalUseCase, settings: RouterSettings, oauth: OAuthUseCase | None = None
) -> APIRouter:
    """The Sign-in Page. Without ``oauth`` it serves only Portal mode."""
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

    def page(
        *,
        error: str | None = None,
        status_code: int = 200,
        invite_code: str = "",
        nickname: str = "",
        expired: bool = False,
    ) -> HTMLResponse:
        content = oauth_pages.sign_in_page(
            google=google.is_configured(), error=error, invite_code=invite_code, nickname=nickname, expired=expired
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
    async def sign_in_page(expired: str | None = None):
        # The Portal comes here with ?expired=1 after it ends (VC-261). The value is only a
        # switch: the page shows nothing from the address, and the return place stays /portal.
        return page(expired=expired == "1")

    @router.post(SIGN_IN_PATH, response_class=HTMLResponse)
    async def sign_in_submit(request: Request):
        if _from_other_site(request, public_url):
            return HTMLResponse(oauth_pages.refusal_page(_OTHER_ORIGIN), status_code=403, headers=headers())
        form = await request.form()
        method = str(form.get("method") or "")
        invite_code = str(form.get("invite_code") or "").strip()
        nickname = str(form.get("nickname") or "")

        if method == "nickname":
            try:
                signed = _sign_in_with_nickname(sign_ins, request, public_url, invite_code, nickname)
            except ValueError as exc:
                return page(error=str(exc), status_code=400, invite_code=invite_code, nickname=nickname)
            return signed_in(RedirectResponse(PORTAL_PATH, status_code=303, headers=_PAGE_HEADERS), signed.token)
        if method == "google":
            if not google.is_configured():
                return page(error="Google 登入尚未設定。", status_code=503, invite_code=invite_code)
            return to_google(RETURN_PORTAL, invite_code or None, status_code=303)
        return page(error="請選擇登入方式。", status_code=400, invite_code=invite_code, nickname=nickname)

    @router.get("/auth/google/login")
    async def google_login_start():
        """The Google login with no form; it returns to the Portal.

        The Authorization Page's Google login starts on its Sign-in Page, which names the pending request.
        """
        if not google.is_configured():
            return Response("Google OAuth 尚未設定", status_code=503)
        return to_google(RETURN_PORTAL, None, status_code=302)

    if oauth is not None:
        _add_authorize_modes(router, oauth, portal_use_case, settings, sign_ins, google, to_google)

    @router.get("/auth/google/callback")
    async def google_login_callback(
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
        oauth_state: str | None = Cookie(default=None),
    ):
        key = google.state_return(state) if state and state == oauth_state else None
        return_to, _, pending_id = (key or "").partition(".")
        if return_to not in RETURN_PLACES or (return_to == RETURN_AUTHORIZE and (oauth is None or not pending_id)):
            return_to = ""
        invite_code = request.cookies.get(INVITE_COOKIE, "") if return_to else ""

        def to_authorize_sign_in(message: str) -> Response:
            """The Sign-in Page of the pending request, with the notice; the callback cannot read the request."""
            response = RedirectResponse(AUTHORIZE_SIGN_IN_PATH, status_code=302, headers=_PAGE_HEADERS)
            assert oauth is not None
            set_notice(response, oauth, message, invite_code, secure=secure_cookie)
            return response

        def failed(message: str) -> Response:
            if return_to == RETURN_AUTHORIZE:
                response: Response = to_authorize_sign_in(message)
            else:
                response = page(error=message, status_code=400, invite_code=invite_code)
            return forget_google_round_trip(response)

        if error:
            return failed("Google 登入已取消")
        if not code or not state or not oauth_state:
            return failed("Google 登入參數不完整")
        if not return_to:
            return failed("Google 登入狀態驗證失敗")
        try:
            claims = await google.exchange_code(code)
            user = portal_use_case.google_login(
                claims.email, claims.name, claims.google_sub, claims.picture_url
            )
        except ValueError as exc:
            return failed(str(exc))
        except Exception:
            logger.exception("Google login callback failed")
            return failed("Google 登入失敗，請稍後再試")

        signed = sign_ins.sign_in_with_google(
            int(user["id"]), request_browser_description(request), current_token(request, public_url)
        )
        if return_to == RETURN_AUTHORIZE:
            response = authorize_after_google(signed, pending_id, invite_code, to_authorize_sign_in)
        else:
            response = RedirectResponse(RETURN_PLACES[return_to], status_code=302)
            if invite_code:
                try:
                    sign_ins.google_redeem(int(user["id"]), invite_code)
                except ValueError as exc:
                    # The person is signed in; the page shows why the seat failed, with the code to fix.
                    response = page(error=str(exc), status_code=400, invite_code=invite_code)
        return forget_google_round_trip(signed_in(response, signed.token))

    def authorize_after_google(signed: SignedIn, pending_id: str, invite_code: str, to_authorize_sign_in) -> Response:
        """Record the new Router Sign-in for the pending request, with the seat for a student."""
        assert oauth is not None
        seat = None
        if invite_code:
            try:
                seat = sign_ins.google_redeem(signed.router_sign_in.user_id, invite_code)
            except ValueError as exc:
                # The person is signed in; the Sign-in Page shows why the seat failed.
                return to_authorize_sign_in(str(exc))
        fresh = _fresh_sign_in(pending_id, signed.router_sign_in.sign_in_id, seat, SIGN_IN_GOOGLE)
        response = RedirectResponse(OAUTH_AUTHORIZE_RESUME_PATH, status_code=302, headers=_PAGE_HEADERS)
        set_authorization_cookie(response, FRESH_SIGN_IN_COOKIE, oauth.seal_fresh_sign_in(fresh), secure=secure_cookie)
        return response

    return router


def _add_authorize_modes(
    router: APIRouter,
    oauth: OAuthUseCase,
    portal_use_case: PortalUseCase,
    settings: RouterSettings,
    sign_ins: SignInUseCase,
    google: GoogleOAuthService,
    to_google: Callable[[str, str | None, int], RedirectResponse],
) -> None:
    """The Sign-in Page in student mode and teacher mode, for one pending authorization request (ADR 0113)."""

    public_url = settings.public_url.rstrip("/")
    secure_cookie = serves_https(public_url)

    def dev_google(request: Request) -> bool:
        """Local development: the Portal's development login stands in for Google, only on loopback (as on the Portal)."""
        return (
            not google.is_configured()
            and settings.auth.dev_auth_enabled
            and is_loopback_host(request.url.hostname)
        )

    def current_sign_in(request: Request):
        return portal_use_case.authenticate_router_sign_in(current_token(request, public_url) or "")

    def page(
        pending: PendingAuthorization,
        request: Request,
        *,
        error: str | None = None,
        status_code: int = 200,
        invite_code: str = "",
        nickname: str = "",
    ) -> HTMLResponse:
        context = current_sign_in(request) if pending.request.is_student else None
        content = oauth_pages.authorize_sign_in_page(
            pending.request,
            pending.pending_id,
            google=google.is_configured() or dev_google(request),
            error=error,
            invite_code=invite_code,
            nickname=nickname,
            signed_in_as=oauth.display_name(context.user_id) if context is not None else None,
        )
        headers = form_page_headers(pending.request, google=google.is_configured())
        return HTMLResponse(content, status_code=status_code, headers=headers)

    def back_to_authorize(fresh: FreshSignIn, token: str | None = None) -> Response:
        response = RedirectResponse(OAUTH_AUTHORIZE_RESUME_PATH, status_code=303, headers=_PAGE_HEADERS)
        if token is not None:
            set_router_sign_in_cookie(response, token, public_url)
        set_authorization_cookie(response, FRESH_SIGN_IN_COOKIE, oauth.seal_fresh_sign_in(fresh), secure=secure_cookie)
        return response

    @router.get(AUTHORIZE_SIGN_IN_PATH, response_class=HTMLResponse)
    async def authorize_sign_in_page(request: Request):
        pending = oauth.open_pending(request.cookies.get(PENDING_COOKIE))
        if pending is None:
            return _refusal(_PENDING_GONE)
        notice, invite_code = read_notice(request, oauth)
        response = page(pending, request, error=notice, status_code=400 if notice else 200, invite_code=invite_code)
        if notice:
            forget_authorization_cookies(response, NOTICE_COOKIE)
        return response

    @router.post(AUTHORIZE_SIGN_IN_PATH, response_class=HTMLResponse)
    async def authorize_sign_in_submit(request: Request):
        if _from_other_site(request, public_url):
            return _refusal(_OTHER_ORIGIN, status_code=403)
        pending = oauth.open_pending(request.cookies.get(PENDING_COOKIE))
        if pending is None:
            return _refusal(_PENDING_GONE)
        form = await request.form()
        # The form belongs to one pending request; another tab may have started another one.
        if str(form.get("pending") or "") != pending.pending_id:
            return _refusal(_OTHER_PENDING)
        method = str(form.get("method") or "")
        invite_code = str(form.get("invite_code") or "").strip()
        nickname = str(form.get("nickname") or "")
        is_student = pending.request.is_student

        if method == "nickname" and is_student:
            try:
                signed = _sign_in_with_nickname(sign_ins, request, public_url, invite_code, nickname)
            except ValueError as exc:
                return page(pending, request, error=str(exc), status_code=400, invite_code=invite_code, nickname=nickname)
            fresh = _fresh_sign_in(pending.pending_id, signed.router_sign_in.sign_in_id, signed.seat, SIGN_IN_NICKNAME)
            return back_to_authorize(fresh, signed.token)
        if method == "current" and is_student:
            return seat_for_current_sign_in(request, pending, invite_code)
        if method != "google":
            return page(pending, request, error="請選擇加入方式。", status_code=400, invite_code=invite_code, nickname=nickname)
        if is_student and not invite_code:
            return page(pending, request, error="請先輸入邀請碼，再用 Google 帳號加入。", status_code=400, nickname=nickname)
        if google.is_configured():
            return to_google(f"{RETURN_AUTHORIZE}.{pending.pending_id}", invite_code if is_student else None, 303)
        if dev_google(request):
            return dev_google_sign_in(request, pending, invite_code)
        return page(pending, request, error="Google 登入尚未設定。", status_code=503, invite_code=invite_code)

    def seat_for_current_sign_in(request: Request, pending: PendingAuthorization, invite_code: str) -> Response:
        """「以 小明 加入」: the signed-in user takes the seat, with no Google and no nickname (ADR 0113).

        The person acted on this page, which names the client, so the result goes straight back.
        """
        context = current_sign_in(request)
        if context is None:
            return page(pending, request, error="你目前沒有登入，請用暱稱或 Google 帳號加入。", status_code=401, invite_code=invite_code)
        try:
            seat = sign_ins.seat_for_current_sign_in(context, invite_code)
        except ValueError as exc:
            return page(pending, request, error=str(exc), status_code=400, invite_code=invite_code)
        return back_to_authorize(_fresh_sign_in(pending.pending_id, context.sign_in_id, seat, context.sign_in_method))

    def dev_google_sign_in(request: Request, pending: PendingAuthorization, invite_code: str) -> Response:
        """Local development only: the development login's Router Sign-in stands in for Google."""
        context = current_sign_in(request)
        if context is None:
            return page(pending, request, error="Google 登入沒有完成，請再試一次。", status_code=401, invite_code=invite_code)
        seat = None
        if pending.request.is_student:
            try:
                seat = sign_ins.google_redeem(context.user_id, invite_code)
            except ValueError as exc:
                return page(pending, request, error=str(exc), status_code=400, invite_code=invite_code)
        return back_to_authorize(_fresh_sign_in(pending.pending_id, context.sign_in_id, seat, SIGN_IN_GOOGLE))
