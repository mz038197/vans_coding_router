"""`GET /oauth/logout`, the router's end-session endpoint (ADR 0114).

A Partner Service's 登出 clears its own cookie and sends the browser here. The endpoint
takes ``client_id`` and ``post_logout_redirect_uri`` and needs no ``id_token_hint``. It has
no confirmation page: the harm of a forced sign-out is one more sign-in. It ends the
browser's Router Sign-in, deletes its cookie, and sends the browser to Google's sign-out
(ADR 0111). It never returns to the website, so it does not read the two parameters.

Every website that the Router Sign-in signed in gets ``signed_out`` from the Student
Check or Teacher Classes at its next check, within 60 seconds.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.config import RouterSettings
from src.presentation.fastapi.cookie_security import serves_https
from src.presentation.fastapi.router_sign_in_cookie import router_sign_in_cookie_name
from src.presentation.fastapi.routers.portal_router import GOOGLE_LOGOUT_URL

LOGOUT_PATH = "/oauth/logout"


def create_logout_router(portal: PortalUseCase, settings: RouterSettings) -> APIRouter:
    router = APIRouter(tags=["OAuth"])
    cookie_name = router_sign_in_cookie_name(settings.public_url)
    secure_cookie = serves_https(settings.public_url.rstrip("/"))

    @router.get(LOGOUT_PATH)
    async def logout(request: Request) -> RedirectResponse:
        token = request.cookies.get(cookie_name, "")
        if token:
            portal.revoke_current_router_sign_in(token)
        response = RedirectResponse(GOOGLE_LOGOUT_URL, status_code=303, headers={"Cache-Control": "no-store"})
        response.delete_cookie(cookie_name, path="/", secure=secure_cookie, httponly=True, samesite="lax")
        return response

    return router
