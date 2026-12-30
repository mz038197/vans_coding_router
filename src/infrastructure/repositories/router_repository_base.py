from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
import secrets
from typing import Any, Collection, Iterator, Sequence

from src.domain.entities.agent_action_audit import AgentActionAudit
from src.domain.entities.auth import SIGN_IN_GOOGLE, SIGN_IN_METHODS, AuthContext, RouterSignInContext
from src.domain.errors import RedeemRefusedError
from src.domain.decision_model import (
    DECISION_MODEL_UNCHANGED,
    normalize_decision_model,
)
from src.domain.auto_tier import TierSelection, without_auto_tiers
from src.domain.model_shelf import (
    REALTIME_TRANSCRIPTION_SHELF_KEY,
    SPEECH_TRANSCRIPTION_SHELF_KEY,
    move_model,
    shelf_model_ids,
    student_side_document,
)
from src.domain.class_session_in_progress import class_in_progress
from src.domain.classroom_model_choice import (
    AUTOMATIC_MODELS,
    CLASSROOM_MODEL_CHOICE_UNCHANGED,
    PICKED_MODELS,
    normalize_classroom_model_choice,
)
from src.domain.vcr_auto import SELECTOR_USAGE_ENDPOINT
from src.domain.session_model_allowlist import (
    MODEL_ALLOWLIST_UNCHANGED,
    SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED,
    allowlist_from_document,
    dump_session_chat_language_models_json,
    filter_chat_language_models,
    parse_session_chat_language_models_json,
)
from src.infrastructure.config import RouterSettings
from src.infrastructure.repositories.live_call_repository import LiveCallRepositoryMixin
from src.infrastructure.repositories.realtime_translation_repository import RealtimeTranslationRepositoryMixin
from src.infrastructure.repositories.router_repository_helpers import dt, parse_dt, prompt_log_messages, utc_now
from src.infrastructure.repositories.voice_conversation_repository import VoiceConversationRepositoryMixin

_ARCHIVE_BATCH_SIZE = 20
_DEFAULT_SESSION_LENGTH = timedelta(hours=2)
# ADR 0111, ADR 0113: a Router Sign-in stops two hours after the sign-in. Activity does not extend it.
ROUTER_SIGN_IN_LIFETIME = timedelta(hours=2)


# A nickname student's Invite Code card takes only a sitting of the own Class (ADR 0113).
OTHER_CLASS_INVITE_NOTICE = "這個邀請碼屬於其他班級。要加入那個班級，請到登入頁（/signin）輸入邀請碼和新的暱稱，成為那個班級的另一位學生。"


def _router_sign_in_expires_at(created_at: datetime) -> datetime:
    """Return when a Router Sign-in stops. Only created_at counts (ADR 0111)."""
    return created_at + ROUTER_SIGN_IN_LIFETIME


def _router_sign_in_created_after(current: datetime) -> str | None:
    """Return the created_at value that a Router Sign-in must pass to be active at current."""
    return dt(current - ROUTER_SIGN_IN_LIFETIME)


# A Selector Usage record counts toward token totals but is not a request (ADR-0097).
# Its one placeholder takes SELECTOR_USAGE_ENDPOINT.
_REQUEST_COUNT_COLUMN = (
    "COUNT(CASE WHEN COALESCE(t.api_endpoint, '') <> ? THEN t.id END) AS request_count"
)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _endpoint_filter_sql(api_endpoints: Sequence[str] | None, params: list[Any]) -> str:
    """` AND l.api_endpoint IN (...)` for a Prompt Log list, or nothing when no endpoints are given."""
    if api_endpoints is None:
        return ""
    if not api_endpoints:
        return " AND 1 = 0"
    params.extend(api_endpoints)
    return f" AND l.api_endpoint IN ({', '.join('?' for _ in api_endpoints)})"


def _without_nul(text: str) -> str:
    """Postgres TEXT rejects NUL (0x00), and a prompt can carry one; U+FFFD marks where it was."""
    return text.replace("\x00", "�")


def _check_session_window(start: datetime, end: datetime) -> None:
    """A Class Session is a start-to-end window; either end may lie in the past (ADR 0091)."""
    if end <= start:
        raise ValueError("結束時間必須晚於開始時間")


_LIVE_TRANSCRIBE = "openai@gpt-live-transcribe"


def _with_live_transcribe_moved(stored: str | bytes) -> str | None:
    """The document text with gpt-live-transcribe on the captions shelf, or None when nothing can move."""
    try:
        text = stored.decode("utf-8") if isinstance(stored, bytes) else stored
        document = parse_session_chat_language_models_json(text)
        if not move_model(
            document, _LIVE_TRANSCRIBE, SPEECH_TRANSCRIPTION_SHELF_KEY, REALTIME_TRANSCRIPTION_SHELF_KEY
        ):
            return None
        result = dump_session_chat_language_models_json(document)
        # A lone surrogate parses, but no database can store it again.
        result.encode("utf-8")
        return result
    except (ValueError, RecursionError):
        # A damaged document stays as it is and must not stop the start.
        return None


