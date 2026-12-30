from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Protocol, Sequence

from src.domain.auto_tier import TierSelection
from src.domain.entities.agent_action_audit import AgentActionAudit
from src.domain.entities.auth import SIGN_IN_GOOGLE, AuthContext, RouterSignInContext
from src.domain.session_model_allowlist import (
    MODEL_ALLOWLIST_UNCHANGED,
    SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED,
)


class RouterRepositoryPort(Protocol):
    def close(self) -> None:
        """Give back the database connections when the router stops. No call can follow."""
        ...

    def is_enabled(self) -> bool:
        ...

    def verify_api_key(self, api_key: str) -> tuple[bool, str | None]:
        ...

    def verify_api_key_context(self, api_key: str) -> AuthContext | None:
        ...

    def verify_api_key_with_reason(
        self,
        api_key: str,
        *,
        now: datetime | None = None,
        last_used_write_interval: timedelta | None = None,
        record_use: bool = True,
    ) -> tuple[AuthContext | None, str | None]:
        ...

    def role_table_roles(self, user_id: int) -> tuple[str, ...]:
        """A user's roles from the role table only, with no `users.role` fallback (ADR 0078)."""
        ...

    def upsert_google_user(
        self, email: str, name: str, google_sub: str | None = None, picture_url: str | None = None
    ) -> dict[str, Any]:
        """Make or update the user of a Google login. `None` keeps the saved `google_sub` and address."""
        ...

    def own_picture_url(self, user_id: int) -> str | None:
        """The Google photo address. No user row of this port holds it (ADR 0116)."""
        ...

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        ...

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        ...

    def create_router_sign_in(
        self,
        user_id: int,
        browser_description: str,
        now: datetime | None = None,
        sign_in_method: str = SIGN_IN_GOOGLE,
    ) -> tuple[str, RouterSignInContext]:
        ...

    def authenticate_router_sign_in(
        self,
        token: str,
        now: datetime | None = None,
        refresh_activity: bool = True,
    ) -> RouterSignInContext | None:
        ...

    def list_router_sign_ins(
        self,
        user_id: int,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        ...

    def revoke_router_sign_in(
        self,
        user_id: int,
        session_id: int,
        reason: str,
        actor_user_id: int | None = None,
        now: datetime | None = None,
    ) -> bool:
        ...

    def revoke_all_router_sign_ins(
        self,
        user_id: int,
        reason: str,
        actor_user_id: int | None = None,
        now: datetime | None = None,
    ) -> int:
        ...

    def purge_router_sign_ins(
        self,
        now: datetime | None = None,
        retention_days: int = 30,
    ) -> int:
        ...

    def record_agent_action_audit(
        self,
        actor_user_id: int,
        action: str,
        class_id: int | None,
        session_id: int | None,
        arguments: dict[str, Any],
        invocation_channel: str,
        occurred_at: datetime | None = None,
    ) -> dict[str, Any]:
        ...

    def list_agent_action_audits(
        self,
        *,
        actor_user_id: int | None = None,
        class_id: int | None = None,
        session_id: int | None = None,
        action: str | None = None,
        invocation_channel: str | None = None,
        limit: int | None = 100,
    ) -> list[dict[str, Any]]:
        ...

    def list_users(self) -> list[dict[str, Any]]:
        ...

    def list_teachers_and_class_owners(self) -> list[dict[str, Any]]:
        """`id`, `name`, `email`, `owns_class` of every user with a teacher or admin row in the
        role table, or with a Class. The role row alone is not a Standing (ADR 0113)."""
        ...

    def update_user(
        self,
        user_id: int,
        role: str | None = None,
        status: str | None = None,
        roles: list[str] | None = None,
    ) -> dict[str, Any] | None:
        ...

    def issue_long_lived_key(self, user_id: int) -> str:
        ...

    def classroom_api_key(self, user_id: int, session_id: int) -> str:
        """The Classroom API Key a redeem of this student into this sitting returns. Writes nothing."""
        ...

    def seat_session_ids(self, user_id: int) -> list[int]:
        """The Class Sessions in which the user holds a seat (Standing, ADR 0113)."""
        ...

    def get_active_keys(self, user_id: int) -> list[dict[str, Any]]:
        ...

    def create_class(
        self,
        teacher_id: int,
        name: str,
        ends_at: str | None,
    ) -> dict[str, Any]:
        ...

    def get_class(self, class_id: int) -> dict[str, Any] | None:
        ...

    def list_classes(self, teacher_id: int | None = None) -> list[dict[str, Any]]:
        ...

    def set_class_status(self, class_id: int, status: str) -> dict[str, Any] | None:
        ...

    def create_class_session(
        self,
        class_id: int,
        created_by: int,
        name: str,
        session_at: str | None = None,
        expires_at: str | None = None,
        agent_action_audit: AgentActionAudit | None = None,
    ) -> dict[str, Any]:
        """Start and end default to now and two hours later (ADR 0091)."""
        ...

    def list_class_sessions(self, class_id: int) -> list[dict[str, Any]]:
        ...

    def list_class_sessions_of_classes(self, class_ids: list[int]) -> list[dict[str, Any]]:
        """`id`, `class_id`, `name`, `session_at`, `expires_at` of every Class Session of
        these Classes, from one query, in no order (ADR 0104)."""
        ...

    def get_class_session(self, session_id: int) -> dict[str, Any] | None:
        ...

    def update_class_session(
        self,
        class_id: int,
        session_id: int,
        expires_at: str | None = None,
        name: str | None = None,
        image_generation_enabled: bool | None = None,
        tts_enabled: bool | None = None,
        speech_transcription_enabled: bool | None = None,
        prompt_logging_enabled: bool | None = None,
        web_search_enabled: bool | None = None,
        status: str | None = None,
        course_catalog_yaml: str | None = None,
        seat_limit: int | None = None,
        model_allowlist: Any = MODEL_ALLOWLIST_UNCHANGED,
        session_chat_language_models: Any = SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED,
        decision_model: Any = None,
        agent_action_audit: AgentActionAudit | None = None,
        session_at: str | None = None,
    ) -> dict[str, Any] | None:
        """Moving session_at or expires_at applies to keys already issued (ADR 0091)."""
        ...

    def get_decision_model(self, session_id: int) -> str:
        ...

    def get_shelf_model_ids(self, session_id: int, shelf_key: str) -> list[str]:
        """The Model IDs on one shelf of the sitting's document; the one read for every shelf."""
        ...

    def get_session_model_allowlist(self, session_id: int) -> list[str] | None:
        ...

    def classroom_api_key_session_allowlist(
        self, api_key: str
    ) -> tuple[bool, list[str] | None]:
        ...

    def classroom_api_key_session_chat_language_models(
        self, api_key: str
    ) -> tuple[bool, list[Any] | None]:
        ...

    def get_course_catalog_yaml_for_api_key(self, api_key: str) -> str | None:
        """Return Session Course Catalog YAML for a Classroom API Key.

        Returns None when the key is missing, disabled, or not bound to a session.
        Callers reject expired keys before serving the catalog.
        """
        ...

    def is_image_generation_enabled(self, session_id: int) -> bool:
        ...

    def is_tts_enabled(self, session_id: int) -> bool:
        ...

    def is_speech_transcription_enabled(self, session_id: int) -> bool:
        ...

    def is_prompt_logging_enabled(self, session_id: int) -> bool:
        ...

    def is_web_search_enabled(self, session_id: int) -> bool:
        ...

    def redeem_invite(self, invite_code: str, user_id: int, *, own_class_only: bool = False) -> dict[str, Any]:
        """A seat for the user. ``own_class_only``: only a sitting of the Class of the user's Classroom Nickname."""
        ...

    def redeem_invite_with_nickname(self, invite_code: str, nickname: str) -> dict[str, Any]:
        """Exchange an Invite Code plus Classroom Nickname for a session key."""
        ...

    def try_consume_handoff_nonce(self, nonce: str) -> bool:
        """Mark a single-use nonce (an authorization code) as used. Returns False if already used.

        The name and the `extension_handoff_nonces` table date from the removed Sign-in Handoff.
        """
        ...

    def list_session_redemptions(self, class_id: int) -> list[dict[str, Any]]:
        ...

    def set_class_member_user_status(
        self, class_id: int, user_id: int, status: str
    ) -> dict[str, Any] | None:
        """Set users.status for a class member. Returns None if the user is not in the class."""
        ...

    def log_prompt(
        self,
        auth: AuthContext | None,
        raw_prompt: str,
        final_prompt: str,
        model: str,
        status: str,
        client_ip: str | None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        message_preview: str = "",
        messages_json: str = "",
        api_endpoint: str = "",
        response_preview: str = "",
        tier: TierSelection | None = None,
    ) -> None:
        """tier: the Auto Tier a vcr-auto selector chose, its name as it was then.

        None when selection did not run or failed; the log's tier stays empty.
        """
        ...

    def record_token_usage(
        self,
        auth: AuthContext,
        model: str,
        api_endpoint: str = "",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
    ) -> None:
        """Record Token Usage for one successful request, whether or not prompt logging is on.

        A Personal API Key request has no class or session. Never archived or auto-purged.
        """
        ...

    def class_usage(self, class_id: int) -> list[dict[str, Any]]:
        """Token Usage per class member: tokens, request_count, and a per-session breakdown.

        `voice_conversations` is the cost of the Voice Conversations, for the Class and for each session.
        `realtime_translations` is the length of the sound and the cost of the Realtime Translations, in the same way.
        Each is None for a member who had none. `known_usd` leaves out each unknown cost.
        """
        ...

    def list_prompt_logs(
        self,
        class_id: int,
        session_id: int | None = None,
        keyword: str | None = None,
        start_at: str | None = None,
        end_at: str | None = None,
        limit: int = 100,
        api_endpoints: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """`api_endpoints`, when given, keeps only logs whose endpoint is in it."""
        ...

    def list_personal_prompt_logs(
        self,
        user_id: int,
        keyword: str | None = None,
        start_at: str | None = None,
        end_at: str | None = None,
        limit: int = 100,
        api_endpoints: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        ...

    def get_personal_prompt_log(self, user_id: int, log_id: int) -> dict[str, Any] | None:
        ...

    def get_prompt_log(self, class_id: int, log_id: int) -> dict[str, Any] | None:
        ...

    def get_runtime_settings(self) -> dict[str, str]:
        ...

    def update_runtime_settings(
        self,
        archive_after_days: int | None = None,
        delete_after_days: int | None = None,
        open_registration: bool | None = None,
    ) -> dict[str, str]:
        ...

    def archive_prompt_logs(self, now: datetime | None = None, archive_after_days: int | None = None) -> dict[str, Any]:
        ...

    def purge_archived_prompt_logs(
        self, now: datetime | None = None, delete_after_days: int | None = None
    ) -> dict[str, Any]:
        ...

    def clear_all_archived_prompt_logs(self) -> dict[str, Any]:
        ...

    def prompt_log_usage_by_user(self) -> list[dict[str, Any]]:
        ...

    def delete_prompt_logs_for_users(self, user_ids: list[int]) -> dict[str, Any]:
        ...
