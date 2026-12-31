from dataclasses import asdict
from datetime import UTC, datetime
import time
from typing import Any

from src.infrastructure.logging.message_preview import unpack_preview
from src.application.use_cases.standing import Standings
from src.domain.entities.agent_action_audit import AgentActionAudit
from src.domain.entities.auth import SIGN_IN_GOOGLE, RouterSignInContext
from src.domain.errors import (
    ApiKeyExpiredError,
    ApiKeyNotStartedError,
    MissingTargetError,
    QuarantineReleaseCooldownError,
    RedeemRefusedError,
)
from src.domain.ports.router_repository import RouterRepositoryPort
from src.domain.log_resource_type import endpoints_of_resource_type
from src.application.audio_capability_list import AudioCapabilityList
from src.application.upstream_model_catalog import (
    CATALOG_FETCH_TIMEOUT_SEC,
    CATALOG_RETRY_DELAYS_SEC,
    UpstreamModelCatalogMemory,
)
from src.infrastructure.config import (
    RouterSettings,
    apply_runtime_settings,
    settings_summary,
)
from src.infrastructure.repositories.router_repository_helpers import parse_dt
from src.domain.classroom_model_choice import AUTOMATIC_MODELS, CLASSROOM_MODEL_CHOICE_UNCHANGED
from src.domain.vcr_auto import classroom_student_chat_document, classroom_vscode_model_list
from src.infrastructure.vscode.merge_chat_language_models import load_vans_template
from src.domain.decision_model import DECISION_MODEL_UNCHANGED, DECISION_SHELF_KEY
from src.domain.auto_tier import auto_tiers, would_select
from src.domain.model_shelf import has_shelves, student_side_document
from src.domain.auto_tier_save_check import (
    check_auto_tier_document,
    check_auto_tier_shape,
    check_new_selector_ids,
)
from src.domain.model_document_upload import uploaded_model_document
from src.domain.session_model_allowlist import (
    MODEL_ALLOWLIST_UNCHANGED,
    SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED,
    filter_chat_language_models,
    normalize_session_chat_language_models,
    validate_allowlist,
)

_VALID_ROLES = frozenset({"admin", "teacher", "student"})
_VALID_STATUSES = frozenset({"active", "inactive"})
_VALID_SESSION_STATUSES = frozenset({"active", "ended"})
_NICKNAME_MAX_LEN = 64
_WEBMCP_QUARANTINE_RELEASE_COOLDOWN_SEC = 60.0
_WEBMCP_QUARANTINE_RELEASE_DEFAULT_REASON = (
    "Teacher explicitly requested Quarantine Release through WebMCP"
)
_SESSION_CAPABILITY_FIELDS = frozenset(
    {
        "image_generation_enabled",
        "tts_enabled",
        "speech_transcription_enabled",
        "prompt_logging_enabled",
        "web_search_enabled",
    }
)

_DEFAULT_PROMPT_LOG_LIMIT = 10
_FILTERED_PROMPT_LOG_LIMIT = 100


