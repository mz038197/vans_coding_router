"""OAuth authorization server endpoints and the Authorization Page (ADR 0094)."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from src.application.use_cases.oauth_clients import ClientRegistrationError
from src.application.use_cases.oauth_use_case import (
    AuthorizationOutcome,
    AuthorizationRequest,
    AuthorizationRequestError,
    OAuthUseCase,
    PENDING_AUTHORIZATION_TTL,
    TeacherOnlyError,
    TokenRequestError,
)
from src.infrastructure.config import RouterSettings
from src.presentation.fastapi import oauth_pages
from src.presentation.fastapi.classroom_sign_in_cookie import (
    forget_classroom_sign_ins,
    read_classroom_sign_ins,
    write_classroom_sign_ins,
)
from src.presentation.fastapi.cookie_security import serves_https
from src.presentation.fastapi.routers.portal_router import portal_session_cookie_name

logger = logging.getLogger(__name__)

PENDING_COOKIE = "vcr_oauth_pending"
GOOGLE_LOGIN_FOR_AUTHORIZE = "/auth/google/login?client=authorize"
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


def _form_page_headers(request: AuthorizationRequest, *, google: bool) -> dict[str, str]:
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
    portal_cookie = portal_session_cookie_name(settings.public_url)
    google_configured = bool(settings.auth.google_client_id and settings.auth.google_client_secret)

    def refused(error: AuthorizationRequestError) -> Response:
        if error.redirect_uri is None:
            return _html(oauth_pages.refusal_page(error.description), status_code=400)
        return _to_callback(oauth.error_redirect(error), failed=True)

    def page(request: AuthorizationRequest, *, error: str | None = None, status_code: int = 200, **fields) -> HTMLResponse:
        headers = _form_page_headers(request, google=google_configured)
        if request.is_classroom:
            content = oauth_pages.classroom_page(request, error=error, **fields)
        else:
            content = oauth_pages.teacher_page(request, error=error)
        return _html(content, status_code=status_code, headers=headers)

    def entry_page(
        http_request: Request, request: AuthorizationRequest, *, error: str | None = None, status_code: int = 200
    ) -> Response:
        """The first page of a request: the confirmation page when the browser holds a valid
        Classroom Sign-in (ADR 0108), else the normal page. A Registered Client always gets
        the confirmation page; no client skips it. The cookie is written back after the review.
        """
        if not request.is_classroom:
            name = portal_teacher_name(http_request)
            if name is None:
                return page(request, error=error, status_code=status_code)
            return _html(
                oauth_pages.teacher_confirm_page(request, name, error=error),
                status_code=status_code,
                headers=_form_page_headers(request, google=google_configured),
            )
        sealed = read_classroom_sign_ins(http_request, public_url)
        review = oauth.sign_ins.review(sealed)
        if review.offered:
            response = _html(
                oauth_pages.confirm_page(request, oauth_pages.classroom_choice_options(review.offered), error=error),
                status_code=status_code,
                headers=_form_page_headers(request, google=False),
            )
        else:
            response = page(request, error=error, status_code=status_code)
        if sealed is not None:
            write_classroom_sign_ins(response, public_url, review.cookie)
        return response

    def continue_as(http_request: Request, request: AuthorizationRequest, session_id: str) -> Response:
        """"以 … 繼續": the identity comes only from the signed cookie; the form names only the sitting."""
        if not request.is_classroom:
            return continue_as_teacher(http_request, request)
        review = oauth.sign_ins.review(read_classroom_sign_ins(http_request, public_url))
        sign_in = review.find(int(session_id)) if session_id.isdecimal() else None
        if sign_in is None:
            return entry_page(http_request, request, error="找不到這堂課的登入紀錄，請重新選擇或用邀請碼加入。", status_code=400)
        response = _to_callback(oauth.continue_with_classroom_sign_in(request, sign_in), status_code=303)
        write_classroom_sign_ins(response, public_url, review.cookie)
        return response

    def continue_as_teacher(http_request: Request, request: AuthorizationRequest) -> Response:
        """"以 王老師 繼續" for ``openid teacher``: the identity comes only from the Portal Session (ADR 0108)."""
        notice = "找不到教師的登入狀態，請用 Google 帳號登入。"
        user_id = portal_user_id(http_request)
        if user_id is None:
            return entry_page(http_request, request, error=notice, status_code=400)
        try:
            outcome = oauth.authorize_with_google_user(request, user_id, None)
        except TeacherOnlyError:
            return entry_page(http_request, request, error=notice, status_code=400)
        return _to_callback(outcome.url, status_code=303)

    def to_callback_remembering(
        http_request: Request, outcome: AuthorizationOutcome, status_code: int = 303
    ) -> Response:
        """The callback after a redeem; the browser keeps the outcome's Classroom Sign-in (ADR 0108)."""
        response = _to_callback(outcome.url, status_code=status_code)
        if outcome.sign_in is not None:
            sealed = oauth.sign_ins.remember(read_classroom_sign_ins(http_request, public_url), outcome.sign_in)
            write_classroom_sign_ins(response, public_url, sealed)
        return response

    def portal_user_id(http_request: Request) -> int | None:
        token = http_request.cookies.get(portal_cookie, "")
        if not token:
            return None
        context = oauth.portal.authenticate_portal_session(token)
        return context.user_id if context is not None else None

    def portal_teacher_name(http_request: Request) -> str | None:
        """The Display Name when the browser's Portal Session belongs to a teacher or an admin.

        Only ``openid teacher`` looks at the Portal Session; a classroom request never does (ADR 0108).
        """
        user_id = portal_user_id(http_request)
        return oauth.teacher_name(user_id) if user_id is not None else None

    def google_outcome(
        http_request: Request, request: AuthorizationRequest, user_id: int, invite_code: str
    ) -> Response:
        try:
            outcome = oauth.authorize_with_google_user(request, user_id, invite_code)
        except TeacherOnlyError as exc:
            response = _html(
                oauth_pages.teacher_only_page(request, exc.display_name, oauth.access_denied_redirect(request)),
                status_code=403,
            )
            response.delete_cookie(PENDING_COOKIE, path="/oauth")
            return response
        except ValueError as exc:
            return page(request, error=str(exc), status_code=400, invite_code=invite_code)
        response = to_callback_remembering(http_request, outcome, status_code=302)
        response.delete_cookie(PENDING_COOKIE, path="/oauth")
        return response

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
            return refused(exc)
        return entry_page(http_request, request)

    @router.post("/oauth/authorize", response_class=HTMLResponse)
    async def authorize_submit(http_request: Request):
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
        invite_code = str(form.get("invite_code") or "").strip()
        nickname = str(form.get("nickname") or "")

        if method == "continue":
            return continue_as(http_request, request, str(form.get("class_session_id") or ""))
        if method == "not_me" and not request.is_classroom:
            # A teacher's "不是我" is the normal Google sign-in; the Portal Session stays (ADR 0108).
            method = "google"
        if method == "not_me":
            # The router's "forget me" (ADR 0108): remove every Classroom Sign-in, show the normal page.
            response = page(request)
            forget_classroom_sign_ins(response, public_url)
            return response

        if method == "nickname":
            try:
                outcome = oauth.authorize_with_nickname(request, invite_code, nickname)
            except ValueError as exc:
                return page(request, error=str(exc), status_code=400, invite_code=invite_code, nickname=nickname)
            return to_callback_remembering(http_request, outcome)

        if method != "google":
            return page(request, error="請選擇加入方式。", status_code=400, invite_code=invite_code, nickname=nickname)
        if request.is_classroom and not invite_code:
            return page(request, error="請先輸入邀請碼，再改用 Google 帳號加入。", status_code=400, nickname=nickname)
        if google_configured:
            target = GOOGLE_LOGIN_FOR_AUTHORIZE
        elif settings.auth.dev_auth_enabled:
            # Local development: the Portal's development login stands in for Google.
            target = RESUME_PATH
        else:
            return page(request, error="Google 登入尚未設定。", status_code=503, invite_code=invite_code)
        response = _redirect(target, status_code=303)
        response.set_cookie(
            PENDING_COOKIE,
            oauth.seal_pending(request, invite_code if request.is_classroom else None),
            max_age=int(PENDING_AUTHORIZATION_TTL.total_seconds()),
            path="/oauth",
            httponly=True,
            samesite="lax",
            secure=secure_cookie,
        )
        return response

    @router.get(RESUME_PATH, response_class=HTMLResponse)
    async def authorize_resume(http_request: Request, login_error: str | None = None):
        pending = oauth.open_pending(http_request.cookies.get(PENDING_COOKIE))
        if pending is None:
            return _html(
                oauth_pages.refusal_page("這次授權已逾時或無效，請回到原本的應用程式重新開始。"),
                status_code=400,
            )
        request, invite_code = pending
        if login_error:
            return page(request, error=login_error, status_code=400, invite_code=invite_code)
        user_id = portal_user_id(http_request)
        if user_id is None:
            return page(request, error="Google 登入沒有完成，請再試一次。", status_code=401, invite_code=invite_code)
        return google_outcome(http_request, request, user_id, invite_code)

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
