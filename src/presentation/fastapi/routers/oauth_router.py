"""OAuth authorization server endpoints and the Authorization Page (ADR 0094, ADR 0113).

The Authorization Page does not sign a person in. It checks the request first; a request
that fails the check is refused as before and never reaches the Sign-in Page. When no
Router Sign-in can serve the request, the page keeps the request in the pending cookie and
sends the person to the Sign-in Page (``/oauth/signin``). After a sign-in there, the resume
step sends the result straight to the client, but only when the browser's current Router
Sign-in is the one that the Sign-in Page made for this pending request. The pending request
is then deleted, so it is used once.

A Router Sign-in that existed before the request always meets the confirmation page, for
every OAuth Client. A student request offers one 「以 … 繼續」 for each student Standing,
「用其他邀請碼」 and 「不是我」; a teacher request offers 「以 王老師 繼續」 and 「不是我」 when the
user has a teacher or admin Standing. 「不是我」 is a Sign-out (ADR 0114) with no Google
sign-out, then the Sign-in Page for the same request. The old Classroom Sign-in cookie is
never read; each answer deletes it.
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from src.application.use_cases.oauth_clients import ClientRegistrationError
from src.application.use_cases.oauth_use_case import (
    AuthorizationRequest,
    AuthorizationRequestError,
    NoStudentStandingError,
    OAuthUseCase,
    TeacherOnlyError,
    TokenRequestError,
)
from src.infrastructure.config import RouterSettings
from src.presentation.fastapi import oauth_pages
from src.presentation.fastapi.authorization_cookies import (
    FRESH_SIGN_IN_COOKIE,
    PENDING_COOKIE,
    forget_authorization_cookies,
    set_authorization_cookie,
    set_notice,
)
from src.presentation.fastapi.cookie_security import serves_https
from src.presentation.fastapi.router_sign_in_cookie import (
    forget_old_classroom_sign_in,
    forget_router_sign_in_cookie,
    old_classroom_sign_in_cookie_name,
    router_sign_in_cookie_name,
)

logger = logging.getLogger(__name__)

RESUME_PATH = "/oauth/authorize/resume"

_PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'; form-action 'self'",
    "Referrer-Policy": "same-origin",
}
_TOKEN_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


GOOGLE_LOGIN_ORIGIN = "https://accounts.google.com"


def _is_web_callback(url: str) -> bool:
    """True when ``url`` is a web address (http or https, any letter case)."""
    return urlsplit(url).scheme.lower() in ("http", "https")


def _callback_source(url: str) -> str:
    """CSP source that matches a redirect to ``url``.

    Chrome does not match a host source of a custom scheme such as
    ``vscode://publisher.extension``, so a custom scheme gets a scheme source.
    """
    parts = urlsplit(url)
    if _is_web_callback(url):
        return f"{parts.scheme}://{parts.netloc}"
    return f"{parts.scheme}:"


def form_page_headers(request: AuthorizationRequest, *, google: bool) -> dict[str, str]:
    """Headers for a page whose form starts a redirect chain.

    Chrome enforces ``form-action`` on every redirect after a submit, so the
    page must allow where the chain legitimately ends: Google's login (when
    configured) and the client's own, already-validated redirect URI.
    """
    sources = ["'self'"]
    if google:
        sources.append(GOOGLE_LOGIN_ORIGIN)
    sources.append(_callback_source(request.redirect_uri))
    return {
        **_PAGE_HEADERS,
        "Content-Security-Policy": f"frame-ancestors 'none'; form-action {' '.join(sources)}",
    }


def _html(content: str, status_code: int = 200, headers: dict[str, str] | None = None) -> HTMLResponse:
    return HTMLResponse(content, status_code=status_code, headers=headers or _PAGE_HEADERS)


def _redirect(url: str, status_code: int = 302) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=status_code, headers=_PAGE_HEADERS)


def _shows_return_page(url: str) -> bool:
    """A callback that is not a web address (an editor link) gets the Return Page.

    The decision depends only on the scheme, so a new editor client needs no code change.
    """
    return not _is_web_callback(url)


def _to_callback(url: str, status_code: int = 302, *, failed: bool = False) -> Response:
    """Hand a result to the client's callback.

    A web callback gets a direct redirect. An editor callback gets the Return Page
    as the direct 200 response, so the code never appears in the tab's address.
    ``failed`` marks a callback that carries an error: the page then shows the error variant.
    """
    if _shows_return_page(url):
        return _html(oauth_pages.return_page(url, failed=failed))
    return _redirect(url, status_code=status_code)


def create_oauth_router(oauth: OAuthUseCase, settings: RouterSettings) -> APIRouter:
    router = APIRouter(tags=["OAuth"])
    public_url = settings.public_url.rstrip("/")
    secure_cookie = serves_https(public_url)
    portal_cookie = router_sign_in_cookie_name(settings.public_url)
    old_classroom_cookie = old_classroom_sign_in_cookie_name(settings.public_url)
    google_configured = bool(settings.auth.google_client_id and settings.auth.google_client_secret)

    def refused(error: AuthorizationRequestError) -> Response:
        if error.redirect_uri is None:
            return _html(oauth_pages.refusal_page(error.description), status_code=400)
        return _to_callback(oauth.error_redirect(error), failed=True)

    def to_sign_in(request: AuthorizationRequest, *, notice: str | None = None, invite_code: str = "") -> Response:
        """Keep the request in a new pending cookie and open the Sign-in Page for it (ADR 0113).

        Each call makes a new pending id, so a Sign-in Page form of an older request is refused.
        """
        _pending, sealed = oauth.start_pending(request)
        response = _redirect(oauth_pages.AUTHORIZE_SIGN_IN_PATH, status_code=303)
        forget_authorization_cookies(response)
        set_authorization_cookie(response, PENDING_COOKIE, sealed, secure=secure_cookie)
        if notice:
            set_notice(response, oauth, notice, invite_code, secure=secure_cookie)
        return response

    def entry_page(
        http_request: Request, request: AuthorizationRequest, *, error: str | None = None, status_code: int = 200
    ) -> Response:
        """The first page of a request that the browser did not just sign in for (ADR 0113).

        A Router Sign-in gets the confirmation page, for every OAuth Client: a student request
        always, a teacher request when its user has a teacher or admin Standing. A teacher or
        admin Standing is never offered for a student request. Any other request goes to the
        Sign-in Page, which shows ``error``.
        """
        context = current_router_sign_in(http_request)
        if not request.is_student:
            name = oauth.teacher_name(context.user_id) if context is not None else None
            if name is None:
                return to_sign_in(request, notice=error)
            return _html(
                oauth_pages.teacher_confirm_page(request, name, error=error),
                status_code=status_code,
                headers=form_page_headers(request, google=google_configured),
            )
        if context is None:
            return to_sign_in(request, notice=error)
        page = oauth_pages.student_confirm_page(
            request, oauth.student_choices(context.user_id), oauth.display_name(context.user_id), error=error
        )
        return _html(page, status_code=status_code, headers=form_page_headers(request, google=False))

    def continue_as(http_request: Request, request: AuthorizationRequest, session_id: str) -> Response:
        """"以 … 繼續": the user comes only from the Router Sign-in; the form names only the sitting."""
        if not request.is_student:
            return continue_as_teacher(http_request, request)
        context = current_router_sign_in(http_request)
        if context is None:
            return to_sign_in(request)
        try:
            if not session_id.isdecimal():
                raise NoStudentStandingError("找不到這堂課的座位，請重新選擇或用其他邀請碼加入。")
            url = oauth.continue_as_student(
                request, context.user_id, int(session_id), context.sign_in_method, context.sign_in_id
            )
        except NoStudentStandingError as exc:
            return entry_page(http_request, request, error=str(exc), status_code=400)
        return _to_callback(url, status_code=303)

    def not_me(http_request: Request, request: AuthorizationRequest) -> Response:
        """「不是我」: a Sign-out with no Google sign-out, then the Sign-in Page for the same request (ADR 0113)."""
        token = http_request.cookies.get(portal_cookie, "")
        if token:
            oauth.portal.revoke_current_router_sign_in(token, reason="not_me")
        response = to_sign_in(request)
        forget_router_sign_in_cookie(response, public_url)
        return response

    def continue_as_teacher(http_request: Request, request: AuthorizationRequest) -> Response:
        """"以 王老師 繼續" for ``openid teacher``: the identity comes only from the Router Sign-in (ADR 0108)."""
        context = current_router_sign_in(http_request)
        if context is None:
            return to_sign_in(request)
        try:
            url = oauth.authorize_teacher(request, context.user_id, context.sign_in_id)
        except TeacherOnlyError:
            return to_sign_in(request)
        return _to_callback(url, status_code=303)

    def without_old_cookie(http_request: Request, response: Response) -> Response:
        """Delete the Classroom Sign-in cookie of ADR 0108 when the browser still sends it."""
        if old_classroom_cookie in http_request.cookies:
            forget_old_classroom_sign_in(response, public_url)
        return response

    def current_router_sign_in(http_request: Request):
        token = http_request.cookies.get(portal_cookie, "")
        if not token:
            return None
        return oauth.portal.authenticate_router_sign_in(token)

    def current_user_id(http_request: Request) -> int | None:
        context = current_router_sign_in(http_request)
        return context.user_id if context is not None else None

    @router.get("/.well-known/oauth-authorization-server")
    @router.get("/.well-known/openid-configuration")
    async def discovery():
        return JSONResponse(oauth.discovery(), headers={"Access-Control-Allow-Origin": "*"})

    @router.post("/oauth/register")
    async def register(http_request: Request):
        try:
            metadata = await http_request.json()
        except ValueError:
            metadata = None
        try:
            answer = oauth.register_client(metadata)
        except ClientRegistrationError as exc:
            return JSONResponse(
                {"error": exc.error, "error_description": exc.description},
                status_code=400,
                headers=_TOKEN_HEADERS,
            )
        return JSONResponse(answer, status_code=201, headers=_TOKEN_HEADERS)

    @router.get("/oauth/jwks")
    async def jwks():
        return JSONResponse(oauth.jwks(), headers={"Access-Control-Allow-Origin": "*"})

    @router.get("/oauth/authorize", response_class=HTMLResponse)
    async def authorize_page(http_request: Request):
        try:
            request = oauth.parse_authorization_request(http_request.query_params.multi_items())
        except AuthorizationRequestError as exc:
            return without_old_cookie(http_request, refused(exc))
        return without_old_cookie(http_request, entry_page(http_request, request))

    @router.post("/oauth/authorize", response_class=HTMLResponse)
    async def authorize_submit(http_request: Request):
        """The confirmation page's buttons. Nickname Redeem and Google are on the Sign-in Page."""
        return without_old_cookie(http_request, await confirmation_button(http_request))

    async def confirmation_button(http_request: Request) -> Response:
        if http_request.headers.get("origin", "").rstrip("/") != public_url:
            return _html(oauth_pages.refusal_page("不允許的請求來源。"), status_code=403)
        form = await http_request.form()
        try:
            request = oauth.parse_authorization_request(
                [(k, v) for k, v in form.multi_items() if isinstance(v, str)]
            )
        except AuthorizationRequestError as exc:
            return refused(exc)
        method = str(form.get("method") or "")
        if method == "continue":
            return continue_as(http_request, request, str(form.get("class_session_id") or ""))
        if method == "not_me":
            return not_me(http_request, request)
        if method == "other_invite" and request.is_student:
            # 「用其他邀請碼」: the Sign-in Page for the same request, with the Router Sign-in kept.
            return to_sign_in(request)
        return _html(oauth_pages.refusal_page("請選擇加入方式。"), status_code=400)

    @router.get(RESUME_PATH, response_class=HTMLResponse)
    async def authorize_resume(http_request: Request):
        """Back from the Sign-in Page: a fresh sign-in for this request goes straight to the client.

        The router decides it from its own sealed cookies and the browser's Router Sign-in,
        never from the address or a form. Any other visit starts the request again.
        """
        return without_old_cookie(http_request, resumed(http_request))

    def resumed(http_request: Request) -> Response:
        pending = oauth.open_pending(http_request.cookies.get(PENDING_COOKIE))
        if pending is None:
            return _html(
                oauth_pages.refusal_page("這次授權已逾時或無效，請回到原本的應用程式重新開始。"),
                status_code=400,
            )
        request = pending.request
        fresh = oauth.open_fresh_sign_in(http_request.cookies.get(FRESH_SIGN_IN_COOKIE))
        context = current_router_sign_in(http_request)
        if (
            fresh is None
            or fresh.pending_id != pending.pending_id
            or context is None
            or context.sign_in_id != fresh.sign_in_id
        ):
            return entry_page(http_request, request)
        try:
            url = oauth.finish_fresh_sign_in(request, context.user_id, fresh)
        except TeacherOnlyError as exc:
            response: Response = _html(
                oauth_pages.teacher_only_page(request, exc.display_name, oauth.access_denied_redirect(request)),
                status_code=403,
            )
        except ValueError as exc:
            return to_sign_in(request, notice=str(exc))
        else:
            response = _to_callback(url)
        # The pending request is used once (ADR 0113).
        forget_authorization_cookies(response)
        return response

    @router.post("/oauth/token")
    async def token(http_request: Request):
        form = await http_request.form()
        fields: dict[str, str] = {}
        for name, value in form.multi_items():
            if not isinstance(value, str):
                continue
            if name in fields:
                return _token_error(TokenRequestError("invalid_request", f"repeated parameter: {name}"))
            fields[name] = value
        try:
            answer = oauth.exchange(fields, http_request.headers.get("authorization"))
        except TokenRequestError as exc:
            return _token_error(exc)
        return JSONResponse(answer, headers=_TOKEN_HEADERS)

    return router


def _token_error(exc: TokenRequestError) -> JSONResponse:
    headers = dict(_TOKEN_HEADERS)
    if exc.status_code == 401:
        headers["WWW-Authenticate"] = 'Basic realm="oauth"'
    return JSONResponse(
        {"error": exc.error, "error_description": exc.description},
        status_code=exc.status_code,
        headers=headers,
    )