class PortalUseCase:
    def __init__(
        self,
        repo: RouterRepositoryPort,
        base_settings: RouterSettings,
        llm_gateway: Any | None = None,
        catalog_fetch_timeout_sec: float = CATALOG_FETCH_TIMEOUT_SEC,
        catalog_retry_delays_sec: tuple[float, ...] = CATALOG_RETRY_DELAYS_SEC,
        audio_capabilities: AudioCapabilityList | None = None,
    ):
        self.repo = repo
        self.standings = Standings(repo)
        self._base_settings = base_settings
        self._llm_gateway = llm_gateway
        self._agent_quarantine_release_at: dict[tuple[str, int], float] = {}
        self.refresh_settings()
        self._upstream_catalog = UpstreamModelCatalogMemory(
            lambda: self.settings,
            llm_gateway,
            fetch_timeout_sec=catalog_fetch_timeout_sec,
            retry_delays_sec=catalog_retry_delays_sec,
            audio_capabilities=audio_capabilities,
        )

    async def fill_upstream_model_catalog(self) -> None:
        await self._upstream_catalog.fill()

    def refresh_settings(self) -> None:
        self.settings = apply_runtime_settings(self._base_settings, self.repo.get_runtime_settings())
        self.repo.settings = self.settings

    def google_login(
        self, email: str, name: str, google_sub: str | None = None, picture_url: str | None = None
    ) -> dict[str, Any]:
        existing = self.repo.get_user_by_email(email)
        if not existing and not self.settings.auth.open_registration:
            raise ValueError("尚未開放註冊")
        # ADR 0116: only an https address is kept; without one, the saved address stays.
        if not (picture_url or "").startswith("https://"):
            picture_url = None
        return self.repo.upsert_google_user(
            email=email, name=name, google_sub=google_sub, picture_url=picture_url
        )

    def own_picture_url(self, user_id: int) -> str | None:
        """The Google photo address, for the person's own /auth/me only (ADR 0116)."""
        return self.repo.own_picture_url(user_id)

    def authenticate_router_sign_in(
        self,
        token: str,
        *,
        refresh_activity: bool = True,
    ) -> RouterSignInContext | None:
        return self.repo.authenticate_router_sign_in(
            token,
            refresh_activity=refresh_activity,
        )

    def sign_in(
        self,
        user_id: int,
        browser_description: str,
        current_token: str | None,
        sign_in_method: str = SIGN_IN_GOOGLE,
    ) -> tuple[str, RouterSignInContext]:
        """Make a new Router Sign-in for this browser (ADR 0113).

        One browser holds one user. When the browser already holds a Router Sign-in of
        another user, that one ends first, with the reason 換人 (`switch_user`). This is a
        Sign-out (ADR 0114).
        """
        current = self.repo.authenticate_router_sign_in(current_token or "", refresh_activity=False)
        if current is not None and current.user_id != user_id:
            self.repo.revoke_router_sign_in(current.user_id, current.sign_in_id, "switch_user")
        return self.repo.create_router_sign_in(user_id, browser_description, sign_in_method=sign_in_method)

    def revoke_current_router_sign_in(self, token: str, reason: str = "user_logout") -> bool:
        """A Sign-out (ADR 0114): 登出 on the Portal (``user_logout``) or 「不是我」 (``not_me``)."""
        context = self.repo.authenticate_router_sign_in(token)
        if context is None:
            return False
        return self.repo.revoke_router_sign_in(
            context.user_id,
            context.sign_in_id,
            reason,
        )

    def my_sittings(self, user_id: int) -> list[dict[str, Any]]:
        """「我的課堂」: one row for each student Standing of the user (ADR 0113)."""
        return [
            {
                "class_session_id": standing.class_session_id,
                "class_name": standing.class_name,
                "session_name": standing.session_name,
                "display_name": standing.display_name,
                "expires_at": standing.expires_at,
            }
            for standing in self.standings.student_standings(user_id)
        ]

    def my_sitting_api_key(self, user_id: int, class_session_id: int) -> dict[str, str]:
        """The Classroom API Key of one sitting, only while the user has that student Standing."""
        if self.standings.student_standing(user_id, class_session_id) is None:
            raise MissingTargetError("找不到這堂課")
        return {"api_key": self.repo.classroom_api_key(user_id, class_session_id)}

    def me(self, user_id: int) -> dict[str, Any] | None:
        user = self.repo.get_user(user_id)
        if not user:
            return None
        user["keys"] = self.repo.get_active_keys(user_id)
        # ADR 0113: the Portal shows the teacher and admin parts from the Standing, not from `roles`.
        standing = {
            "admin": self.standings.is_admin(user_id),
            "teacher": self.standings.is_teacher(user_id),
        }
        user["standing"] = standing
        if standing["admin"] or standing["teacher"]:
            user["classes"] = self.repo.list_classes(teacher_id=user_id)
        return user

    def teacher_key(self, user_id: int) -> dict[str, str]:
        self._assert_teacher(user_id)
        return {"api_key": self.repo.issue_long_lived_key(user_id)}

    async def upstream_pools(self, user_id: int) -> dict[str, Any]:
        self._assert_teacher(user_id)
        gateway = self._llm_gateway
        if gateway is None:
            return {"providers": {}}
        status_fn = getattr(gateway, "pool_status", None)
        if not callable(status_fn):
            return {"providers": {}}
        result = status_fn()
        for method_name in (
            "overlay_included_monthly_usage",
            "overlay_account_credit_remaining",
            "overlay_key_monthly_limit",
            "overlay_organization_monthly_spend",
        ):
            overlay = getattr(gateway, method_name, None)
            if not callable(overlay):
                continue
            try:
                result = await overlay(result)
            except Exception:
                continue
        return result

    async def full_upstream_model_catalog(self, user_id: int) -> dict[str, Any]:
        self._assert_teacher(user_id)
        return self._upstream_catalog.read_all()

    async def release_key_quarantine(
        self,
        user_id: int,
        provider: str,
        index: int,
        *,
        invocation_channel: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        self._assert_teacher(user_id)
        if not isinstance(provider, str):
            raise ValueError("provider 不可為空")
        provider = provider.strip()
        if not provider:
            raise ValueError("provider 不可為空")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError("key index 必須為非負整數")
        gateway = self._llm_gateway
        if gateway is None:
            raise ValueError("上游 gateway 未設定")
        release_fn = getattr(gateway, "release_key_quarantine", None)
        if not callable(release_fn):
            raise ValueError("此 gateway 不支援解除隔離")
        is_agent_action = invocation_channel == "webmcp"
        reservation_time: float | None = None
        if is_agent_action:
            reservation_time = self._reserve_agent_quarantine_release(provider, index)
            try:
                self._assert_key_quarantined(gateway, provider, index)
            except Exception:
                self._forget_agent_quarantine_release(provider, index, reservation_time)
                raise
        try:
            await release_fn(provider, index)
        except (KeyError, IndexError) as exc:
            if reservation_time is not None:
                self._forget_agent_quarantine_release(provider, index, reservation_time)
            raise ValueError(str(exc)) from exc
        except BaseException:
            if reservation_time is not None:
                self._forget_agent_quarantine_release(provider, index, reservation_time)
            raise
        if is_agent_action:
            audit_reason = self._quarantine_release_reason(reason)
            self._agent_quarantine_release_at[(provider, index)] = time.monotonic()
            self.repo.record_agent_action_audit(
                actor_user_id=user_id,
                action="release_key_quarantine",
                class_id=None,
                session_id=None,
                arguments={
                    "key_index": index,
                    "provider": provider,
                    "reason": audit_reason,
                },
                invocation_channel="webmcp",
            )
        return {"ok": True, "provider": provider, "index": index}

    @staticmethod
    def _quarantine_release_reason(reason: str | None) -> str:
        if isinstance(reason, str) and reason.strip():
            return reason.strip()[:500]
        return _WEBMCP_QUARANTINE_RELEASE_DEFAULT_REASON

    def _reserve_agent_quarantine_release(self, provider: str, index: int) -> float:
        now = time.monotonic()
        key = (provider, index)
        previous = self._agent_quarantine_release_at.get(key)
        if previous is not None:
            remaining = _WEBMCP_QUARANTINE_RELEASE_COOLDOWN_SEC - (now - previous)
            if remaining > 0:
                raise QuarantineReleaseCooldownError(remaining)
        else:
            persisted = self._persisted_agent_quarantine_release(provider, index)
            if persisted is not None:
                elapsed = (datetime.now(UTC) - persisted).total_seconds()
                remaining = _WEBMCP_QUARANTINE_RELEASE_COOLDOWN_SEC - elapsed
                if remaining > 0:
                    raise QuarantineReleaseCooldownError(remaining)
        self._agent_quarantine_release_at[key] = now
        return now

    def _persisted_agent_quarantine_release(
        self,
        provider: str,
        index: int,
    ) -> datetime | None:
        for audit in self.repo.list_agent_action_audits(
            action="release_key_quarantine",
            invocation_channel="webmcp",
            limit=None,
        ):
            arguments = audit.get("arguments")
            if not isinstance(arguments, dict) or arguments.get("provider") != provider:
                continue
            try:
                audit_index = int(arguments.get("key_index"))
            except (TypeError, ValueError):
                continue
            if audit_index != index:
                continue
            occurred_at = audit.get("occurred_at")
            if occurred_at is None:
                continue
            try:
                return parse_dt(str(occurred_at))
            except ValueError:
                continue
        return None

    def _forget_agent_quarantine_release(
        self,
        provider: str,
        index: int,
        reservation_time: float,
    ) -> None:
        key = (provider, index)
        if self._agent_quarantine_release_at.get(key) == reservation_time:
            self._agent_quarantine_release_at.pop(key, None)

    @staticmethod
    def _assert_key_quarantined(gateway: Any, provider: str, index: int) -> None:
        state_fn = getattr(gateway, "is_key_quarantined", None)
        if callable(state_fn):
            try:
                quarantined = state_fn(provider, index)
            except (KeyError, IndexError) as exc:
                raise ValueError(str(exc)) from exc
            if not quarantined:
                raise ValueError("指定的上游金鑰目前不在隔離中")
            return

        status_fn = getattr(gateway, "pool_status", None)
        if not callable(status_fn):
            raise ValueError("無法確認指定的上游金鑰是否在隔離中")
        status = status_fn()
        providers = status.get("providers") if isinstance(status, dict) else None
        provider_status = providers.get(provider) if isinstance(providers, dict) else None
        pool = provider_status.get("pool") if isinstance(provider_status, dict) else None
        keys = pool.get("keys") if isinstance(pool, dict) else None
        target = next(
            (
                item
                for item in keys or []
                if isinstance(item, dict) and PortalUseCase._status_key_index(item) == index
            ),
            None,
        )
        if target is None:
            raise ValueError("找不到指定的上游金鑰")
        if not target.get("quarantined"):
            raise ValueError("指定的上游金鑰目前不在隔離中")

    @staticmethod
    def _status_key_index(item: dict[str, Any]) -> int | None:
        try:
            return int(item.get("index", -1))
        except (TypeError, ValueError):
            return None

    def create_class(
        self, user_id: int, name: str, ends_at: str | None, teacher_id: int | None = None
    ) -> dict[str, Any]:
        owner_id = self._class_teacher(user_id, teacher_id)
        if not self.standings.is_teacher_or_admin(owner_id):
            raise ValueError("這個人現在不是老師，不能替他開課程")
        return self.repo.create_class(owner_id, name, ends_at)

    def list_classes(self, user_id: int, teacher_id: int | None = None) -> list[dict[str, Any]]:
        return self.repo.list_classes(teacher_id=self._class_teacher(user_id, teacher_id))

    def create_session(
        self,
        user_id: int,
        class_id: int,
        name: str,
        session_at: str | None = None,
        expires_at: str | None = None,
        invocation_channel: str | None = None,
        invocation_arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._assert_teacher(user_id)
        if not session_at or not expires_at:
            raise ValueError("請設定課堂開始與結束時間")
        try:
            self._assert_class_owner_or_admin(user_id, class_id)
        except MissingTargetError:
            # This endpoint answers 403, not 404, for a missing Class.
            raise PermissionError("class not found") from None
        arguments = invocation_arguments or self._create_session_arguments(
            name=name,
            session_at=session_at,
            expires_at=expires_at,
        )
        session = self.repo.create_class_session(
            class_id,
            user_id,
            name,
            session_at=session_at,
            expires_at=expires_at,
            agent_action_audit=self._agent_action_audit(
                actor_user_id=user_id,
                action="create_class_session",
                class_id=class_id,
                session_id=None,
                arguments=arguments,
                invocation_channel=invocation_channel,
            ),
        )
        return session

    def list_sessions(self, user_id: int, class_id: int) -> list[dict[str, Any]]:
        self._assert_class_owner_or_admin(user_id, class_id)
        return [_with_auto_selection(session) for session in self.repo.list_class_sessions(class_id)]

    def get_session(
        self, user_id: int, class_id: int, session_id: int
    ) -> dict[str, Any] | None:
        return next(
            (
                session
                for session in self.list_sessions(user_id, class_id)
                if int(session["id"]) == session_id
            ),
            None,
        )

    def update_session(
        self,
        user_id: int,
        class_id: int,
        session_id: int,
        expires_at: str | None = None,
        name: str | None = None,
        image_generation_enabled: bool | None = None,
        tts_enabled: bool | None = None,
        speech_transcription_enabled: bool | None = None,
        prompt_logging_enabled: bool | None = None,
        web_search_enabled: bool | None = None,
        decision_model: Any = DECISION_MODEL_UNCHANGED,
        session_at: str | None = None,
        status: str | None = None,
        course_catalog_yaml: str | None = None,
        seat_limit: int | None = None,
        model_allowlist: Any = MODEL_ALLOWLIST_UNCHANGED,
        session_chat_language_models: Any = SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED,
        classroom_model_choice: Any = CLASSROOM_MODEL_CHOICE_UNCHANGED,
        invocation_channel: str | None = None,
        invocation_arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        # Class owner or admin may update any session fields (privileged and non-privileged).
        # Admins must be allowed for non-privileged-only updates too, so permission stays consistent.
        self._assert_class_owner_or_admin(user_id, class_id)
        if status is not None and status not in _VALID_SESSION_STATUSES:
            raise ValueError("invalid session status")
        if seat_limit is not None and (
            not isinstance(seat_limit, int)
            or isinstance(seat_limit, bool)
            or seat_limit < 1
        ):
            raise ValueError("座位上限必須為正整數")
        existing = self.get_session(user_id, class_id, session_id)
        stored_document = (existing or {}).get("session_chat_language_models")
        stored_choice = (existing or {}).get("classroom_model_choice")
        new_choice = (
            stored_choice
            if classroom_model_choice is CLASSROOM_MODEL_CHOICE_UNCHANGED
            else classroom_model_choice
        )
        if session_chat_language_models is not SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED:
            session_chat_language_models = self._checked_document(
                session_chat_language_models,
                previous=stored_document,
                choice=new_choice,
            )
        if model_allowlist is not MODEL_ALLOWLIST_UNCHANGED and model_allowlist is not None:
            model_allowlist = validate_allowlist(model_allowlist, stored_document or [])
        if (
            session_chat_language_models is SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED
            and new_choice == AUTOMATIC_MODELS
            and stored_choice != AUTOMATIC_MODELS
        ):
            # Without this, a request with only the choice would skip the check (ADR 0122).
            kept = None if model_allowlist is MODEL_ALLOWLIST_UNCHANGED else model_allowlist
            self._check_tiers(
                filter_chat_language_models(stored_document or [], kept),
                previous=stored_document,
                choice=new_choice,
            )
        changes = invocation_arguments or self._session_change_arguments(
            session_at=session_at,
            expires_at=expires_at,
            name=name,
            image_generation_enabled=image_generation_enabled,
            tts_enabled=tts_enabled,
            speech_transcription_enabled=speech_transcription_enabled,
            prompt_logging_enabled=prompt_logging_enabled,
            web_search_enabled=web_search_enabled,
            status=status,
            course_catalog_yaml=course_catalog_yaml,
            seat_limit=seat_limit,
        )
        if invocation_arguments is None and model_allowlist is not MODEL_ALLOWLIST_UNCHANGED:
            changes["model_allowlist"] = model_allowlist
        if invocation_arguments is None and session_chat_language_models is not SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED:
            changes["session_chat_language_models"] = session_chat_language_models
        if invocation_arguments is None and classroom_model_choice is not CLASSROOM_MODEL_CHOICE_UNCHANGED:
            changes["classroom_model_choice"] = classroom_model_choice
        changes.pop("decision_model", None)
        changes.pop("decision_model_allowlist", None)
        changes.pop("decision_enabled", None)
        session = self.repo.update_class_session(
            class_id,
            session_id,
            session_at=session_at,
            expires_at=expires_at,
            name=name,
            image_generation_enabled=image_generation_enabled,
            tts_enabled=tts_enabled,
            speech_transcription_enabled=speech_transcription_enabled,
            prompt_logging_enabled=prompt_logging_enabled,
            web_search_enabled=web_search_enabled,
            status=status,
            course_catalog_yaml=course_catalog_yaml,
            seat_limit=seat_limit,
            model_allowlist=model_allowlist,
            session_chat_language_models=session_chat_language_models,
            decision_model=DECISION_MODEL_UNCHANGED,
            classroom_model_choice=classroom_model_choice,
            agent_action_audit=self._agent_action_audit(
                actor_user_id=user_id,
                action=self._session_action(changes),
                class_id=class_id,
                session_id=session_id,
                arguments=changes,
                invocation_channel=invocation_channel,
            ),
        )
        return _with_auto_selection(session) if session else session

    @staticmethod
    def _agent_action_audit(
        *,
        actor_user_id: int,
        action: str,
        class_id: int,
        session_id: int | None,
        arguments: dict[str, Any],
        invocation_channel: str | None,
    ) -> AgentActionAudit | None:
        if invocation_channel != "webmcp":
            return None
        return AgentActionAudit(
            actor_user_id=actor_user_id,
            action=action,
            class_id=class_id,
            session_id=session_id,
            arguments=arguments,
            invocation_channel=invocation_channel,
        )

    @staticmethod
    def _create_session_arguments(
        *,
        name: str,
        session_at: str,
        expires_at: str,
    ) -> dict[str, Any]:
        return {"name": name.strip(), "session_at": session_at, "expires_at": expires_at}

    @staticmethod
    def _session_change_arguments(**changes: Any) -> dict[str, Any]:
        return {key: value for key, value in changes.items() if value is not None}

    @staticmethod
    def _session_action(changes: dict[str, Any]) -> str:
        fields = set(changes)
        if fields and fields <= _SESSION_CAPABILITY_FIELDS:
            return "update_session_capabilities"
        if fields == {"expires_at"}:
            return "change_session_expiry"
        if "session_at" in fields and fields <= {"session_at", "expires_at"}:
            return "change_session_window"
        if fields == {"seat_limit"}:
            return "change_session_seat_limit"
        if fields == {"model_allowlist"}:
            return "change_session_model_allowlist"
        if fields == {"session_chat_language_models"}:
            return "change_session_chat_language_models"
        if fields == {"decision_model"}:
            return "change_session_decision_model"
        if fields == {"classroom_model_choice"}:
            return "change_classroom_model_choice"
        return "update_class_session"

    def extension_course_catalog(self, api_key: str) -> dict[str, str]:
        self._require_usable_api_key(api_key)
        yaml_text = self.repo.get_course_catalog_yaml_for_api_key(api_key)
        if yaml_text is None:
            raise PermissionError("無效的 Classroom API Key")
        return {"course_catalog_yaml": yaml_text}

    def redeem(self, user_id: int, invite_code: str, *, own_class_only: bool = False) -> dict[str, Any]:
        """A seat for the user with the Invite Code.

        With ``own_class_only`` (a nickname student, ADR 0113) the sitting must be in the
        Class of the student's Classroom Nickname. Another Class needs a new nickname,
        so that student is a different user and signs in on the Sign-in Page.
        """
        return _student_redemption(
            self.repo.redeem_invite(invite_code, user_id, own_class_only=own_class_only)
        )

    def redeem_with_nickname(self, invite_code: str, nickname: str) -> dict[str, Any]:
        cleaned = (nickname or "").strip()
        if not cleaned:
            raise RedeemRefusedError(RedeemRefusedError.NICKNAME_REQUIRED, "classroom nickname is required")
        if len(cleaned) > _NICKNAME_MAX_LEN:
            raise RedeemRefusedError(RedeemRefusedError.NICKNAME_TOO_LONG, "classroom nickname is too long")
        return _student_redemption(self.repo.redeem_invite_with_nickname(invite_code, cleaned))

    def router_model_template(self, user_id: int) -> list[dict[str, Any]]:
        self._assert_teacher(user_id)
        document = self.repo.get_router_model_template(user_id)
        if document is None:
            raise PermissionError("teacher only")
        return document

    def auto_tier_defaults(self, user_id: int) -> dict[str, Any]:
        """The shipped starter's tiers: an editor starting point, never read by the router."""
        self._assert_teacher(user_id)
        return {"items": [asdict(tier) for tier in auto_tiers(load_vans_template())]}

    def save_router_model_template(self, user_id: int, document: Any) -> list[dict[str, Any]]:
        self._assert_teacher(user_id)
        normalized = self._checked_document(
            document,
            previous=self.repo.get_router_model_template(user_id),
            choice=AUTOMATIC_MODELS,
        )
        return self.repo.save_router_model_template(user_id, normalized)

    def draft_after_upload(
        self, user_id: int, current: Any, uploaded: Any, choice: str | None
    ) -> list[dict[str, Any]]:
        """The editor draft after an upload; nothing is stored until the teacher saves it."""
        self._assert_teacher(user_id)
        return uploaded_model_document(current, uploaded, choice)

    def _checked_document(self, document: Any, *, previous: Any, choice: Any) -> list[dict[str, Any]]:
        """The save-time form of a sitting document or template; ValueError refuses the save."""
        if has_shelves(previous) and not (isinstance(document, list) and has_shelves(document)):
            # An old page does not know `shelves` (ADR 0121). Its save would remove them.
            raise ValueError("這份模型設定已經有新的格式，這個頁面太舊，不能儲存。請重新整理頁面再試一次")
        normalized = normalize_session_chat_language_models(document)
        self._check_tiers(normalized, previous=previous, choice=choice)
        return normalized

    def _check_tiers(self, document: list[Any], *, previous: Any, choice: Any) -> None:
        """``choice`` is the Classroom Model Choice after the save. A template counts as Automatic Models."""
        decision_model_ids = {
            item["id"]
            for item in self._upstream_catalog.read_all()["models"]
            if DECISION_SHELF_KEY in (item["features"] or [])
        }
        if choice == AUTOMATIC_MODELS:
            check_auto_tier_document(document, previous=previous, decision_model_ids=decision_model_ids)
            return
        check_auto_tier_shape(document)
        check_new_selector_ids(document, previous=previous, decision_model_ids=decision_model_ids)

    def chat_language_models_template(
        self,
        api_key: str | None = None,
        portal_user_id: int | None = None,
    ) -> list[dict[str, Any]]:
        if api_key:
            self._require_usable_api_key(api_key)
            context = self.repo.verify_api_key_context(api_key)
            if context is not None and context.session_id is not None:
                document = self._presented_session_document(api_key)
                return classroom_student_chat_document(
                    self.repo.get_classroom_model_choice(context.session_id),
                    document,
                    load_vans_template(),
                )
        if portal_user_id is not None:
            return student_side_document(self.router_model_template(portal_user_id)) or []
        raise PermissionError("需要 Portal 登入或 Classroom API Key")

    def vscode_install_models(self, api_key: str | None = None) -> list[dict[str, Any]]:
        if not api_key:
            return classroom_vscode_model_list(load_vans_template())
        context = self.repo.verify_api_key_context(api_key)
        document = self._presented_session_document(api_key)
        if context is None or context.session_id is None:
            return classroom_vscode_model_list(load_vans_template())
        return classroom_student_chat_document(
            self.repo.get_classroom_model_choice(context.session_id),
            document,
            load_vans_template(),
        )

    def _presented_session_document(self, api_key: str) -> list[Any] | None:
        self._require_usable_api_key(api_key)
        valid, document = self.repo.classroom_api_key_session_chat_language_models(api_key)
        if not valid:
            raise PermissionError("無效的 Classroom API Key")
        return document

    def _require_usable_api_key(self, api_key: str) -> None:
        _, failure = self.repo.verify_api_key_with_reason(api_key)
        if failure == "expired":
            raise ApiKeyExpiredError()
        if failure == "not_started":
            raise ApiKeyNotStartedError()
        if failure in {"invalid", "disabled", "missing"}:
            raise PermissionError("無效的 Classroom API Key")

    def redemptions(self, teacher_id: int, class_id: int) -> list[dict[str, Any]]:
        self._assert_class_owner_or_admin(teacher_id, class_id)
        return self.repo.list_session_redemptions(class_id)

    def update_class_member_status(
        self, actor_id: int, class_id: int, user_id: int, status: str
    ) -> dict[str, Any]:
        self._assert_class_owner_or_admin(actor_id, class_id)
        if status not in _VALID_STATUSES:
            raise ValueError("狀態無效")
        updated = self.repo.set_class_member_user_status(class_id, user_id, status)
        if updated is None:
            raise ValueError("此學生不在本課程中")
        return updated

    def prompt_logs(
        self,
        user_id: int,
        class_id: int,
        session_id: int | None,
        keyword: str | None,
        start_at: str | None = None,
        end_at: str | None = None,
        resource_type: str | None = None,
    ) -> dict[str, Any]:
        self._assert_class_owner_or_admin(user_id, class_id)
        api_endpoints = endpoints_of_resource_type(resource_type) if resource_type else None
        has_filter = any([session_id, keyword, start_at, end_at, resource_type])
        limit = _FILTERED_PROMPT_LOG_LIMIT if has_filter else _DEFAULT_PROMPT_LOG_LIMIT
        items = self.repo.list_prompt_logs(
            class_id,
            session_id,
            keyword,
            start_at,
            end_at,
            limit=limit,
            api_endpoints=api_endpoints,
        )
        return self._prompt_log_page(items, limit, has_filter)

    @staticmethod
    def _prompt_log_page(items: list[dict[str, Any]], limit: int, has_filter: bool) -> dict[str, Any]:
        public_items = [{key: value for key, value in item.items() if key != "raw_prompt"} for item in items]
        for item in public_items:
            unpack_preview(item)
        return {"items": public_items, "limit": limit, "has_filter": has_filter}

    def personal_prompt_logs(
        self,
        user_id: int,
        keyword: str | None = None,
        start_at: str | None = None,
        end_at: str | None = None,
        resource_type: str | None = None,
    ) -> dict[str, Any]:
        api_endpoints = endpoints_of_resource_type(resource_type) if resource_type else None
        has_filter = any([keyword, start_at, end_at, resource_type])
        limit = _FILTERED_PROMPT_LOG_LIMIT if has_filter else _DEFAULT_PROMPT_LOG_LIMIT
        items = self.repo.list_personal_prompt_logs(
            user_id, keyword, start_at, end_at, limit=limit, api_endpoints=api_endpoints
        )
        return self._prompt_log_page(items, limit, has_filter)

    def personal_prompt_log_detail(self, user_id: int, log_id: int) -> dict[str, Any] | None:
        return self.repo.get_personal_prompt_log(user_id, log_id)

    def prompt_log_detail(self, user_id: int, class_id: int, log_id: int) -> dict[str, Any] | None:
        self._assert_class_owner_or_admin(user_id, class_id)
        return self.repo.get_prompt_log(class_id, log_id)

    def class_usage(self, user_id: int, class_id: int) -> list[dict[str, Any]]:
        self._assert_class_owner_or_admin(user_id, class_id)
        return self.repo.class_usage(class_id)

    def admin_users(self, user_id: int) -> list[dict[str, Any]]:
        self._assert_admin(user_id)
        return self.repo.list_users()

    def admin_update_user(
        self,
        admin_id: int,
        user_id: int,
        role: str | None,
        status: str | None,
        roles: list[str] | None = None,
    ) -> dict[str, Any] | None:
        self._assert_admin(admin_id)
        if roles is not None:
            invalid = [item for item in roles if item not in _VALID_ROLES]
            if invalid:
                raise ValueError(f"invalid roles: {', '.join(invalid)}")
        if status is not None and status not in _VALID_STATUSES:
            raise ValueError("invalid status")
        return self.repo.update_user(user_id, role=role, status=status, roles=roles)

    def admin_classes(self, user_id: int) -> list[dict[str, Any]]:
        self._assert_admin(user_id)
        return self.repo.list_classes()

    def admin_teachers(self, user_id: int) -> list[dict[str, Any]]:
        """Everyone an admin can choose: a teacher or admin Standing now, or the owner of a Class."""
        self._assert_admin(user_id)
        teachers = []
        for user in self.repo.list_teachers_and_class_owners():
            can_create_class = self.standings.is_teacher_or_admin(user["id"])
            if can_create_class or user["owns_class"]:
                teachers.append(
                    {
                        "id": user["id"],
                        "name": user["name"],
                        "email": user["email"],
                        "can_create_class": can_create_class,
                    }
                )
        return teachers

    def admin_update_class(self, user_id: int, class_id: int, status: str) -> dict[str, Any] | None:
        self._assert_admin(user_id)
        return self.repo.set_class_status(class_id, status)

    def teacher_end_class(self, teacher_id: int, class_id: int, status: str) -> dict[str, Any] | None:
        """The owner ends their own course. Reopening stays admin-only (admin_update_class).

        Anyone but the owner sees the course as missing, so the endpoint does not reveal it exists.
        """
        klass = self.repo.get_class(class_id)
        if not klass or klass["teacher_id"] != teacher_id:
            raise MissingTargetError("找不到課程")
        if status != "ended":
            raise ValueError("老師只能結束課程；重新開啟請找管理員")
        return self.repo.set_class_status(class_id, status)

    def admin_settings(self, user_id: int) -> dict[str, Any]:
        self._assert_admin(user_id)
        return settings_summary(self.settings)

    def admin_update_settings(
        self,
        user_id: int,
        archive_after_days: int | None = None,
        delete_after_days: int | None = None,
        open_registration: bool | None = None,
    ) -> dict[str, Any]:
        self._assert_admin(user_id)
        self.repo.update_runtime_settings(
            archive_after_days=archive_after_days,
            delete_after_days=delete_after_days,
            open_registration=open_registration,
        )
        self.refresh_settings()
        return settings_summary(self.settings)

    def admin_run_archive(self, user_id: int, now: datetime | None = None) -> dict[str, Any]:
        self._assert_admin(user_id)
        archived = self.repo.archive_prompt_logs(
            now=now,
            archive_after_days=self.settings.prompt_logs.archive_after_days,
        )
        purged = self.repo.purge_archived_prompt_logs(
            now=now,
            delete_after_days=self.settings.prompt_logs.delete_after_days,
        )
        return {"archived": archived.get("archived", 0), "deleted": purged.get("deleted", 0)}

    def admin_clear_archive(self, user_id: int) -> dict[str, Any]:
        self._assert_admin(user_id)
        return self.repo.clear_all_archived_prompt_logs()

    def admin_prompt_log_usage(self, user_id: int) -> list[dict[str, Any]]:
        self._assert_admin(user_id)
        return self.repo.prompt_log_usage_by_user()

    def admin_delete_user_prompt_logs(self, user_id: int, target_user_ids: list[int]) -> dict[str, Any]:
        self._assert_admin(user_id)
        ids = [int(value) for value in target_user_ids]
        if not ids:
            raise ValueError("user_ids required")
        return self.repo.delete_prompt_logs_for_users(ids)

    def _assert_teacher(self, user_id: int) -> None:
        """A teacher or admin Standing, from the role table at each use (ADR 0113)."""
        if not self.standings.is_teacher_or_admin(user_id):
            raise PermissionError("teacher only")

    def _assert_admin(self, user_id: int) -> None:
        if not self.standings.is_admin(user_id):
            raise PermissionError("admin only")

    def _class_teacher(self, user_id: int, teacher_id: int | None) -> int:
        """The teacher whose Classes the request is about. Only an admin can name another person."""
        if teacher_id is None or teacher_id == user_id:
            self._assert_teacher(user_id)
            return user_id
        self._assert_admin(user_id)
        return teacher_id

    def _assert_class_owner(self, teacher_id: int, class_id: int) -> None:
        self._assert_teacher(teacher_id)
        klass = self.repo.get_class(class_id)
        if not klass:
            raise MissingTargetError("找不到課程")
        if klass["teacher_id"] != teacher_id:
            raise PermissionError("class not owned by teacher")

    def _assert_class_owner_or_admin(self, user_id: int, class_id: int) -> None:
        if self.standings.is_admin(user_id):
            klass = self.repo.get_class(class_id)
            if not klass:
                raise MissingTargetError("找不到課程")
            return
        self._assert_class_owner(user_id, class_id)


def _student_redemption(result: dict[str, Any]) -> dict[str, Any]:
    """A redemption as the student sees it: the sitting's stored document stays with the teacher.

    The student's model list comes from ``GET /extension/chat-language-models``.
    """
    session = {
        key: value
        for key, value in (result.get("session") or {}).items()
        if key != "session_chat_language_models_json"
    }
    return {**result, "session": session}


def _with_auto_selection(session: dict[str, Any]) -> dict[str, Any]:
    """Add the class-list 「照難度選」 badge condition (#73): the router would run selection."""
    active = would_select(
        session.get("session_chat_language_models"),
        session.get("classroom_model_choice"),
    )
    return {**session, "auto_selection_active": active}
