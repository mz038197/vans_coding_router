from pathlib import Path
import logging
from datetime import UTC, datetime
from ipaddress import ip_address

from typing import Any

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel

from src.application.use_cases.portal_use_case import PortalUseCase
from src.domain.entities.auth import SIGN_IN_NICKNAME
from src.domain.errors import ApiKeyExpiredError, ApiKeyNotStartedError, MissingTargetError, QuarantineReleaseCooldownError
from src.domain.log_resource_type import public_log_resource_types
from src.infrastructure.auth.client_api_key import normalize_api_key
from src.infrastructure.auth.google_oauth import GoogleOAuthService
from src.infrastructure.config import RouterSettings
from src.domain.decision_model import DECISION_MODEL_UNCHANGED
from src.domain.classroom_model_choice import AUTOMATIC_MODELS, CLASSROOM_MODEL_CHOICE_UNCHANGED
from src.domain.session_model_allowlist import (
    MODEL_ALLOWLIST_UNCHANGED,
    SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED,
)
from src.infrastructure.vscode.install_vscode_models_script import (
    build_install_vscode_models_zip,
    render_install_vscode_models_cmd,
    render_install_vscode_models_command,
    render_install_vscode_models_script,
)
from src.presentation.fastapi.cookie_security import serves_https
from src.presentation.fastapi.router_sign_in_cookie import (
    forget_old_classroom_sign_in,
    request_browser_description,
    router_sign_in_cookie_name,
    set_router_sign_in_cookie,
)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
PORTAL_HTML_PATH = WEB_DIR / "portal.html"
PORTAL_CSS_PATH = WEB_DIR / "portal.css"
PORTAL_WEBMCP_PATH = WEB_DIR / "portal_webmcp.js"
PORTAL_AVATAR_MENU_PATH = WEB_DIR / "avatar_menu.js"
# The files of the model settings page (ADR 0122), by the name in their URL.
PORTAL_MODEL_SETTINGS_PATHS = {path.name: path for path in (WEB_DIR / "model_settings").iterdir()}
PORTAL_SESSION_LAYOUT_PROTOTYPE_JS = WEB_DIR / "session_layout_prototype.js"
PORTAL_SESSION_LAYOUT_PROTOTYPE_HTML = WEB_DIR / "session_layout_prototype.html"
PORTAL_BRAND_ICON_PATH = WEB_DIR / "brand-icon.svg"
# Upstream logos (from @lobehub/icons-static-svg, MIT), drawn in the text colour via CSS mask.
PORTAL_UPSTREAM_LOGO_PATHS = {name: WEB_DIR / f"provider-{name}.svg" for name in ("ollama", "openrouter", "anthropic", "openai")}
WEBMCP_INVOCATION_CHANNEL_HEADER = "X-Vans-Invocation-Channel"
logger = logging.getLogger(__name__)


def _classroom_api_key(request: Request) -> str:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return normalize_api_key(auth_header[7:]) or ""
    return normalize_api_key(request.headers.get("X-API-Key")) or ""


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _webmcp_invocation_channel(request: Request) -> str | None:
    raw = request.headers.get(WEBMCP_INVOCATION_CHANNEL_HEADER, "").strip().lower()
    if raw == "webmcp":
        return "webmcp"
    return None


class GoogleLoginRequest(BaseModel):
    email: str
    name: str
    google_sub: str | None = None


class RouterModelTemplateRequest(BaseModel):
    router_model_template: Any


class ModelDocumentUploadRequest(BaseModel):
    current: Any = None
    uploaded: Any
    # The wizard does not send its choice (until VC-585). It then gets the full check of the tiers.
    classroom_model_choice: str | None = AUTOMATIC_MODELS


class ClassRequest(BaseModel):
    name: str
    ends_at: str | None = None


class RedeemRequest(BaseModel):
    invite_code: str


class SessionRequest(BaseModel):
    name: str
    session_at: str | None = None
    expires_at: str | None = None


