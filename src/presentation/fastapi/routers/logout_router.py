"""`GET /oauth/logout`, the router's end-session endpoint (ADR 0114).

A Partner Service's 登出 clears its own cookie and sends the browser here. The endpoint
takes ``client_id`` and ``post_logout_redirect_uri`` and needs no ``id_token_hint``. It has
no confirmation page: the harm of a forced sign-out is one more sign-in. It ends the
browser's Router Sign-in, deletes its cookie, and returns the browser to the website's home
page, or to the Portal's signed-out screen when the two parameters name no such page. The
Google accounts in the browser stay signed in (ADR 0111, VC-325).

Every website that the Router Sign-in signed in gets ``signed_out`` from the Student
Check or Teacher Classes at its next check, within 60 seconds.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from src.application.use_cases.oauth_clients import website_home_page
from src.application.use_cases.portal_use_case import PortalUseCase
from src.infrastructure.config import RouterSettings
from src.presentation.fastapi.router_sign_in_cookie import current_token, forget_router_sign_in_cookie

LOGOUT_PATH = "/oauth/logout"
SIGNED_OUT_SCREEN_PATH = "/portal"


def create_logout_router(portal: PortalUseCase, settings: RouterSettings) -> APIRouter:
    router = APIRouter(tags=["OAuth"])
    public_url = settings.public_url

    @router.get(LOGOUT_PATH)
    async def logout(request: Request) -> RedirectResponse:
        token = current_token(request, public_url)
        if token:
            portal.revoke_current_router_sign_in(token)
        home_page = website_home_page(
            settings.oauth,
            request.query_params.get("client_id", ""),
            request.query_params.get("post_logout_redirect_uri", ""),
        )
        response = RedirectResponse(
            home_page or SIGNED_OUT_SCREEN_PATH, status_code=303, headers={"Cache-Control": "no-store"}
        )
        forget_router_sign_in_cookie(response, public_url)
        return response

    return router