class RouterRepositoryBase(
    LiveCallRepositoryMixin, VoiceConversationRepositoryMixin, RealtimeTranslationRepositoryMixin, ABC
):
    # Live recording writes into token_usage with this column list, in this order.
    TOKEN_USAGE_INSERT = (
        "INSERT INTO token_usage("
        "user_id, class_id, session_id, model, api_endpoint, "
        "prompt_tokens, completion_tokens, total_tokens, created_at)"
    )

    def __init__(self, settings: RouterSettings):
        self.settings = settings

    @property
    @abstractmethod
    def dialect(self) -> str:
        ...

    @abstractmethod
    @contextmanager
    def _connect(self) -> Iterator[Any]:
        ...

    @abstractmethod
    def _init_schema(self) -> None:
        ...

    def _archive_row(self, row: dict[str, Any], archived_at: datetime) -> None:
        raise NotImplementedError

    def _sql(self, query: str) -> str:
        if self.dialect == "postgres":
            return query.replace("?", "%s")
        return query

    def _disabled_enabled_value(self) -> int | bool:
        return False if self.dialect == "postgres" else 0

    def _bool_storage_value(self, enabled: bool) -> int | bool:
        if self.dialect == "postgres":
            return enabled
        return 1 if enabled else 0

    def _router_sign_in_context(self, row: Any) -> RouterSignInContext:
        created_at = parse_dt(row["created_at"]) or utc_now()
        return RouterSignInContext(
            sign_in_id=int(row["id"]),
            user_id=int(row["user_id"]),
            browser_description=str(row["browser_description"]),
            created_at=created_at,
            last_seen_at=parse_dt(row["last_seen_at"]) or utc_now(),
            # Rows from before ADR 0111 store a 7-day value; the rule uses created_at.
            absolute_expires_at=_router_sign_in_expires_at(created_at),
            sign_in_method=str(row["sign_in_method"] or SIGN_IN_GOOGLE),
        )

    def _listed_router_sign_in(self, row: Any) -> dict[str, Any]:
        item = dict(row)
        created_at = parse_dt(item["created_at"])
        if created_at is not None:
            # Rows from before ADR 0111 store a 7-day value; the rule uses created_at.
            item["absolute_expires_at"] = dt(_router_sign_in_expires_at(created_at))
        return item

    def _record_router_sign_in_event(
        self,
        conn: Any,
        user_id: int,
        session_id: int | None,
        event_type: str,
        occurred_at: datetime,
        actor_user_id: int | None = None,
    ) -> None:
        conn.execute(
            self._sql(
                "INSERT INTO portal_session_events(user_id, session_id, event_type, actor_user_id, occurred_at) "
                "VALUES (?, ?, ?, ?, ?)"
            ),
            (user_id, session_id, event_type, actor_user_id, dt(occurred_at)),
        )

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
        occurred = dt(occurred_at or utc_now())
        audit = AgentActionAudit(
            actor_user_id=actor_user_id,
            action=action,
            class_id=class_id,
            session_id=session_id,
            arguments=arguments,
            invocation_channel=invocation_channel,
        )
        with self._connect() as conn:
            audit_id = self._insert_agent_action_audit(conn, audit, occurred)
            row = conn.execute(
                self._sql("SELECT * FROM agent_action_audits WHERE id = ?"),
                (audit_id,),
            ).fetchone()
            return self._agent_action_audit_item(row)

    def _insert_agent_action_audit(
        self,
        conn: Any,
        audit: AgentActionAudit,
        occurred_at: str | None = None,
    ) -> int:
        arguments_json = json.dumps(audit.arguments, ensure_ascii=False, sort_keys=True)
        return self._insert_returning_id(
            conn,
            "INSERT INTO agent_action_audits("
            "actor_user_id, action, class_id, session_id, arguments_json, "
            "invocation_channel, occurred_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                audit.actor_user_id,
                audit.action,
                audit.class_id,
                audit.session_id,
                arguments_json,
                audit.invocation_channel,
                occurred_at or dt(utc_now()),
            ),
        )

    def _agent_action_audit_item(self, row: Any) -> dict[str, Any]:
        item = dict(row)
        try:
            item["arguments"] = json.loads(item["arguments_json"])
        except (TypeError, ValueError):
            item["arguments"] = {}
        return item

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
        clauses: list[str] = []
        params: list[Any] = []
        if actor_user_id is not None:
            clauses.append("actor_user_id = ?")
            params.append(actor_user_id)
        if class_id is not None:
            clauses.append("class_id = ?")
            params.append(class_id)
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if action is not None:
            clauses.append("action = ?")
            params.append(action)
        if invocation_channel is not None:
            clauses.append("invocation_channel = ?")
            params.append(invocation_channel)
        query = "SELECT * FROM agent_action_audits"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY occurred_at DESC, id DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(self._sql(query), params).fetchall()
            return [self._agent_action_audit_item(row) for row in rows]

    def create_router_sign_in(
        self,
        user_id: int,
        browser_description: str,
        now: datetime | None = None,
        sign_in_method: str = SIGN_IN_GOOGLE,
    ) -> tuple[str, RouterSignInContext]:
        if sign_in_method not in SIGN_IN_METHODS:
            raise ValueError(f"unknown sign-in method: {sign_in_method}")
        current = now or utc_now()
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        absolute_expires_at = _router_sign_in_expires_at(current)
        with self._connect() as conn:
            active_rows = conn.execute(
                self._sql(
                    "SELECT id FROM portal_sessions "
                    "WHERE user_id = ? AND revoked_at IS NULL AND created_at > ? "
                    "ORDER BY last_seen_at ASC, created_at ASC"
                ),
                (user_id, _router_sign_in_created_after(current)),
            ).fetchall()
            for stale in active_rows[: max(0, len(active_rows) - 9)]:
                conn.execute(
                    self._sql(
                        "UPDATE portal_sessions SET revoked_at = ?, revocation_reason = ? "
                        "WHERE id = ?"
                    ),
                    (dt(current), "session_limit", stale["id"]),
                )
                self._record_router_sign_in_event(
                    conn, user_id, int(stale["id"]), "session_revoked_session_limit", current
                )
            session_id = self._insert_returning_id(
                conn,
                "INSERT INTO portal_sessions("
                "user_id, token_hash, browser_description, created_at, last_seen_at, absolute_expires_at, "
                "sign_in_method"
                ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    user_id,
                    token_hash,
                    browser_description,
                    dt(current),
                    dt(current),
                    dt(absolute_expires_at),
                    sign_in_method,
                ),
            )
            row = conn.execute(
                self._sql("SELECT * FROM portal_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            self._record_router_sign_in_event(
                conn, user_id, session_id, "session_created", current, user_id
            )
            return token, self._router_sign_in_context(row)

    def authenticate_router_sign_in(
        self,
        token: str,
        now: datetime | None = None,
        refresh_activity: bool = True,
    ) -> RouterSignInContext | None:
        if not token:
            return None
        current = now or utc_now()
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    "SELECT p.* FROM portal_sessions p "
                    "JOIN users u ON u.id = p.user_id "
                    "WHERE p.token_hash = ? AND p.revoked_at IS NULL AND u.status = 'active'"
                ),
                (token_hash,),
            ).fetchone()
            if not row:
                return None
            last_seen_at = parse_dt(row["last_seen_at"])
            created_at = parse_dt(row["created_at"])
            if last_seen_at is None or created_at is None:
                return None
            if current >= _router_sign_in_expires_at(created_at):
                conn.execute(
                    self._sql(
                        "UPDATE portal_sessions SET revoked_at = ?, revocation_reason = ? "
                        "WHERE id = ? AND revoked_at IS NULL"
                    ),
                    (dt(current), "expired", row["id"]),
                )
                self._record_router_sign_in_event(
                    conn, int(row["user_id"]), int(row["id"]), "session_expired", current
                )
                return None
            if refresh_activity and current - last_seen_at >= timedelta(minutes=5):
                conn.execute(
                    self._sql("UPDATE portal_sessions SET last_seen_at = ? WHERE id = ?"),
                    (dt(current), row["id"]),
                )
                row = dict(row)
                row["last_seen_at"] = dt(current)
            return self._router_sign_in_context(row)

    def list_router_sign_ins(
        self,
        user_id: int,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        current = now or utc_now()
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    "SELECT id, browser_description, created_at, last_seen_at, absolute_expires_at, "
                    "sign_in_method "
                    "FROM portal_sessions "
                    "WHERE user_id = ? AND revoked_at IS NULL AND created_at > ? "
                    "ORDER BY last_seen_at DESC"
                ),
                (user_id, _router_sign_in_created_after(current)),
            ).fetchall()
            return [self._listed_router_sign_in(row) for row in rows]

    def revoke_router_sign_in(
        self,
        user_id: int,
        session_id: int,
        reason: str,
        actor_user_id: int | None = None,
        now: datetime | None = None,
    ) -> bool:
        current = now or utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                self._sql(
                    "UPDATE portal_sessions SET revoked_at = ?, revoked_by = ?, revocation_reason = ? "
                    "WHERE id = ? AND user_id = ? AND revoked_at IS NULL"
                ),
                (dt(current), actor_user_id or user_id, reason, session_id, user_id),
            )
            if cur.rowcount:
                self._record_router_sign_in_event(
                    conn,
                    user_id,
                    session_id,
                    f"session_revoked_{reason}",
                    current,
                    actor_user_id or user_id,
                )
            return bool(cur.rowcount)

    def revoke_all_router_sign_ins(
        self,
        user_id: int,
        reason: str,
        actor_user_id: int | None = None,
        now: datetime | None = None,
    ) -> int:
        current = now or utc_now()
        with self._connect() as conn:
            rows = conn.execute(
                self._sql("SELECT id FROM portal_sessions WHERE user_id = ? AND revoked_at IS NULL"),
                (user_id,),
            ).fetchall()
            cur = conn.execute(
                self._sql(
                    "UPDATE portal_sessions SET revoked_at = ?, revoked_by = ?, revocation_reason = ? "
                    "WHERE user_id = ? AND revoked_at IS NULL"
                ),
                (dt(current), actor_user_id, reason, user_id),
            )
            for row in rows:
                self._record_router_sign_in_event(
                    conn,
                    user_id,
                    int(row["id"]),
                    f"session_revoked_{reason}",
                    current,
                    actor_user_id,
                )
            return int(cur.rowcount or 0)

    def purge_router_sign_ins(
        self,
        now: datetime | None = None,
        retention_days: int = 30,
    ) -> int:
        current = now or utc_now()
        cutoff = current - timedelta(days=retention_days)
        with self._connect() as conn:
            cur = conn.execute(
                self._sql(
                    "DELETE FROM portal_sessions WHERE "
                    "(revoked_at IS NOT NULL AND revoked_at < ?) OR "
                    "(revoked_at IS NULL AND created_at < ?)"
                ),
                (dt(cutoff), _router_sign_in_created_after(cutoff)),
            )
            return int(cur.rowcount or 0)

    def _executemany(self, conn: Any, query: str, params: list[tuple[Any, ...]]) -> None:
        sql = self._sql(query)
        if not params:
            return
        if self.dialect == "postgres":
            with conn.cursor() as cur:
                cur.executemany(sql, params)
            return
        conn.executemany(sql, params)

    def _insert_or_ignore_redemption(self, conn: Any, session_id: int, user_id: int, redeemed_at: str) -> None:
        if self.dialect == "postgres":
            conn.execute(
                self._sql(
                    "INSERT INTO session_redemptions(session_id, user_id, redeemed_at) VALUES (?, ?, ?) "
                    "ON CONFLICT (session_id, user_id) DO NOTHING"
                ),
                (session_id, user_id, redeemed_at),
            )
            return
        conn.execute(
            self._sql("INSERT OR IGNORE INTO session_redemptions(session_id, user_id, redeemed_at) VALUES (?, ?, ?)"),
            (session_id, user_id, redeemed_at),
        )

    def _insert_or_ignore_class_member(
        self,
        conn: Any,
        class_id: int,
        user_id: int,
        joined_at: str,
    ) -> None:
        if self.dialect == "postgres":
            conn.execute(
                self._sql(
                    "INSERT INTO class_members(class_id, user_id, role, status, joined_at) "
                    "VALUES (?, ?, 'student', 'active', ?) ON CONFLICT (class_id, user_id) DO NOTHING"
                ),
                (class_id, user_id, joined_at),
            )
            return
        conn.execute(
            self._sql(
                "INSERT OR IGNORE INTO class_members(class_id, user_id, role, status, joined_at) "
                "VALUES (?, ?, 'student', 'active', ?)"
            ),
            (class_id, user_id, joined_at),
        )

    def _insert_returning_id(self, conn: Any, query: str, params: tuple[Any, ...]) -> int:
        if self.dialect == "postgres":
            row = conn.execute(self._sql(query + " RETURNING id"), params).fetchone()
            return int(row["id"])
        cur = conn.execute(self._sql(query), params)
        return int(cur.lastrowid)

    def _move_live_transcribe_to_captions_shelf(self, conn: Any) -> None:
        for table, key, column in (
            ("class_sessions", "id", "session_chat_language_models_json"),
            ("router_model_templates", "user_id", "document_json"),
        ):
            # SQLite can hold text that is not UTF-8. Read as text, one such document fails the whole query.
            stored = f"CAST({column} AS BLOB)" if self.dialect == "sqlite" else column
            rows = conn.execute(
                self._sql(f"SELECT {key} AS id, {stored} AS document FROM {table} WHERE {column} LIKE ? ORDER BY {key}"),
                (f"%{_LIVE_TRANSCRIBE}%",),
            ).fetchall()
            for row in rows:
                moved = _with_live_transcribe_moved(row["document"])
                if moved is None:
                    continue
                # During a deploy the old version can save the same document; its newer text wins.
                conn.execute(
                    self._sql(f"UPDATE {table} SET {column} = ? WHERE {key} = ? AND {stored} = ?"),
                    (moved, row["id"], row["document"]),
                )

    def _starter_template_json(self) -> str:
        from src.infrastructure.vscode.merge_chat_language_models import load_vans_template

        return dump_session_chat_language_models_json(load_vans_template()) or "[]"

    def _starter_sitting_json(self) -> str:
        """The starter as a sitting receives it: only a new Router Model Template gets its Auto Tiers."""
        from src.infrastructure.vscode.merge_chat_language_models import load_vans_template

        return dump_session_chat_language_models_json(without_auto_tiers(load_vans_template())) or "[]"

    def _ensure_router_model_template(self, conn: Any, user_id: int, roles: tuple[str, ...] | list[str]) -> None:
        if "teacher" not in roles and "admin" not in roles:
            return
        existing = conn.execute(
            self._sql("SELECT user_id FROM router_model_templates WHERE user_id = ?"),
            (user_id,),
        ).fetchone()
        if existing:
            return
        conn.execute(
            self._sql(
                "INSERT INTO router_model_templates(user_id, document_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO NOTHING"
            ),
            (user_id, self._starter_template_json(), dt(utc_now())),
        )

    def get_router_model_template(self, user_id: int) -> list[Any] | None:
        with self._connect() as conn:
            row = self._router_model_template_row(conn, user_id)
            if row is None:
                roles = self._roles_for_user(conn, user_id)
                self._ensure_router_model_template(conn, user_id, roles)
                row = self._router_model_template_row(conn, user_id)
        if row is None:
            return None
        return parse_session_chat_language_models_json(row["document_json"])

    def _router_model_template_row(self, conn: Any, user_id: int) -> Any:
        return conn.execute(
            self._sql("SELECT document_json FROM router_model_templates WHERE user_id = ?"),
            (user_id,),
        ).fetchone()

    def save_router_model_template(self, user_id: int, document: list[Any]) -> list[Any]:
        payload = dump_session_chat_language_models_json(document)
        now = dt(utc_now())
        with self._connect() as conn:
            updated = conn.execute(
                self._sql(
                    "UPDATE router_model_templates SET document_json = ?, updated_at = ? WHERE user_id = ?"
                ),
                (payload, now, user_id),
            )
            if updated.rowcount == 0:
                conn.execute(
                    self._sql(
                        "INSERT INTO router_model_templates(user_id, document_json, updated_at) "
                        "VALUES (?, ?, ?)"
                    ),
                    (user_id, payload, now),
                )
        return document

    def is_enabled(self) -> bool:
        return True

    def _roles_for_legacy_role(self, role: str) -> tuple[str, ...]:
        if role == "admin":
            return ("admin", "teacher", "student")
        if role == "teacher":
            return ("teacher", "student")
        return ("student",)

    def _roles_for_email(self, email: str) -> tuple[str, ...]:
        normalized = email.lower()
        domain = normalized.rsplit("@", 1)[-1] if "@" in normalized else ""
        is_teacher = bool(self.settings.auth.teacher_domain and domain == self.settings.auth.teacher_domain)
        is_admin = normalized in self.settings.auth.admin_emails
        if is_admin:
            return ("admin", "teacher", "student")
        if is_teacher:
            return ("teacher", "student")
        return ("student",)

    def _primary_role(self, roles: tuple[str, ...]) -> str:
        for role in ("admin", "teacher", "student"):
            if role in roles:
                return role
        return "student"

    def _role_table_roles(self, conn: Any, user_id: int) -> tuple[str, ...]:
        rows = conn.execute(
            self._sql("SELECT role FROM user_roles WHERE user_id = ? ORDER BY role"),
            (user_id,),
        ).fetchall()
        return tuple(row["role"] for row in rows)

    def role_table_roles(self, user_id: int) -> tuple[str, ...]:
        with self._connect() as conn:
            return self._role_table_roles(conn, user_id)

    def _roles_for_user(self, conn: Any, user_id: int) -> tuple[str, ...]:
        roles = self._role_table_roles(conn, user_id)
        if roles:
            return roles
        row = conn.execute(self._sql("SELECT role FROM users WHERE id = ?"), (user_id,)).fetchone()
        return self._roles_for_legacy_role(row["role"]) if row else ()

    def _with_roles(self, conn: Any, user: dict[str, Any]) -> dict[str, Any]:
        # ADR 0116: only own_picture_url() gives the photo address, so no other answer can show it.
        user.pop("picture_url", None)
        roles = self._roles_for_user(conn, int(user["id"]))
        user["roles"] = list(roles)
        user["role"] = self._primary_role(roles)
        return user

    def _set_roles(self, conn: Any, user_id: int, roles: list[str] | tuple[str, ...]) -> None:
        valid_roles = tuple(role for role in ("admin", "teacher", "student") if role in set(roles))
        if not valid_roles:
            valid_roles = ("student",)
        now = dt(utc_now())
        conn.execute(self._sql("DELETE FROM user_roles WHERE user_id = ?"), (user_id,))
        self._executemany(
            conn,
            "INSERT INTO user_roles(user_id, role, granted_at) VALUES (?, ?, ?)",
            [(user_id, role, now) for role in valid_roles],
        )
        conn.execute(
            self._sql("UPDATE users SET role = ?, updated_at = ? WHERE id = ?"),
            (self._primary_role(valid_roles), now, user_id),
        )
        self._ensure_router_model_template(conn, user_id, valid_roles)

    def upsert_google_user(
        self, email: str, name: str, google_sub: str | None = None, picture_url: str | None = None
    ) -> dict[str, Any]:
        roles = self._roles_for_email(email)
        role = self._primary_role(roles)
        now = dt(utc_now())
        with self._connect() as conn:
            existing = conn.execute(
                self._sql("SELECT * FROM users WHERE email = ?"),
                (email.lower(),),
            ).fetchone()
            if existing:
                conn.execute(
                    self._sql(
                        "UPDATE users SET name = ?, google_sub = COALESCE(?, google_sub), "
                        "picture_url = COALESCE(?, picture_url), updated_at = ? WHERE id = ?"
                    ),
                    (name, google_sub, picture_url, now, existing["id"]),
                )
                if email.lower() in self.settings.auth.admin_emails:
                    self._set_roles(conn, int(existing["id"]), roles)
            else:
                user_id = self._insert_returning_id(
                    conn,
                    "INSERT INTO users(email, name, role, status, google_sub, picture_url, created_at, updated_at) "
                    "VALUES (?, ?, ?, 'active', ?, ?, ?, ?)",
                    (email.lower(), name, role, google_sub, picture_url, now, now),
                )
                self._set_roles(conn, user_id, roles)
            row = conn.execute(
                self._sql("SELECT * FROM users WHERE email = ?"),
                (email.lower(),),
            ).fetchone()
            return self._with_roles(conn, dict(row))

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(self._sql("SELECT * FROM users WHERE id = ?"), (user_id,)).fetchone()
            return self._with_roles(conn, dict(row)) if row else None

    def own_picture_url(self, user_id: int) -> str | None:
        with self._connect() as conn:
            row = conn.execute(self._sql("SELECT picture_url FROM users WHERE id = ?"), (user_id,)).fetchone()
            return row["picture_url"] if row else None

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(self._sql("SELECT * FROM users WHERE email = ?"), (email.lower(),)).fetchone()
            return self._with_roles(conn, dict(row)) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                self._sql("SELECT id, email, name, role, status, created_at FROM users ORDER BY created_at DESC")
            ).fetchall()
            return [self._with_roles(conn, dict(row)) for row in rows]

    def list_teachers_and_class_owners(self) -> list[dict[str, Any]]:
        sql = """
            SELECT id, name, email, owns_class FROM (
                SELECT u.id, u.name, u.email,
                       EXISTS (SELECT 1 FROM classes c WHERE c.teacher_id = u.id) AS owns_class,
                       EXISTS (SELECT 1 FROM user_roles r
                               WHERE r.user_id = u.id AND r.role IN ('teacher', 'admin')) AS has_role
                FROM users u
            ) listed
            WHERE owns_class OR has_role
            ORDER BY name, email
        """
        with self._connect() as conn:
            return [
                {**dict(row), "owns_class": bool(row["owns_class"])}
                for row in conn.execute(self._sql(sql)).fetchall()
            ]

    def update_user(
        self,
        user_id: int,
        role: str | None = None,
        status: str | None = None,
        roles: list[str] | None = None,
    ) -> dict[str, Any] | None:
        fields = []
        values: list[Any] = []
        if role:
            fields.append("role = ?")
            values.append(role)
        if status:
            fields.append("status = ?")
            values.append(status)
        if not fields and roles is None:
            return self.get_user(user_id)
        with self._connect() as conn:
            if fields:
                fields.append("updated_at = ?")
                values.append(dt(utc_now()))
                values.append(user_id)
                conn.execute(self._sql(f"UPDATE users SET {', '.join(fields)} WHERE id = ?"), values)
            if roles is not None:
                self._set_roles(conn, user_id, roles)
            elif role:
                self._set_roles(conn, user_id, self._roles_for_legacy_role(role))
            if status == "inactive":
                conn.execute(
                    self._sql("UPDATE api_keys SET enabled = ? WHERE user_id = ?"),
                    (self._disabled_enabled_value(), user_id),
                )
            if status == "inactive" or roles is not None or role is not None:
                session_rows = conn.execute(
                    self._sql(
                        "SELECT id FROM portal_sessions WHERE user_id = ? AND revoked_at IS NULL"
                    ),
                    (user_id,),
                ).fetchall()
                reason = "user_suspended" if status == "inactive" else "roles_changed"
                changed_at = utc_now()
                conn.execute(
                    self._sql(
                        "UPDATE portal_sessions SET revoked_at = ?, revocation_reason = ? "
                        "WHERE user_id = ? AND revoked_at IS NULL"
                    ),
                    (
                        dt(changed_at),
                        reason,
                        user_id,
                    ),
                )
                for session_row in session_rows:
                    self._record_router_sign_in_event(
                        conn,
                        user_id,
                        int(session_row["id"]),
                        f"session_revoked_{reason}",
                        changed_at,
                    )
        return self.get_user(user_id)

    def _hash_key(self, api_key: str) -> str:
        return hashlib.sha256(api_key.encode("utf-8")).hexdigest()

    def _make_key(self, *parts: object) -> str:
        payload = ":".join(str(p) for p in parts)
        digest = hmac.new(
            self.settings.auth.session_secret.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return "vcr_sk_" + digest

    def verify_api_key(self, api_key: str) -> tuple[bool, str | None]:
        context = self.verify_api_key_context(api_key)
        return (context is not None, context.teacher_name if context else None)

    def verify_api_key_with_reason(
        self,
        api_key: str,
        *,
        now: datetime | None = None,
        last_used_write_interval: timedelta | None = None,
        record_use: bool = True,
    ) -> tuple[AuthContext | None, str | None]:
        """Check one key. A pass writes `last_used_at`, unless `record_use` is False.

        `/v1/*` leaves `last_used_write_interval` unset and writes on every pass. The
        Key Check passes a minute, so a key's `last_used_at` is written at most once
        in that interval (ADR 0077). `now` is the moment the check is made. A check
        that only looks, such as the student Standing (ADR 0113), sets `record_use=False`.
        """
        from src.infrastructure.auth.client_api_key import normalize_api_key

        api_key = normalize_api_key(api_key)
        if not api_key:
            return None, "missing"
        now = now or utc_now()
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    """
                    SELECT k.*, u.email, u.name, u.role, u.status AS user_status,
                           s.class_id, s.expires_at AS session_expires_at, s.status AS session_status,
                           s.session_at AS session_starts_at,
                           c.status AS class_status, c.ends_at AS class_ends_at
                    FROM api_keys k
                    JOIN users u ON u.id = k.user_id
                    LEFT JOIN class_sessions s ON s.id = k.session_id
                    LEFT JOIN classes c ON c.id = s.class_id
                    WHERE k.key_hash = ?
                    """
                ),
                (self._hash_key(api_key),),
            ).fetchone()
            if not row:
                return None, "invalid"
            if row["user_status"] != "active":
                return None, "disabled"
            if not bool(row["enabled"]):
                # A Personal API Key is turned off only when a newer one replaces it
                # (or its user is disabled, answered above), so it is `invalid` (ADR 0077).
                return None, "invalid" if row["session_id"] is None else "disabled"
            expires_at = parse_dt(row["expires_at"])
            session_expires_at = parse_dt(row["session_expires_at"])
            if expires_at and now >= expires_at:
                return None, "expired"
            # Session lifecycle is expires_at (status is a derived/legacy field).
            if row["session_id"] and session_expires_at and now >= session_expires_at:
                return None, "expired"
            session_starts_at = parse_dt(row["session_starts_at"])
            if row["session_id"] and session_starts_at and now < session_starts_at:
                return None, "not_started"
            # The Class part follows the one Class rule (ADR 0103). A key whose
            # Class Session or Class row is gone has no Class in progress.
            if row["session_id"] and (
                row["class_status"] is None
                or not class_in_progress({"status": row["class_status"], "ends_at": row["class_ends_at"]}, now)
            ):
                return None, "expired"
            last_used_at = parse_dt(row["last_used_at"])
            if record_use and (
                last_used_write_interval is None
                or last_used_at is None
                or now - last_used_at >= last_used_write_interval
            ):
                conn.execute(
                    self._sql("UPDATE api_keys SET last_used_at = ? WHERE id = ?"),
                    (dt(now), row["id"]),
                )
            roles = self._roles_for_user(conn, int(row["user_id"]))
            return (
                AuthContext(
                    user_id=row["user_id"],
                    email=row["email"],
                    name=row["name"],
                    role=self._primary_role(roles),
                    roles=roles,
                    is_admin="admin" in roles,
                    api_key_id=row["id"],
                    session_id=row["session_id"],
                    class_id=row["class_id"],
                    key_prefix=row["key_prefix"],
                ),
                None,
            )

    def verify_api_key_context(self, api_key: str) -> AuthContext | None:
        context, _ = self.verify_api_key_with_reason(api_key)
        return context

    def issue_long_lived_key(self, user_id: int) -> str:
        raw = "vcr_sk_" + secrets.token_hex(32)
        now = dt(utc_now())
        with self._connect() as conn:
            conn.execute(
                self._sql("UPDATE api_keys SET enabled = ? WHERE user_id = ? AND session_id IS NULL"),
                (self._disabled_enabled_value(), user_id),
            )
            conn.execute(
                self._sql("INSERT INTO api_keys(user_id, key_hash, key_prefix, created_at) VALUES (?, ?, ?, ?)"),
                (user_id, self._hash_key(raw), raw[:14], now),
            )
        return raw

    def classroom_api_key(self, user_id: int, session_id: int) -> str:
        """The Classroom API Key a redeem of this student into this sitting returns. Writes nothing."""
        return self._make_key("session", session_id, user_id)

    def issue_session_key(self, user_id: int, session_id: int) -> str:
        raw = self._make_key("session", session_id, user_id)
        now = dt(utc_now())
        key_hash = self._hash_key(raw)
        enabled = True if self.dialect == "postgres" else 1
        with self._connect() as conn:
            session = conn.execute(
                self._sql("SELECT expires_at FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            if session is None:
                raise ValueError("session not found")
            existing = conn.execute(
                self._sql("SELECT id FROM api_keys WHERE user_id = ? AND session_id = ?"),
                (user_id, session_id),
            ).fetchone()
            if existing:
                conn.execute(
                    self._sql(
                        "UPDATE api_keys SET key_hash = ?, key_prefix = ?, expires_at = ?, enabled = ? "
                        "WHERE id = ?"
                    ),
                    (key_hash, raw[:14], session["expires_at"], enabled, existing["id"]),
                )
            else:
                conn.execute(
                    self._sql(
                        "INSERT INTO api_keys(user_id, session_id, key_hash, key_prefix, expires_at, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)"
                    ),
                    (user_id, session_id, key_hash, raw[:14], session["expires_at"], now),
                )
        return raw

    def seat_session_ids(self, user_id: int) -> list[int]:
        """The Class Sessions in which the user holds a seat, newest seat first."""
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    "SELECT session_id FROM session_redemptions WHERE user_id = ? "
                    "ORDER BY redeemed_at DESC, session_id DESC"
                ),
                (user_id,),
            ).fetchall()
            return [int(row["session_id"]) for row in rows]

    def get_active_keys(self, user_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    """
                    SELECT k.id, k.key_prefix, k.expires_at, k.enabled, s.id AS session_id,
                           c.name AS class_name, s.name AS session_name, s.session_at
                    FROM api_keys k
                    LEFT JOIN class_sessions s ON s.id = k.session_id
                    LEFT JOIN classes c ON c.id = s.class_id
                    WHERE k.user_id = ? AND k.enabled = ?
                    ORDER BY k.created_at DESC
                    """
                ),
                (user_id, True if self.dialect == "postgres" else 1),
            ).fetchall()
            return [dict(row) for row in rows]

    def create_class(
        self,
        teacher_id: int,
        name: str,
        ends_at: str | None,
    ) -> dict[str, Any]:
        now = dt(utc_now())
        with self._connect() as conn:
            class_id = self._insert_returning_id(
                conn,
                "INSERT INTO classes(name, teacher_id, ends_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, teacher_id, ends_at, now, now),
            )
            row = conn.execute(self._sql("SELECT * FROM classes WHERE id = ?"), (class_id,)).fetchone()
            return dict(row)

    def get_class(self, class_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(self._sql("SELECT * FROM classes WHERE id = ?"), (class_id,)).fetchone()
            return dict(row) if row else None

    def list_classes(self, teacher_id: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT c.*, u.name AS teacher_name, u.email AS teacher_email,
                   (SELECT COUNT(*) FROM class_members m WHERE m.class_id = c.id) AS member_count
            FROM classes c JOIN users u ON u.id = c.teacher_id
        """
        params: tuple[Any, ...] = ()
        if teacher_id is not None:
            sql += " WHERE c.teacher_id = ?"
            params = (teacher_id,)
        sql += " ORDER BY c.created_at DESC"
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(self._sql(sql), params).fetchall()]

    def set_class_status(self, class_id: int, status: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            conn.execute(
                self._sql("UPDATE classes SET status = ?, updated_at = ? WHERE id = ?"),
                (status, dt(utc_now()), class_id),
            )
        return self.get_class(class_id)

    def create_class_session(
        self,
        class_id: int,
        created_by: int,
        name: str,
        session_at: str | None = None,
        expires_at: str | None = None,
        agent_action_audit: AgentActionAudit | None = None,
    ) -> dict[str, Any]:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("課堂名稱不可為空")
        klass = self.get_class(class_id)
        if not klass or klass["status"] != "active":
            raise ValueError("class is not active")
        start = _aware(parse_dt(session_at)) if session_at else utc_now()
        if start is None:
            raise ValueError("invalid session_at")
        end = _aware(parse_dt(expires_at)) if expires_at else start + _DEFAULT_SESSION_LENGTH
        if end is None:
            raise ValueError("invalid expires_at")
        _check_session_window(start, end)
        invite_code = secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:8].upper()
        now = dt(utc_now())
        from src.domain.course_catalog import DEFAULT_COURSE_CATALOG_YAML

        owner_template = self.get_router_model_template(int(klass["teacher_id"]))
        document_json = dump_session_chat_language_models_json(
            owner_template if owner_template is not None else json.loads(self._starter_sitting_json())
        )

        with self._connect() as conn:
            session_id = self._insert_returning_id(
                conn,
                """
                INSERT INTO class_sessions(
                    class_id, invite_code, expires_at, session_at, name, created_by, created_at,
                    course_catalog_yaml, session_chat_language_models_json, classroom_model_choice
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    class_id,
                    invite_code,
                    dt(end),
                    dt(start),
                    cleaned_name,
                    created_by,
                    now,
                    DEFAULT_COURSE_CATALOG_YAML,
                    document_json,
                    AUTOMATIC_MODELS,
                ),
            )
            row = conn.execute(
                self._sql("SELECT * FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            if agent_action_audit is not None:
                self._insert_agent_action_audit(
                    conn,
                    AgentActionAudit(
                        actor_user_id=agent_action_audit.actor_user_id,
                        action=agent_action_audit.action,
                        class_id=agent_action_audit.class_id,
                        session_id=session_id,
                        arguments=agent_action_audit.arguments,
                        invocation_channel=agent_action_audit.invocation_channel,
                    ),
                )
            return self._public_class_session(row)

    def list_class_sessions(self, class_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    """
                    SELECT s.*,
                           (
                               SELECT COUNT(*)
                               FROM session_redemptions r
                               WHERE r.session_id = s.id
                           ) AS redemption_count
                    FROM class_sessions s
                    WHERE s.class_id = ?
                    ORDER BY COALESCE(s.session_at, s.created_at) DESC
                    """
                ),
                (class_id,),
            ).fetchall()
            return [self._public_class_session(row) for row in rows]

    def list_class_sessions_of_classes(self, class_ids: list[int]) -> list[dict[str, Any]]:
        """The Class Sessions of many Classes in one query (ADR 0104): only the fields
        Teacher Classes needs (`id`, `class_id`, `name`, `session_at`, `expires_at`), in no order."""
        ids = [int(class_id) for class_id in class_ids]
        if not ids:
            return []
        placeholders = ", ".join("?" for _ in ids)
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    f"""
                    SELECT id, class_id, name, session_at, expires_at
                    FROM class_sessions
                    WHERE class_id IN ({placeholders})
                    """
                ),
                tuple(ids),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_class_session(self, session_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT * FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            return self._public_class_session(row) if row else None

    @staticmethod
    def _public_class_session(row: Any) -> dict[str, Any]:
        data = dict(row)
        data.pop("model_allowlist_json", None)
        data.pop("decision_model_allowlist_json", None)
        data.pop("decision_enabled", None)
        document = parse_session_chat_language_models_json(
            data.pop("session_chat_language_models_json", None)
        )
        data["session_chat_language_models"] = document
        data["model_allowlist"] = allowlist_from_document(document)
        stored = data.get("decision_model")
        data["decision_model"] = stored if isinstance(stored, str) else ""
        return data

    def _session_status_for_expires(self, expires: datetime, now: datetime | None = None) -> str:
        current = now or utc_now()
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return "active" if expires > current else "ended"

    def _apply_session_expires(
        self,
        conn: Any,
        session_id: int,
        expires: datetime,
    ) -> None:
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        expires_value = dt(expires)
        derived_status = self._session_status_for_expires(expires)
        conn.execute(
            self._sql("UPDATE class_sessions SET expires_at = ?, status = ? WHERE id = ?"),
            (expires_value, derived_status, session_id),
        )
        conn.execute(
            self._sql("UPDATE api_keys SET expires_at = ? WHERE session_id = ?"),
            (expires_value, session_id),
        )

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
        decision_model: Any = DECISION_MODEL_UNCHANGED,
        classroom_model_choice: Any = CLASSROOM_MODEL_CHOICE_UNCHANGED,
        agent_action_audit: AgentActionAudit | None = None,
        session_at: str | None = None,
    ) -> dict[str, Any] | None:
        if (
            session_at is None
            and expires_at is None
            and name is None
            and image_generation_enabled is None
            and tts_enabled is None
            and speech_transcription_enabled is None
            and prompt_logging_enabled is None
            and web_search_enabled is None
            and status is None
            and course_catalog_yaml is None
            and seat_limit is None
            and model_allowlist is MODEL_ALLOWLIST_UNCHANGED
            and session_chat_language_models is SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED
            and decision_model is DECISION_MODEL_UNCHANGED
            and classroom_model_choice is CLASSROOM_MODEL_CHOICE_UNCHANGED
        ):
            raise ValueError("nothing to update")
        if status is not None and status not in {"active", "ended"}:
            raise ValueError("invalid session status")
        # Lifecycle truth is expires_at. status=ended => expire now; status=active alone is invalid.
        if status == "active" and expires_at is None:
            raise ValueError("重新開啟課堂請設定未來的到期時間")
        # Ending now is not a window edit, so a sitting that has not started yet can still end.
        ending_now = status == "ended" and expires_at is None
        if ending_now:
            expires_at = dt(utc_now())
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT id, session_at, expires_at FROM class_sessions WHERE id = ? AND class_id = ?"),
                (session_id, class_id),
            ).fetchone()
            if not row:
                return None
            new_start = _aware(parse_dt(row["session_at"]))
            new_end = _aware(parse_dt(row["expires_at"]))
            if session_at is not None:
                new_start = _aware(parse_dt(session_at)) if session_at.strip() else None
                if new_start is None:
                    raise ValueError("開始時間不可清空" if not session_at.strip() else "invalid session_at")
            if expires_at is not None:
                new_end = _aware(parse_dt(expires_at))
                if new_end is None:
                    raise ValueError("invalid expires_at")
            if (session_at is not None or (expires_at is not None and not ending_now)) and new_start and new_end:
                _check_session_window(new_start, new_end)
            if session_at is not None:
                conn.execute(
                    self._sql("UPDATE class_sessions SET session_at = ? WHERE id = ?"),
                    (dt(new_start), session_id),
                )
            if name is not None:
                cleaned_name = name.strip()
                if not cleaned_name:
                    raise ValueError("課堂名稱不可為空")
                conn.execute(
                    self._sql("UPDATE class_sessions SET name = ? WHERE id = ?"),
                    (cleaned_name, session_id),
                )
            if expires_at is not None:
                self._apply_session_expires(conn, session_id, new_end)
            if image_generation_enabled is not None:
                conn.execute(
                    self._sql("UPDATE class_sessions SET image_generation_enabled = ? WHERE id = ?"),
                    (self._bool_storage_value(image_generation_enabled), session_id),
                )
            if tts_enabled is not None:
                conn.execute(
                    self._sql("UPDATE class_sessions SET tts_enabled = ? WHERE id = ?"),
                    (self._bool_storage_value(tts_enabled), session_id),
                )
            if speech_transcription_enabled is not None:
                conn.execute(
                    self._sql(
                        "UPDATE class_sessions SET speech_transcription_enabled = ? WHERE id = ?"
                    ),
                    (self._bool_storage_value(speech_transcription_enabled), session_id),
                )
            if decision_model is not DECISION_MODEL_UNCHANGED:
                conn.execute(
                    self._sql("UPDATE class_sessions SET decision_model = ? WHERE id = ?"),
                    (normalize_decision_model(decision_model), session_id),
                )
            if prompt_logging_enabled is not None:
                conn.execute(
                    self._sql("UPDATE class_sessions SET prompt_logging_enabled = ? WHERE id = ?"),
                    (self._bool_storage_value(prompt_logging_enabled), session_id),
                )
            if web_search_enabled is not None:
                conn.execute(
                    self._sql("UPDATE class_sessions SET web_search_enabled = ? WHERE id = ?"),
                    (self._bool_storage_value(web_search_enabled), session_id),
                )
            if course_catalog_yaml is not None:
                from src.domain.course_catalog import normalize_course_catalog_yaml

                normalized = normalize_course_catalog_yaml(course_catalog_yaml)
                conn.execute(
                    self._sql("UPDATE class_sessions SET course_catalog_yaml = ? WHERE id = ?"),
                    (normalized, session_id),
                )
            if seat_limit is not None:
                conn.execute(
                    self._sql("UPDATE class_sessions SET seat_limit = ? WHERE id = ?"),
                    (int(seat_limit), session_id),
                )
            if classroom_model_choice is not CLASSROOM_MODEL_CHOICE_UNCHANGED:
                conn.execute(
                    self._sql("UPDATE class_sessions SET classroom_model_choice = ? WHERE id = ?"),
                    (normalize_classroom_model_choice(classroom_model_choice), session_id),
                )
            if session_chat_language_models is not SESSION_CHAT_LANGUAGE_MODELS_UNCHANGED:
                conn.execute(
                    self._sql(
                        "UPDATE class_sessions SET session_chat_language_models_json = ? WHERE id = ?"
                    ),
                    (dump_session_chat_language_models_json(session_chat_language_models), session_id),
                )
            elif model_allowlist is not MODEL_ALLOWLIST_UNCHANGED and model_allowlist is not None:
                current_row = conn.execute(
                    self._sql(
                        "SELECT session_chat_language_models_json FROM class_sessions WHERE id = ?"
                    ),
                    (session_id,),
                ).fetchone()
                current = parse_session_chat_language_models_json(
                    current_row["session_chat_language_models_json"] if current_row else None
                )
                document = filter_chat_language_models(current or [], model_allowlist)
                conn.execute(
                    self._sql(
                        "UPDATE class_sessions SET session_chat_language_models_json = ? WHERE id = ?"
                    ),
                    (dump_session_chat_language_models_json(document), session_id),
                )
            updated = conn.execute(
                self._sql("SELECT * FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            if updated is not None and agent_action_audit is not None:
                self._insert_agent_action_audit(conn, agent_action_audit)
            return self._public_class_session(updated) if updated else None

    def get_classroom_model_choice(self, session_id: int) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT classroom_model_choice FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
        if not row:
            return None
        value = row["classroom_model_choice"]
        if value in {PICKED_MODELS, AUTOMATIC_MODELS}:
            return value
        return None

    def get_session_model_allowlist(self, session_id: int) -> list[str] | None:
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    "SELECT session_chat_language_models_json FROM class_sessions WHERE id = ?"
                ),
                (session_id,),
            ).fetchone()
            if not row:
                return None
            document = parse_session_chat_language_models_json(
                row["session_chat_language_models_json"]
            )
            if document is None:
                return []
            return allowlist_from_document(document)

    def classroom_api_key_session_allowlist(
        self, api_key: str
    ) -> tuple[bool, list[str] | None]:
        valid, document = self.classroom_api_key_session_chat_language_models(api_key)
        if not valid:
            return False, None
        return True, allowlist_from_document(document)

    def classroom_api_key_session_chat_language_models(
        self, api_key: str
    ) -> tuple[bool, list[Any] | None]:
        from src.infrastructure.auth.client_api_key import normalize_api_key

        api_key = normalize_api_key(api_key)
        if not api_key:
            return False, None
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    """
                    SELECT k.enabled, k.session_id, u.status AS user_status,
                           s.session_chat_language_models_json
                    FROM api_keys k
                    JOIN users u ON u.id = k.user_id
                    LEFT JOIN class_sessions s ON s.id = k.session_id
                    WHERE k.key_hash = ?
                    """
                ),
                (self._hash_key(api_key),),
            ).fetchone()
            if not row:
                return False, None
            if not bool(row["enabled"]) or row["user_status"] != "active":
                return False, None
            if not row["session_id"]:
                return True, None
            document = parse_session_chat_language_models_json(
                row["session_chat_language_models_json"]
            )
            if document is None:
                return True, []
            return True, student_side_document(document)

    def get_course_catalog_yaml_for_api_key(self, api_key: str) -> str | None:
        from src.domain.course_catalog import DEFAULT_COURSE_CATALOG_YAML
        from src.infrastructure.auth.client_api_key import normalize_api_key

        api_key = normalize_api_key(api_key)
        if not api_key:
            return None
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    """
                    SELECT k.enabled, k.session_id, u.status AS user_status, s.course_catalog_yaml
                    FROM api_keys k
                    JOIN users u ON u.id = k.user_id
                    LEFT JOIN class_sessions s ON s.id = k.session_id
                    WHERE k.key_hash = ?
                    """
                ),
                (self._hash_key(api_key),),
            ).fetchone()
            if not row:
                return None
            if not bool(row["enabled"]) or row["user_status"] != "active":
                return None
            if not row["session_id"]:
                return None
            yaml_text = row["course_catalog_yaml"]
            if yaml_text is None or yaml_text == "":
                return DEFAULT_COURSE_CATALOG_YAML
            return str(yaml_text)

    def is_image_generation_enabled(self, session_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT image_generation_enabled FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            if not row:
                return False
            value = row["image_generation_enabled"]
            if isinstance(value, bool):
                return value
            return bool(int(value or 0))

    def is_tts_enabled(self, session_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT tts_enabled FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            if not row:
                return False
            value = row["tts_enabled"]
            if isinstance(value, bool):
                return value
            return bool(int(value or 0))

    def get_decision_model(self, session_id: int) -> str:
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT decision_model FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            if not row:
                return ""
            value = row["decision_model"] if "decision_model" in row.keys() else ""
            return value if isinstance(value, str) else ""

    def get_session_chat_language_models(self, session_id: int) -> list[Any] | None:
        """The stored Session Chat Language Models document, as saved (router-only fields kept)."""
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    "SELECT session_chat_language_models_json FROM class_sessions WHERE id = ?"
                ),
                (session_id,),
            ).fetchone()
            if not row:
                return None
            return parse_session_chat_language_models_json(
                row["session_chat_language_models_json"]
            )

    def get_shelf_model_ids(self, session_id: int, shelf_key: str) -> list[str]:
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    "SELECT session_chat_language_models_json FROM class_sessions WHERE id = ?"
                ),
                (session_id,),
            ).fetchone()
            if not row:
                return []
            document = parse_session_chat_language_models_json(
                row["session_chat_language_models_json"]
            )
            return shelf_model_ids(document, shelf_key)

    def is_speech_transcription_enabled(self, session_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT speech_transcription_enabled FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            if not row:
                return False
            value = row["speech_transcription_enabled"]
            if value is None:
                return False
            if isinstance(value, bool):
                return value
            return bool(int(value or 0))

    def is_prompt_logging_enabled(self, session_id: int) -> bool:
        return self._session_switch(session_id, "prompt_logging_enabled", default=True)

    def is_web_search_enabled(self, session_id: int) -> bool:
        return self._session_switch(session_id, "web_search_enabled", default=False)

    def _session_switch(self, session_id: int, column: str, *, default: bool) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                self._sql(f"SELECT {column} FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
            if not row:
                return default
            value = row[column]
            if value is None:
                return default
            if isinstance(value, bool):
                return value
            return bool(int(value or 0))

    def _live_session_by_invite(self, conn: Any, invite_code: str) -> dict[str, Any]:
        session = conn.execute(
            self._sql(
                """
                SELECT s.*, c.name AS class_name, c.status AS class_status
                FROM class_sessions s JOIN classes c ON c.id = s.class_id
                WHERE s.invite_code = ?
                """
            ),
            (invite_code.strip().upper(),),
        ).fetchone()
        if not session or session["class_status"] != "active":
            raise RedeemRefusedError(RedeemRefusedError.INVALID_INVITE, "invalid invite")
        expires = parse_dt(session["expires_at"])
        if expires is None or utc_now() >= expires:
            raise RedeemRefusedError(RedeemRefusedError.EXPIRED_INVITE, "expired invite")
        starts = parse_dt(session["session_at"])
        if starts is not None and utc_now() < starts:
            raise ValueError(f"課堂尚未開始，開始時間 {dt(starts)}，請在開始後再領取")
        return dict(session)

    def _synthetic_nickname_email(self, class_id: int, nickname: str) -> str:
        digest = hashlib.sha256(f"{class_id}\0{nickname}".encode("utf-8")).hexdigest()[:32]
        return f"nn.{class_id}.{digest}@nickname.invalid"

    def _has_classroom_nickname(self, conn: Any, class_id: int, user_id: int) -> bool:
        row = conn.execute(
            self._sql(
                "SELECT 1 AS n FROM class_members "
                "WHERE class_id = ? AND user_id = ? AND classroom_nickname IS NOT NULL"
            ),
            (class_id, user_id),
        ).fetchone()
        return row is not None

    def _nickname_user_id(self, conn: Any, class_id: int, nickname: str) -> int | None:
        row = conn.execute(
            self._sql(
                "SELECT user_id FROM class_members WHERE class_id = ? AND classroom_nickname = ?"
            ),
            (class_id, nickname),
        ).fetchone()
        return int(row["user_id"]) if row else None

    def _is_unique_violation(self, exc: BaseException) -> bool:
        if type(exc).__name__ in {"IntegrityError", "UniqueViolation"}:
            return True
        orig = getattr(exc, "orig", None)
        return orig is not None and type(orig).__name__ in {"IntegrityError", "UniqueViolation"}

    def _get_or_create_nickname_user(self, conn: Any, class_id: int, nickname: str) -> int:
        existing = self._nickname_user_id(conn, class_id, nickname)
        if existing is not None:
            return existing
        now = dt(utc_now())
        conn.execute("SAVEPOINT nickname_create")
        try:
            user_id = self._insert_returning_id(
                conn,
                "INSERT INTO users(email, name, role, status, google_sub, created_at, updated_at) "
                "VALUES (?, ?, 'student', 'active', NULL, ?, ?)",
                (self._synthetic_nickname_email(class_id, nickname), nickname, now, now),
            )
            self._set_roles(conn, user_id, ("student",))
            conn.execute(
                self._sql(
                    "INSERT INTO class_members(class_id, user_id, role, status, joined_at, classroom_nickname) "
                    "VALUES (?, ?, 'student', 'active', ?, ?)"
                ),
                (class_id, user_id, now, nickname),
            )
            conn.execute("RELEASE SAVEPOINT nickname_create")
            return user_id
        except Exception as exc:
            conn.execute("ROLLBACK TO SAVEPOINT nickname_create")
            conn.execute("RELEASE SAVEPOINT nickname_create")
            if not self._is_unique_violation(exc):
                raise
            raced = self._nickname_user_id(conn, class_id, nickname)
            if raced is None:
                raise
            return raced

    def redeem_invite(self, invite_code: str, user_id: int, *, own_class_only: bool = False) -> dict[str, Any]:
        with self._connect() as conn:
            session = self._live_session_by_invite(conn, invite_code)
            session_id = int(session["id"])
            if own_class_only and not self._has_classroom_nickname(conn, int(session["class_id"]), user_id):
                raise RedeemRefusedError(RedeemRefusedError.OTHER_CLASS_INVITE, OTHER_CLASS_INVITE_NOTICE)
            seat_limit = self._lock_class_session(conn, session_id)
            self._reject_if_user_inactive(conn, user_id, "此學生已被停用，無法領取")
            self._reject_if_session_seats_full(conn, session_id, user_id, seat_limit)
            now = dt(utc_now())
            self._insert_or_ignore_redemption(conn, session_id, user_id, now or "")
            self._insert_or_ignore_class_member(conn, int(session["class_id"]), user_id, now or "")
        key = self.issue_session_key(user_id, session_id)
        return {"api_key": key, "session": session}

    def _reject_if_user_inactive(self, conn: Any, user_id: int, message: str) -> None:
        status_row = conn.execute(
            self._sql("SELECT status FROM users WHERE id = ?"),
            (user_id,),
        ).fetchone()
        if status_row is not None and status_row["status"] != "active":
            raise ValueError(message)

    def _session_seat_count(self, conn: Any, session_id: int) -> int:
        row = conn.execute(
            self._sql("SELECT COUNT(*) AS n FROM session_redemptions WHERE session_id = ?"),
            (session_id,),
        ).fetchone()
        return int(row["n"] if row else 0)

    def _reject_if_session_seats_full(
        self, conn: Any, session_id: int, user_id: int | None, seat_limit: int
    ) -> None:
        if user_id is not None and self._has_session_redemption(conn, session_id, user_id):
            return
        if self._session_seat_count(conn, session_id) >= seat_limit:
            raise ValueError("此課堂座位已滿，無法領取")

    def _has_session_redemption(self, conn: Any, session_id: int, user_id: int) -> bool:
        row = conn.execute(
            self._sql("SELECT 1 AS n FROM session_redemptions WHERE session_id = ? AND user_id = ?"),
            (session_id, user_id),
        ).fetchone()
        return row is not None

    def _lock_class_session(self, conn: Any, session_id: int) -> int:
        if self.dialect == "postgres":
            row = conn.execute(
                self._sql("SELECT seat_limit FROM class_sessions WHERE id = ? FOR UPDATE"),
                (session_id,),
            ).fetchone()
        else:
            conn.execute(
                self._sql("UPDATE class_sessions SET seat_limit = seat_limit WHERE id = ?"),
                (session_id,),
            )
            row = conn.execute(
                self._sql("SELECT seat_limit FROM class_sessions WHERE id = ?"),
                (session_id,),
            ).fetchone()
        if row is None or row["seat_limit"] is None:
            return 60
        return int(row["seat_limit"])

    def redeem_invite_with_nickname(self, invite_code: str, nickname: str) -> dict[str, Any]:
        with self._connect() as conn:
            session = self._live_session_by_invite(conn, invite_code)
            class_id = int(session["class_id"])
            session_id = int(session["id"])
            seat_limit = self._lock_class_session(conn, session_id)
            existing_user_id = self._nickname_user_id(conn, class_id, nickname)
            if existing_user_id is not None:
                self._reject_if_user_inactive(conn, existing_user_id, "此暱稱已被停用，無法領取")
            self._reject_if_session_seats_full(conn, session_id, existing_user_id, seat_limit)
            user_id = self._get_or_create_nickname_user(conn, class_id, nickname)
            now = dt(utc_now())
            self._insert_or_ignore_redemption(conn, session_id, user_id, now or "")
        key = self.issue_session_key(user_id, session_id)
        return {"api_key": key, "session": session}

    def try_consume_handoff_nonce(self, nonce: str) -> bool:
        cleaned = (nonce or "").strip()
        if not cleaned:
            return False
        now = dt(utc_now())
        with self._connect() as conn:
            if self.dialect == "postgres":
                cursor = conn.execute(
                    self._sql(
                        "INSERT INTO extension_handoff_nonces(nonce, created_at) VALUES (?, ?) "
                        "ON CONFLICT (nonce) DO NOTHING"
                    ),
                    (cleaned, now),
                )
            else:
                cursor = conn.execute(
                    self._sql(
                        "INSERT OR IGNORE INTO extension_handoff_nonces(nonce, created_at) VALUES (?, ?)"
                    ),
                    (cleaned, now),
                )
            return int(cursor.rowcount or 0) > 0

    def list_session_redemptions(self, class_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    """
                    SELECT s.id AS session_id, s.invite_code, s.expires_at, r.redeemed_at,
                           u.id AS user_id, u.name, u.email, u.status,
                           m.classroom_nickname
                    FROM class_sessions s
                    LEFT JOIN session_redemptions r ON r.session_id = s.id
                    LEFT JOIN users u ON u.id = r.user_id
                    LEFT JOIN class_members m ON m.user_id = r.user_id AND m.class_id = s.class_id
                    WHERE s.class_id = ?
                    ORDER BY s.created_at DESC, r.redeemed_at DESC
                    """
                ),
                (class_id,),
            ).fetchall()
            items = []
            for row in rows:
                item = dict(row)
                nickname = item.get("classroom_nickname")
                if nickname:
                    item["name"] = nickname
                    item["email"] = None
                items.append(item)
            return items

    def set_class_member_user_status(
        self, class_id: int, user_id: int, status: str
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                self._sql("SELECT 1 AS n FROM class_members WHERE class_id = ? AND user_id = ?"),
                (class_id, user_id),
            ).fetchone()
            if row is None:
                return None
        return self.update_user(user_id, status=status)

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
        raw_prompt, final_prompt, message_preview, messages_json, response_preview = (
            _without_nul(text)
            for text in (raw_prompt, final_prompt, message_preview, messages_json, response_preview)
        )
        with self._connect() as conn:
            conn.execute(
                self._sql(
                    """
                    INSERT INTO prompt_logs(
                        user_id, class_id, session_id, raw_prompt, final_prompt, model, status,
                        prompt_tokens, completion_tokens, total_tokens, client_ip, created_at,
                        message_preview, messages_json, api_endpoint, response_preview,
                        tier_name, tier_confidence
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """
                ),
                (
                    auth.user_id if auth else None,
                    auth.class_id if auth else None,
                    auth.session_id if auth else None,
                    raw_prompt,
                    final_prompt,
                    model,
                    status,
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    client_ip,
                    dt(utc_now()),
                    message_preview,
                    messages_json,
                    api_endpoint,
                    response_preview,
                    tier.name if tier else None,
                    tier.confidence if tier else None,
                ),
            )

    def record_token_usage(
        self,
        auth: AuthContext,
        model: str,
        api_endpoint: str = "",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
    ) -> None:
        if auth.user_id is None:
            return
        with self._connect() as conn:
            conn.execute(
                self._sql(f"{self.TOKEN_USAGE_INSERT} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"),
                (
                    auth.user_id,
                    auth.class_id,
                    auth.session_id,
                    model,
                    api_endpoint,
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    dt(utc_now()),
                ),
            )

    def class_usage(self, class_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    f"""
                    SELECT u.id AS user_id, u.name, u.email,
                           COALESCE(SUM(t.prompt_tokens), 0) AS prompt_tokens,
                           COALESCE(SUM(t.completion_tokens), 0) AS completion_tokens,
                           COALESCE(SUM(t.total_tokens), 0) AS total_tokens,
                           {_REQUEST_COUNT_COLUMN}
                    FROM class_members m
                    JOIN users u ON u.id = m.user_id
                    LEFT JOIN token_usage t ON t.user_id = u.id AND t.class_id = m.class_id
                    WHERE m.class_id = ?
                    GROUP BY u.id, u.name, u.email
                    ORDER BY total_tokens DESC, u.name
                    """
                ),
                (SELECTOR_USAGE_ENDPOINT, class_id),
            ).fetchall()
            relayed = {
                "voice_conversations": self._class_voice_conversations(conn, class_id),
                "realtime_translations": self._class_realtime_translations(conn, class_id),
            } if rows else {}
            result = []
            for row in rows:
                item = _usage_ints(dict(row))
                by_session = {feature: usage.get(item["user_id"], {}) for feature, usage in relayed.items()}
                item.update({feature: _sum_relayed_usage(usage.values()) for feature, usage in by_session.items()})
                sessions = conn.execute(
                    self._sql(
                        f"""
                        SELECT s.id AS session_id, s.invite_code,
                               COALESCE(SUM(t.prompt_tokens), 0) AS prompt_tokens,
                               COALESCE(SUM(t.completion_tokens), 0) AS completion_tokens,
                               COALESCE(SUM(t.total_tokens), 0) AS total_tokens,
                               {_REQUEST_COUNT_COLUMN}
                        FROM class_sessions s
                        LEFT JOIN token_usage t ON t.session_id = s.id AND t.user_id = ?
                        WHERE s.class_id = ?
                        GROUP BY s.id, s.invite_code
                        ORDER BY s.created_at DESC
                        """
                    ),
                    (SELECTOR_USAGE_ENDPOINT, item["user_id"], class_id),
                ).fetchall()
                item["sessions"] = [
                    {
                        **_usage_ints(dict(session)),
                        **{feature: usage.get(session["session_id"]) for feature, usage in by_session.items()},
                    }
                    for session in sessions
                ]
                result.append(item)
            return result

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
        params: list[Any] = [class_id]
        sql = """
            SELECT
                l.id,
                l.user_id,
                l.class_id,
                l.session_id,
                l.raw_prompt,
                l.model,
                l.status,
                l.prompt_tokens,
                l.completion_tokens,
                l.total_tokens,
                l.client_ip,
                l.created_at,
                l.message_preview,
                l.response_preview,
                l.api_endpoint,
                l.tier_name,
                l.tier_confidence,
                u.name AS user_name,
                u.email AS user_email
            FROM prompt_logs l
            LEFT JOIN users u ON u.id = l.user_id
            WHERE l.class_id = ?
        """
        if session_id is not None:
            sql += " AND l.session_id = ?"
            params.append(session_id)
        if keyword:
            sql += " AND (l.raw_prompt LIKE ? OR l.message_preview LIKE ? OR l.response_preview LIKE ? OR u.name LIKE ? OR u.email LIKE ?)"
            like = f"%{keyword}%"
            params.extend([like, like, like, like, like])
        if start_at:
            sql += " AND l.created_at >= ?"
            params.append(start_at)
        if end_at:
            sql += " AND l.created_at <= ?"
            params.append(end_at)
        sql += _endpoint_filter_sql(api_endpoints, params)
        sql += " ORDER BY l.created_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(self._sql(sql), params).fetchall()]

    def list_personal_prompt_logs(
        self,
        user_id: int,
        keyword: str | None = None,
        start_at: str | None = None,
        end_at: str | None = None,
        limit: int = 100,
        api_endpoints: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """The caller's own Personal Prompt Logs: user_id matches and session_id is NULL. No Class join."""
        params: list[Any] = [user_id]
        sql = """
            SELECT
                l.id,
                l.raw_prompt,
                l.model,
                l.status,
                l.prompt_tokens,
                l.completion_tokens,
                l.total_tokens,
                l.client_ip,
                l.created_at,
                l.message_preview,
                l.response_preview,
                l.api_endpoint,
                l.tier_name,
                l.tier_confidence
            FROM prompt_logs l
            WHERE l.user_id = ? AND l.session_id IS NULL
        """
        if keyword:
            sql += " AND (l.raw_prompt LIKE ? OR l.message_preview LIKE ? OR l.response_preview LIKE ?)"
            like = f"%{keyword}%"
            params.extend([like, like, like])
        if start_at:
            sql += " AND l.created_at >= ?"
            params.append(start_at)
        if end_at:
            sql += " AND l.created_at <= ?"
            params.append(end_at)
        sql += _endpoint_filter_sql(api_endpoints, params)
        sql += " ORDER BY l.created_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(self._sql(sql), params).fetchall()]

    def get_prompt_log(self, class_id: int, log_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    """
                    SELECT l.messages_json, l.raw_prompt, l.api_endpoint, l.response_preview
                    FROM prompt_logs l
                    WHERE l.class_id = ? AND l.id = ?
                    """
                ),
                (class_id, log_id),
            ).fetchone()
            return self._prompt_log_detail(row)

    def get_personal_prompt_log(self, user_id: int, log_id: int) -> dict[str, Any] | None:
        """Detail of one Personal Prompt Log. Missing, other user's and session-bound rows all return None."""
        with self._connect() as conn:
            row = conn.execute(
                self._sql(
                    """
                    SELECT l.messages_json, l.raw_prompt, l.api_endpoint, l.response_preview
                    FROM prompt_logs l
                    WHERE l.user_id = ? AND l.session_id IS NULL AND l.id = ?
                    """
                ),
                (user_id, log_id),
            ).fetchone()
            return self._prompt_log_detail(row)

    @staticmethod
    def _prompt_log_detail(row: Any) -> dict[str, Any] | None:
        if not row:
            return None
        item = dict(row)
        return {
            "messages": prompt_log_messages(item.get("messages_json"), item.get("raw_prompt")),
            "api_endpoint": item.get("api_endpoint") or "",
            "response_preview": item.get("response_preview") or "",
        }

    def get_runtime_settings(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute(self._sql("SELECT key, value FROM runtime_settings")).fetchall()
            return {str(row["key"]): str(row["value"]) for row in rows}

    def update_runtime_settings(
        self,
        archive_after_days: int | None = None,
        delete_after_days: int | None = None,
        open_registration: bool | None = None,
    ) -> dict[str, str]:
        updates: list[tuple[str, str]] = []
        now = dt(utc_now())
        if archive_after_days is not None:
            updates.append(("archive_after_days", str(archive_after_days)))
        if delete_after_days is not None:
            updates.append(("delete_after_days", str(delete_after_days)))
        if open_registration is not None:
            updates.append(("open_registration", "true" if open_registration else "false"))
        if not updates:
            return self.get_runtime_settings()
        with self._connect() as conn:
            for key, value in updates:
                if self.dialect == "postgres":
                    conn.execute(
                        self._sql(
                            "INSERT INTO runtime_settings(key, value, updated_at) VALUES (?, ?, ?) "
                            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at"
                        ),
                        (key, value, now),
                    )
                else:
                    conn.execute(
                        self._sql(
                            "INSERT INTO runtime_settings(key, value, updated_at) VALUES (?, ?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
                        ),
                        (key, value, now),
                    )
        return self.get_runtime_settings()

    def archive_prompt_logs(self, now: datetime | None = None, archive_after_days: int | None = None) -> dict[str, Any]:
        current = now or utc_now()
        cutoff = current - timedelta(
            days=archive_after_days
            if archive_after_days is not None
            else self.settings.prompt_logs.archive_after_days
        )
        archived = 0
        while True:
            moved = self._archive_prompt_log_batch(dt(cutoff), current, _ARCHIVE_BATCH_SIZE)
            archived += moved
            if moved < _ARCHIVE_BATCH_SIZE:
                break
        self._after_archive(archived)
        return {"archived": archived}

    def _archive_prompt_log_batch(self, cutoff: str, archived_at: datetime, limit: int) -> int:
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    """
                    SELECT l.*
                    FROM prompt_logs l
                    WHERE l.created_at < ?
                    ORDER BY l.created_at, l.id
                    LIMIT ?
                    """
                ),
                (cutoff, limit),
            ).fetchall()
            for row in rows:
                self._archive_row(dict(row), archived_at)
            if rows:
                self._executemany(
                    conn,
                    "DELETE FROM prompt_logs WHERE id = ?",
                    [(row["id"],) for row in rows],
                )
        return len(rows)

    def purge_archived_prompt_logs(
        self, now: datetime | None = None, delete_after_days: int | None = None
    ) -> dict[str, Any]:
        current = now or utc_now()
        cutoff = current - timedelta(
            days=delete_after_days
            if delete_after_days is not None
            else self.settings.prompt_logs.delete_after_days
        )
        deleted = self._purge_archived_before(dt(cutoff))
        return {"deleted": deleted}

    def clear_all_archived_prompt_logs(self) -> dict[str, Any]:
        return {"deleted": self._clear_all_archived()}

    def prompt_log_usage_by_user(self) -> list[dict[str, Any]]:
        archive_counts = self._archived_counts_by_user()
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    """
                    SELECT
                        u.id AS user_id,
                        u.email,
                        u.name,
                        COALESCE(live.cnt, 0) AS live_count
                    FROM users u
                    LEFT JOIN (
                        SELECT user_id, COUNT(*) AS cnt
                        FROM prompt_logs
                        WHERE user_id IS NOT NULL
                        GROUP BY user_id
                    ) live ON live.user_id = u.id
                    ORDER BY u.id
                    """
                )
            ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            user_id = int(item["user_id"])
            live_count = int(item["live_count"] or 0)
            archive_count = int(archive_counts.get(user_id, 0))
            items.append(
                {
                    "user_id": user_id,
                    "email": item["email"],
                    "name": item["name"],
                    "live_count": live_count,
                    "archive_count": archive_count,
                    "total_count": live_count + archive_count,
                }
            )
        return items

    def delete_prompt_logs_for_users(self, user_ids: list[int]) -> dict[str, Any]:
        ids = sorted({int(user_id) for user_id in user_ids})
        if not ids:
            return {"deleted_live": 0, "deleted_archive": 0, "deleted_token_usage": 0}
        placeholders = ", ".join("?" for _ in ids)
        with self._connect() as conn:
            cur = conn.execute(
                self._sql(f"DELETE FROM prompt_logs WHERE user_id IN ({placeholders})"),
                tuple(ids),
            )
            deleted_live = int(cur.rowcount or 0)
            cur = conn.execute(
                self._sql(f"DELETE FROM token_usage WHERE user_id IN ({placeholders})"),
                tuple(ids),
            )
            deleted_token_usage = int(cur.rowcount or 0)
            # The seconds stay, so the site's monthly Live limit stays right (ADR 0115).
            conn.execute(
                self._sql(f"UPDATE live_calls SET user_id = NULL WHERE user_id IN ({placeholders})"),
                tuple(ids),
            )
            # The usage stays, so the total cost of these sessions stays right (ADR 0118, ADR 0120).
            for table in ("voice_conversations", "realtime_translations"):
                conn.execute(
                    self._sql(f"UPDATE {table} SET user_id = NULL WHERE user_id IN ({placeholders})"),
                    tuple(ids),
                )
        deleted_archive = self._delete_archived_for_users(ids)
        if deleted_live > 0:
            self._after_user_prompt_delete(deleted_live)
        return {
            "deleted_live": deleted_live,
            "deleted_archive": deleted_archive,
            "deleted_token_usage": deleted_token_usage,
        }

    def _archived_counts_by_user(self) -> dict[int, int]:
        raise NotImplementedError

    def _delete_archived_for_users(self, user_ids: list[int]) -> int:
        raise NotImplementedError

    def _after_user_prompt_delete(self, deleted_live: int) -> None:
        return

    def _purge_archived_before(self, cutoff: str) -> int:
        raise NotImplementedError

    def _clear_all_archived(self) -> int:
        raise NotImplementedError

    def _after_archive(self, archived_count: int) -> None:
        return


def _sum_relayed_usage(sittings: Collection[dict[str, Any]]) -> dict[str, Any] | None:
    """The usage of one relayed feature in all the sittings together. None: the person did not use it."""
    if not sittings:
        return None
    return {name: sum(usage[name] for usage in sittings) for name in next(iter(sittings))}


def _usage_ints(item: dict[str, Any]) -> dict[str, Any]:
    for key in ("prompt_tokens", "completion_tokens", "total_tokens", "request_count"):
        item[key] = int(item[key] or 0)
    return item