class SessionPatchRequest(BaseModel):
    session_at: str | None = None
    expires_at: str | None = None
    name: str | None = None
    image_generation_enabled: bool | None = None
    tts_enabled: bool | None = None
    speech_transcription_enabled: bool | None = None
    prompt_logging_enabled: bool | None = None
    web_search_enabled: bool | None = None
    decision_enabled: bool | None = None
    decision_model_allowlist: list[str] | None = None
    decision_model: str | None = None
    status: str | None = None
    course_catalog_yaml: str | None = None
    seat_limit: int | None = None
    model_allowlist: list[str] | None = None
    session_chat_language_models: Any = None
    classroom_model_choice: str | None = None


class UserPatchRequest(BaseModel):
    role: str | None = None
    roles: list[str] | None = None
    status: str | None = None


class MemberPatchRequest(BaseModel):
    status: str


class ClassPatchRequest(BaseModel):
    status: str


class SettingsPatchRequest(BaseModel):
    archive_after_days: int | None = None
    delete_after_days: int | None = None
    open_registration: bool | None = None


class PromptLogDeleteRequest(BaseModel):
    user_ids: list[int]


class QuarantineReleaseRequest(BaseModel):
    reason: str | None = None


def _iso_utc(moment: datetime) -> str:
    """ISO 8601 in UTC with a `Z` suffix, e.g. 2026-12-14T10:00:00Z."""
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def create_portal_router(portal_use_case: PortalUseCase, settings: RouterSettings) -> APIRouter:
    router = APIRouter(tags=["Portal"])
    oauth = GoogleOAuthService(
        client_id=settings.auth.google_client_id,
        client_secret=settings.auth.google_client_secret,
        redirect_uri=f"{settings.public_url.rstrip('/')}/auth/google/callback",
        session_secret=settings.auth.session_secret,
    )
    secure_cookie = serves_https(settings.public_url)
    sign_in_cookie = router_sign_in_cookie_name(settings.public_url)

    def portal_call(fn):
        try:
            return fn()
        except HTTPException:
            raise
        except MissingTargetError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
        except (ApiKeyExpiredError, ApiKeyNotStartedError) as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
        except PermissionError:
            raise HTTPException(status_code=403, detail="權限不足") from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except OSError as exc:
            raise HTTPException(status_code=503, detail="設定檔不可寫入") from exc
        except Exception:
            logger.exception("Portal request failed")
            raise HTTPException(status_code=500, detail="伺服器錯誤，請稍後再試") from None

    def current_user_id(sign_in_token: str | None) -> int:
        if not sign_in_token:
            raise HTTPException(status_code=401, detail="尚未登入")
        context = portal_use_case.authenticate_router_sign_in(sign_in_token)
        if context is None:
            raise HTTPException(status_code=401, detail="尚未登入")
        return context.user_id

    def router_sign_in_context(request: Request):
        token = request.cookies.get(sign_in_cookie, "")
        context = portal_use_case.authenticate_router_sign_in(token)
        if context is None:
            raise HTTPException(status_code=401, detail="尚未登入")
        return context

    def _set_session(response: Response, user_id: int, request: Request) -> None:
        token, _ = portal_use_case.sign_in(
            user_id, request_browser_description(request), request.cookies.get(sign_in_cookie)
        )
        set_router_sign_in_cookie(response, token, settings.public_url)

    async def _enforce_portal_origin(request: Request) -> None:
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return
        path = request.url.path
        protected = (
            path == "/auth/google"
            or path == "/auth/logout"
            or path.startswith("/portal/teacher")
            or path.startswith("/teacher/")
            or path == "/sessions/redeem"
            or path.startswith("/me/")
            or path.startswith("/admin/")
        )
        if not protected:
            return
        expected = settings.public_url.rstrip("/")
        if request.headers.get("origin", "").rstrip("/") != expected:
            raise HTTPException(status_code=403, detail="不允許的請求來源")

    router.dependencies.append(Depends(_enforce_portal_origin))

    @router.get("/portal", response_class=HTMLResponse)
    async def portal_page():
        return HTMLResponse(PORTAL_HTML_PATH.read_text(encoding="utf-8"))

    @router.get("/portal/prototype/session-layout", response_class=HTMLResponse)
    async def portal_session_layout_prototype_page():
        if not PORTAL_SESSION_LAYOUT_PROTOTYPE_HTML.is_file():
            raise HTTPException(status_code=404, detail="session layout prototype not found")
        return HTMLResponse(PORTAL_SESSION_LAYOUT_PROTOTYPE_HTML.read_text(encoding="utf-8"))

    @router.get("/portal/static/session_layout_prototype.js")
    async def portal_session_layout_prototype_js():
        if not PORTAL_SESSION_LAYOUT_PROTOTYPE_JS.is_file():
            raise HTTPException(status_code=404, detail="session layout prototype not found")
        return Response(
            content=PORTAL_SESSION_LAYOUT_PROTOTYPE_JS.read_text(encoding="utf-8"),
            media_type="text/javascript",
        )

    @router.get("/portal/static/portal.css")
    async def portal_css():
        if not PORTAL_CSS_PATH.is_file():
            raise HTTPException(status_code=404, detail="portal.css not found")
        return Response(
            content=PORTAL_CSS_PATH.read_text(encoding="utf-8"),
            media_type="text/css",
        )

    @router.get("/portal/static/portal_webmcp.js")
    async def portal_webmcp():
        if not PORTAL_WEBMCP_PATH.is_file():
            raise HTTPException(status_code=404, detail="portal_webmcp.js not found")
        return Response(
            content=PORTAL_WEBMCP_PATH.read_text(encoding="utf-8"),
            media_type="text/javascript",
        )

    @router.get("/portal/static/avatar_menu.js")
    async def portal_avatar_menu():
        return Response(
            content=PORTAL_AVATAR_MENU_PATH.read_text(encoding="utf-8"),
            media_type="text/javascript",
        )

    @router.get("/portal/static/model_settings/{name}")
    async def portal_model_settings_file(name: str):
        path = PORTAL_MODEL_SETTINGS_PATHS.get(name)
        if path is None:
            raise HTTPException(status_code=404, detail="model settings file not found")
        return Response(
            content=path.read_text(encoding="utf-8"),
            media_type="text/css" if path.suffix == ".css" else "text/javascript",
            # These files work only with the portal.html of the same deploy.
            headers={"Cache-Control": "no-cache"},
        )

    @router.get("/portal/static/brand-icon.svg")
    async def portal_brand_icon():
        if not PORTAL_BRAND_ICON_PATH.is_file():
            raise HTTPException(status_code=404, detail="brand-icon.svg not found")
        return Response(
            content=PORTAL_BRAND_ICON_PATH.read_text(encoding="utf-8"),
            media_type="image/svg+xml",
        )

    @router.get("/portal/static/provider-{name}.svg")
    async def portal_upstream_logo(name: str):
        path = PORTAL_UPSTREAM_LOGO_PATHS.get(name)
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail="upstream logo not found")
        return Response(content=path.read_text(encoding="utf-8"), media_type="image/svg+xml")

    @router.get("/auth/config")
    async def auth_config():
        return {
            "oauth_enabled": oauth.is_configured(),
            "redirect_uri": oauth.redirect_uri if oauth.is_configured() else None,
            "public_url": settings.public_url.rstrip("/"),
            "open_registration": portal_use_case.settings.auth.open_registration,
        }

    @router.post("/auth/google")
    async def google_login_dev(data: GoogleLoginRequest, response: Response, request: Request):
        if oauth.is_configured():
            raise HTTPException(status_code=403, detail="請使用 Google OAuth 登入")
        if not settings.auth.dev_auth_enabled:
            raise HTTPException(status_code=403, detail="開發登入未啟用")
        if not is_loopback_host(request.url.hostname):
            raise HTTPException(status_code=403, detail="開發登入僅限本機")
        user = portal_use_case.google_login(data.email, data.name, data.google_sub)
        _set_session(response, user["id"], request)
        return {"user": user}

    @router.get("/extension/chat-language-models")
    async def extension_chat_language_models(request: Request):
        api_key = _classroom_api_key(request)
        portal_user_id = _optional_portal_user_id(request)
        if not api_key and portal_user_id is None:
            raise HTTPException(status_code=401, detail="尚未登入")
        return portal_call(
            lambda: portal_use_case.chat_language_models_template(api_key or None, portal_user_id)
        )

    def _optional_portal_user_id(request: Request) -> int | None:
        token = request.cookies.get(sign_in_cookie, "")
        if not token:
            return None
        context = portal_use_case.authenticate_router_sign_in(token)
        return context.user_id if context is not None else None

    @router.get("/extension/course-catalog")
    async def extension_course_catalog(request: Request):
        api_key = _classroom_api_key(request)
        if not api_key:
            raise HTTPException(status_code=401, detail="缺少 Classroom API Key")
        return portal_call(lambda: portal_use_case.extension_course_catalog(api_key))

    @router.get("/auth/me")
    async def me(request: Request):
        context = router_sign_in_context(request)
        user = portal_use_case.me(context.user_id)
        if not user:
            raise HTTPException(status_code=404, detail="找不到使用者")
        # ADR 0111: the Portal shows a notice before the Portal Session stops.
        user["session_expires_at"] = _iso_utc(context.absolute_expires_at)
        # ADR 0116: no other answer holds the photo address.
        user["picture_url"] = portal_use_case.own_picture_url(context.user_id)
        return user

    @router.post("/auth/logout")
    async def logout(request: Request, response: Response):
        token = request.cookies.get(sign_in_cookie, "")
        if token:
            portal_use_case.revoke_current_router_sign_in(token)
        response.delete_cookie(
            sign_in_cookie,
            path="/",
            secure=secure_cookie,
            httponly=True,
            samesite="lax",
        )
        response.delete_cookie("session_user_id", path="/")
        forget_old_classroom_sign_in(response, settings.public_url)
        return {"success": True}

    @router.post("/portal/teacher/api-key")
    async def teacher_key(session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: portal_use_case.teacher_key(current_user_id(session_user_id)))

    @router.get("/teacher/router-model-template")
    async def get_router_model_template(
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        return portal_call(
            lambda: portal_use_case.router_model_template(current_user_id(session_user_id))
        )

    @router.get("/teacher/auto-tier-defaults")
    async def get_auto_tier_defaults(
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        return portal_call(
            lambda: portal_use_case.auto_tier_defaults(current_user_id(session_user_id))
        )

    @router.put("/teacher/router-model-template")
    async def put_router_model_template(
        data: RouterModelTemplateRequest,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        return portal_call(
            lambda: portal_use_case.save_router_model_template(
                current_user_id(session_user_id),
                data.router_model_template,
            )
        )

    @router.post("/teacher/session-chat-language-models/upload")
    async def post_model_document_upload(
        data: ModelDocumentUploadRequest,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        return portal_call(
            lambda: portal_use_case.draft_after_upload(
                current_user_id(session_user_id),
                data.current,
                data.uploaded,
                data.classroom_model_choice,
            )
        )

    @router.post("/teacher/classes")
    async def create_class(data: ClassRequest, session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(
            lambda: portal_use_case.create_class(
                current_user_id(session_user_id),
                data.name.strip(),
                data.ends_at,
            )
        )

    @router.get("/teacher/classes")
    async def list_my_classes(session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(
            lambda: {"items": portal_use_case.list_classes(current_user_id(session_user_id))}
        )

    @router.patch("/teacher/classes/{class_id}")
    async def end_my_class(class_id: int, data: ClassPatchRequest, session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: portal_use_case.teacher_end_class(current_user_id(session_user_id), class_id, data.status))

    @router.get("/teacher/classes/{class_id}/sessions")
    async def list_sessions(class_id: int, session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(
            lambda: {
                "items": portal_use_case.list_sessions(current_user_id(session_user_id), class_id),
            }
        )

    @router.get("/teacher/classes/{class_id}/sessions/{session_id}")
    async def get_session(
        class_id: int,
        session_id: int,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        session = portal_call(
            lambda: portal_use_case.get_session(
                current_user_id(session_user_id), class_id, session_id
            )
        )
        if session is None:
            raise HTTPException(status_code=404, detail="找不到課堂")
        return session

    @router.post("/teacher/classes/{class_id}/sessions")
    async def create_session(
        class_id: int,
        request: Request,
        data: SessionRequest | None = None,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        invocation_arguments = data.model_dump(exclude_none=True) if data else {}
        if "name" in invocation_arguments:
            invocation_arguments["name"] = invocation_arguments["name"].strip()
        return portal_call(
            lambda: portal_use_case.create_session(
                current_user_id(session_user_id),
                class_id,
                data.name if data else "",
                session_at=data.session_at if data else None,
                expires_at=data.expires_at if data else None,
                invocation_channel=_webmcp_invocation_channel(request),
                invocation_arguments=invocation_arguments,
            )
        )

    @router.patch("/teacher/classes/{class_id}/sessions/{session_id}")
    async def update_session(
        class_id: int,
        session_id: int,
        request: Request,
        data: SessionPatchRequest,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        invocation_arguments = data.model_dump(exclude_none=True)
        model_allowlist = (
            data.model_allowlist
            if "model_allowlist" in data.model_fields_set
            else MODEL_ALLOWLIST_UNCHANGED
        )
        session_chat_language_models = (
            data.session_chat_language_models
            if "session_chat_language_models" in data.model_fields_set
            else SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED
        )
        if "model_allowlist" in data.model_fields_set:
            invocation_arguments["model_allowlist"] = data.model_allowlist
        if "session_chat_language_models" in data.model_fields_set:
            invocation_arguments["session_chat_language_models"] = data.session_chat_language_models
        if "decision_enabled" in data.model_fields_set or "decision_model_allowlist" in data.model_fields_set:
            raise HTTPException(status_code=400, detail="課堂決策改由決策側勾選的模型決定，不再使用這個欄位")
        decision_model = (
            data.decision_model
            if "decision_model" in data.model_fields_set
            else DECISION_MODEL_UNCHANGED
        )
        if "classroom_model_choice" in data.model_fields_set:
            classroom_model_choice = data.classroom_model_choice
            invocation_arguments["classroom_model_choice"] = classroom_model_choice
        else:
            classroom_model_choice = CLASSROOM_MODEL_CHOICE_UNCHANGED
        invocation_arguments.pop("decision_model", None)
        if data.model_fields_set and data.model_fields_set <= {"decision_model"}:
            session = portal_call(
                lambda: portal_use_case.get_session(
                    current_user_id(session_user_id),
                    class_id,
                    session_id,
                )
            )
            if session is None:
                raise HTTPException(status_code=404, detail="找不到課堂")
            return session
        session = portal_call(
            lambda: portal_use_case.update_session(
                current_user_id(session_user_id),
                class_id,
                session_id,
                session_at=data.session_at,
                expires_at=data.expires_at,
                name=data.name,
                image_generation_enabled=data.image_generation_enabled,
                tts_enabled=data.tts_enabled,
                speech_transcription_enabled=data.speech_transcription_enabled,
                prompt_logging_enabled=data.prompt_logging_enabled,
                web_search_enabled=data.web_search_enabled,
                decision_model=decision_model,
                status=data.status,
                course_catalog_yaml=data.course_catalog_yaml,
                seat_limit=data.seat_limit,
                model_allowlist=model_allowlist,
                session_chat_language_models=session_chat_language_models,
                classroom_model_choice=classroom_model_choice,
                invocation_channel=_webmcp_invocation_channel(request),
                invocation_arguments=invocation_arguments,
            )
        )
        if session is None:
            raise HTTPException(status_code=404, detail="找不到課堂")
        return session

    @router.get("/teacher/classes/{class_id}/redemptions")
    async def class_redemptions(class_id: int, session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: {"items": portal_use_case.redemptions(current_user_id(session_user_id), class_id)})

    @router.patch("/teacher/classes/{class_id}/members/{user_id}")
    async def class_member_status(
        class_id: int,
        user_id: int,
        data: MemberPatchRequest,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        return portal_call(
            lambda: portal_use_case.update_class_member_status(
                current_user_id(session_user_id),
                class_id,
                user_id,
                data.status,
            )
        )

    @router.get("/teacher/classes/{class_id}/usage")
    async def class_usage(class_id: int, session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: {"items": portal_use_case.class_usage(current_user_id(session_user_id), class_id)})

    @router.get("/teacher/upstream-pools")
    async def upstream_pools(session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        try:
            return await portal_use_case.upstream_pools(current_user_id(session_user_id))
        except HTTPException:
            raise
        except PermissionError:
            raise HTTPException(status_code=403, detail="權限不足") from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except Exception:
            logger.exception("Upstream pools request failed")
            raise HTTPException(status_code=500, detail="伺服器錯誤，請稍後再試") from None

    @router.get("/teacher/upstream-model-catalog")
    async def upstream_model_catalog(
        output_modalities: str | None = None,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        try:
            return await portal_use_case.upstream_model_catalog(
                current_user_id(session_user_id),
                output_modalities=output_modalities,
            )
        except HTTPException:
            raise
        except PermissionError:
            raise HTTPException(status_code=403, detail="權限不足") from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except Exception:
            logger.exception("Upstream Model Catalog request failed")
            raise HTTPException(status_code=500, detail="伺服器錯誤，請稍後再試") from None

    @router.get("/teacher/upstream-model-catalog/full")
    async def full_upstream_model_catalog(
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        try:
            return await portal_use_case.full_upstream_model_catalog(current_user_id(session_user_id))
        except HTTPException:
            raise
        except PermissionError:
            raise HTTPException(status_code=403, detail="權限不足") from None
        except Exception:
            logger.exception("Upstream Model Catalog request failed")
            raise HTTPException(status_code=500, detail="伺服器錯誤，請稍後再試") from None

    @router.post("/teacher/upstream-pools/{provider}/keys/{key_index}/quarantine-release")
    async def release_key_quarantine(
        provider: str,
        key_index: int,
        request: Request,
        data: QuarantineReleaseRequest | None = None,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        try:
            return await portal_use_case.release_key_quarantine(
                current_user_id(session_user_id),
                provider,
                key_index,
                invocation_channel=_webmcp_invocation_channel(request),
                reason=data.reason if data else None,
            )
        except HTTPException:
            raise
        except QuarantineReleaseCooldownError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.message,
                headers={"Retry-After": str(exc.retry_after_sec)},
            ) from None
        except PermissionError:
            raise HTTPException(status_code=403, detail="權限不足") from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        except Exception:
            logger.exception("Portal quarantine release failed")
            raise HTTPException(status_code=500, detail="伺服器錯誤，請稍後再試") from None

    @router.get("/me/sittings")
    async def my_sittings(request: Request):
        context = router_sign_in_context(request)
        return portal_call(lambda: {"items": portal_use_case.my_sittings(context.user_id)})

    @router.post("/me/sittings/{class_session_id}/api-key")
    async def my_sitting_api_key(class_session_id: int, request: Request):
        context = router_sign_in_context(request)
        return portal_call(lambda: portal_use_case.my_sitting_api_key(context.user_id, class_session_id))

    @router.get("/me/log-resource-types")
    async def log_resource_types(
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        current_user_id(session_user_id)
        return public_log_resource_types()

    @router.get("/me/prompt-logs")
    async def my_prompt_logs(
        keyword: str | None = None,
        start_at: str | None = None,
        end_at: str | None = None,
        resource_type: str | None = None,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        return portal_call(
            lambda: portal_use_case.personal_prompt_logs(
                current_user_id(session_user_id),
                keyword,
                start_at,
                end_at,
                resource_type,
            )
        )

    @router.get("/me/prompt-logs/{log_id}")
    async def my_prompt_log_detail(
        log_id: int,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        detail = portal_call(
            lambda: portal_use_case.personal_prompt_log_detail(current_user_id(session_user_id), log_id)
        )
        if detail is None:
            raise HTTPException(status_code=404, detail="prompt log not found")
        return detail

    @router.get("/teacher/classes/{class_id}/prompt-logs")
    async def prompt_logs(
        class_id: int,
        session_id: int | None = None,
        keyword: str | None = None,
        start_at: str | None = None,
        end_at: str | None = None,
        resource_type: str | None = None,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        return portal_call(
            lambda: portal_use_case.prompt_logs(
                current_user_id(session_user_id),
                class_id,
                session_id,
                keyword,
                start_at,
                end_at,
                resource_type,
            )
        )

    @router.get("/teacher/classes/{class_id}/prompt-logs/{log_id}")
    async def prompt_log_detail(
        class_id: int,
        log_id: int,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        detail = portal_call(
            lambda: portal_use_case.prompt_log_detail(
                current_user_id(session_user_id),
                class_id,
                log_id,
            )
        )
        if detail is None:
            raise HTTPException(status_code=404, detail="prompt log not found")
        return detail

    @router.post("/sessions/redeem")
    async def redeem(data: RedeemRequest, request: Request):
        # The Invite Code card: a nickname student only for a sitting of the own Class (ADR 0113).
        context = router_sign_in_context(request)
        return portal_call(
            lambda: portal_use_case.redeem(
                context.user_id,
                data.invite_code,
                own_class_only=context.sign_in_method == SIGN_IN_NICKNAME,
            )
        )

    @router.get("/portal/download/install-vscode-models.ps1")
    async def download_install_vscode_models(
        request: Request,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        current_user_id(session_user_id)
        template = portal_call(
            lambda: portal_use_case.vscode_install_models(
                _classroom_api_key(request) or None
            )
        )
        script = render_install_vscode_models_script(template)
        return PlainTextResponse(
            script,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="install-vscode-models.ps1"'},
        )

    @router.get("/portal/download/install-vscode-models.cmd")
    async def download_install_vscode_models_cmd(
        request: Request,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        current_user_id(session_user_id)
        template = portal_call(
            lambda: portal_use_case.vscode_install_models(
                _classroom_api_key(request) or None
            )
        )
        script = render_install_vscode_models_cmd(template)
        return PlainTextResponse(
            script,
            media_type="application/octet-stream",
            headers={"Content-Disposition": 'attachment; filename="install-vscode-models.cmd"'},
        )

    @router.get("/portal/download/install-vscode-models.command")
    async def download_install_vscode_models_command(
        request: Request,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        current_user_id(session_user_id)
        template = portal_call(
            lambda: portal_use_case.vscode_install_models(
                _classroom_api_key(request) or None
            )
        )
        script = render_install_vscode_models_command(template)
        return PlainTextResponse(
            script,
            media_type="application/octet-stream",
            headers={"Content-Disposition": 'attachment; filename="install-vscode-models.command"'},
        )

    @router.get("/portal/download/install-vscode-models.zip")
    async def download_install_vscode_models_zip(
        request: Request,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        current_user_id(session_user_id)
        template = portal_call(
            lambda: portal_use_case.vscode_install_models(
                _classroom_api_key(request) or None
            )
        )
        payload = build_install_vscode_models_zip(template)
        return Response(
            content=payload,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="install-vscode-models.zip"'},
        )

    @router.get("/admin/users")
    async def admin_users(session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: {"items": portal_use_case.admin_users(current_user_id(session_user_id))})

    @router.patch("/admin/users/{user_id}")
    async def admin_update_user(user_id: int, data: UserPatchRequest, session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(
            lambda: portal_use_case.admin_update_user(
                current_user_id(session_user_id),
                user_id,
                data.role,
                data.status,
                data.roles,
            )
        )

    @router.get("/admin/classes")
    async def admin_classes(session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: {"items": portal_use_case.admin_classes(current_user_id(session_user_id))})

    @router.patch("/admin/classes/{class_id}")
    async def admin_update_class(class_id: int, data: ClassPatchRequest, session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: portal_use_case.admin_update_class(current_user_id(session_user_id), class_id, data.status))

    @router.get("/admin/settings")
    async def admin_settings(session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: portal_use_case.admin_settings(current_user_id(session_user_id)))

    @router.patch("/admin/settings")
    async def admin_update_settings(data: SettingsPatchRequest, session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(
            lambda: portal_use_case.admin_update_settings(
                current_user_id(session_user_id),
                archive_after_days=data.archive_after_days,
                delete_after_days=data.delete_after_days,
                open_registration=data.open_registration,
            )
        )

    @router.post("/admin/archive/run")
    async def admin_archive_run(session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: portal_use_case.admin_run_archive(current_user_id(session_user_id)))

    @router.post("/admin/archive/clear")
    async def admin_archive_clear(session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(lambda: portal_use_case.admin_clear_archive(current_user_id(session_user_id)))

    @router.get("/admin/prompt-logs/usage")
    async def admin_prompt_log_usage(session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie)):
        return portal_call(
            lambda: {"items": portal_use_case.admin_prompt_log_usage(current_user_id(session_user_id))}
        )

    @router.post("/admin/prompt-logs/delete")
    async def admin_delete_prompt_logs(
        data: PromptLogDeleteRequest,
        session_user_id: str | None = Cookie(default=None, alias=sign_in_cookie),
    ):
        return portal_call(
            lambda: portal_use_case.admin_delete_user_prompt_logs(
                current_user_id(session_user_id),
                data.user_ids,
            )
        )

    return router
