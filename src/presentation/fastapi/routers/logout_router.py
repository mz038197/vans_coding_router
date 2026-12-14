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
from src.infrastructure.auth.google_oauth import GOOGLE_LOGOUT_URL
from src.infrastructure.config import RouterSettings
from src.presentation.fastapi.router_sign_in_cookie import current_token, forget_router_sign_in_cookie

LOGOUT_PATH = "/oauth/logout"


def create_logout_router(portal: PortalUseCase, settings: RouterSettings) -> APIRouter:
    router = APIRouter(tags=["OAuth"])
    public_url = settings.public_url

    @router.get(LOGOUT_PATH)
    async def logout(request: Request) -> RedirectResponse:
        token = current_token(request, public_url)
        if token:
            portal.revoke_current_router_sign_in(token)
        response = RedirectResponse(GOOGLE_LOGOUT_URL, status_code=303, headers={"Cache-Control": "no-store"})
        forget_router_sign_in_cookie(response, public_url)
        return response

    return router
