from __future__ import annotations

import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from src.application.key_check_timing import current_key_check
from src.infrastructure.config import RouterSettings
from src.infrastructure.repositories.key_check_queries import KeyCheckQueries
from src.infrastructure.repositories.router_repository_base import RouterRepositoryBase
from src.infrastructure.repositories.router_repository_helpers import dt


def _normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://") :]
    return url


# A call waits this long in all for a connection that works.
_CONNECTION_WAIT_SECONDS = 5


class PostgresRouterRepository(RouterRepositoryBase):
    def __init__(self, database_url: str, settings: RouterSettings):
        self.database_url = _normalize_database_url(database_url)
        super().__init__(settings)
        # ADR 0127. psycopg prepares a query that one connection repeats, and PgBouncer cannot always
        # take a prepared statement: None turns that off.
        self._pool = ConnectionPool(
            self.database_url,
            kwargs={
                "row_factory": dict_row,
                "connect_timeout": 5,
                # Milliseconds. Without it, the check of a connection that broke without a sign waits for minutes.
                "tcp_user_timeout": 5000,
                "prepare_threshold": None,
            },
            min_size=2,
            max_size=8,
            max_idle=300,
            # The pool doubles the wait between its attempts to connect. After this time it stops, and the next
            # call tries again at once: a server that is back does not wait for the pool.
            reconnect_timeout=5,
            open=True,
        )
        try:
            self._init_schema()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._pool.close()

    @property
    def dialect(self) -> str:
        return "postgres"

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        timing = current_key_check.get()
        conn = self._working_connection() if timing is None else timing.acquire.measure(self._working_connection)
        try:
            # It commits at the end, or rolls back after an error. A connection of a pool stays open.
            with conn:
                yield conn if timing is None else KeyCheckQueries(conn, timing.query)
        finally:
            self._pool.putconn(conn)

    def _working_connection(self) -> psycopg.Connection[Any]:
        """A connection that the server answers on. The broken ones go at once.

        The check of the pool itself waits longer after each broken connection. When the server closed
        them all, a call then used up its time before it came to a new one.
        """
        ends_at = time.monotonic() + _CONNECTION_WAIT_SECONDS
        while True:
            conn = self._pool.getconn(timeout=ends_at - time.monotonic())
            try:
                ConnectionPool.check_connection(conn)
                return conn
            except psycopg.Error:
                conn.close()
                self._pool.putconn(conn)
            except BaseException:
                self._pool.putconn(conn)
                raise

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    google_sub TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_roles (
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    role TEXT NOT NULL,
                    granted_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, role)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS classes (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    name TEXT NOT NULL,
                    teacher_id INTEGER NOT NULL REFERENCES users(id),
                    status TEXT NOT NULL DEFAULT 'active',
                    ends_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS class_sessions (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    class_id INTEGER NOT NULL REFERENCES classes(id),
                    invite_code TEXT NOT NULL UNIQUE,
                    expires_at TEXT NOT NULL,
                    created_by INTEGER NOT NULL REFERENCES users(id),
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    session_at TEXT,
                    name TEXT,
                    image_generation_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    tts_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    speech_transcription_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                    decision_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                    decision_model_allowlist_json TEXT,
                    decision_model TEXT NOT NULL DEFAULT '',
                    prompt_logging_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    web_search_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                    course_catalog_yaml TEXT NOT NULL DEFAULT 'actions: []
',
                    seat_limit INTEGER NOT NULL DEFAULT 60,
                    model_allowlist_json TEXT,
                    session_chat_language_models_json TEXT,
                    classroom_model_choice TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS api_keys (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    session_id INTEGER REFERENCES class_sessions(id),
                    key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    expires_at TEXT,
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS session_redemptions (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    session_id INTEGER NOT NULL REFERENCES class_sessions(id),
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    redeemed_at TEXT NOT NULL,
                    UNIQUE(session_id, user_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS class_members (
                    class_id INTEGER NOT NULL REFERENCES classes(id),
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    role TEXT NOT NULL DEFAULT 'student',
                    status TEXT NOT NULL DEFAULT 'active',
                    joined_at TEXT NOT NULL,
                    classroom_nickname TEXT,
                    PRIMARY KEY(class_id, user_id)
                )
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS class_members_classroom_nickname
                ON class_members(class_id, classroom_nickname)
                WHERE classroom_nickname IS NOT NULL
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS prompt_logs (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    user_id INTEGER REFERENCES users(id),
                    class_id INTEGER REFERENCES classes(id),
                    session_id INTEGER REFERENCES class_sessions(id),
                    raw_prompt TEXT NOT NULL,
                    final_prompt TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    client_ip TEXT,
                    created_at TEXT NOT NULL,
                    message_preview TEXT,
                    messages_json TEXT,
                    api_endpoint TEXT,
                    response_preview TEXT,
                    tier_name TEXT,
                    tier_confidence DOUBLE PRECISION
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS prompt_logs_archive (
                    id INTEGER,
                    user_id INTEGER,
                    class_id INTEGER,
                    session_id INTEGER,
                    raw_prompt TEXT NOT NULL,
                    final_prompt TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    client_ip TEXT,
                    created_at TEXT NOT NULL,
                    archived_at TEXT NOT NULL,
                    message_preview TEXT,
                    messages_json TEXT,
                    api_endpoint TEXT,
                    response_preview TEXT,
                    tier_name TEXT,
                    tier_confidence DOUBLE PRECISION
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS token_usage (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    class_id INTEGER,
                    session_id INTEGER,
                    model TEXT NOT NULL,
                    api_endpoint TEXT NOT NULL DEFAULT '',
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS token_usage_class_user ON token_usage(class_id, user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS token_usage_session_user ON token_usage(session_id, user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS token_usage_user ON token_usage(user_id)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_calls (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    call_id TEXT NOT NULL UNIQUE,
                    user_id INTEGER,
                    class_id INTEGER,
                    session_id INTEGER,
                    model TEXT NOT NULL,
                    upstream_session_id TEXT NOT NULL,
                    key_env TEXT NOT NULL,
                    video BOOLEAN NOT NULL,
                    started_at TEXT NOT NULL,
                    last_heartbeat_at TEXT NOT NULL,
                    close_requested_at TEXT,
                    ended_at TEXT,
                    seconds INTEGER,
                    reason TEXT,
                    estimated BOOLEAN NOT NULL DEFAULT FALSE
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS live_calls_started_at ON live_calls(started_at)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS voice_conversations (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    conversation_id TEXT NOT NULL UNIQUE,
                    user_id INTEGER,
                    class_id INTEGER,
                    session_id INTEGER,
                    model TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    end_reason TEXT,
                    input_audio_tokens INTEGER NOT NULL DEFAULT 0,
                    input_text_tokens INTEGER NOT NULL DEFAULT 0,
                    cached_audio_tokens INTEGER NOT NULL DEFAULT 0,
                    cached_text_tokens INTEGER NOT NULL DEFAULT 0,
                    output_audio_tokens INTEGER NOT NULL DEFAULT 0,
                    output_text_tokens INTEGER NOT NULL DEFAULT 0,
                    caption_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                    conversation_cost_usd DOUBLE PRECISION,
                    caption_cost_usd DOUBLE PRECISION,
                    incomplete BOOLEAN NOT NULL DEFAULT FALSE
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS voice_conversations_user_started ON voice_conversations(user_id, started_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS voice_conversations_class_user ON voice_conversations(class_id, user_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS voice_conversations_session_user ON voice_conversations(session_id, user_id)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS realtime_translations (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    translation_id TEXT NOT NULL UNIQUE,
                    user_id INTEGER,
                    class_id INTEGER,
                    session_id INTEGER,
                    model TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    end_reason TEXT,
                    sound_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
                    cost_usd DOUBLE PRECISION
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS realtime_translations_class_user ON realtime_translations(class_id, user_id)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS portal_sessions (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    token_hash TEXT NOT NULL UNIQUE,
                    browser_description TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    absolute_expires_at TEXT NOT NULL,
                    revoked_at TEXT,
                    revoked_by INTEGER REFERENCES users(id),
                    revocation_reason TEXT
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS portal_sessions_user_id ON portal_sessions(user_id)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS portal_session_events (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    session_id INTEGER REFERENCES portal_sessions(id) ON DELETE SET NULL,
                    event_type TEXT NOT NULL,
                    actor_user_id INTEGER REFERENCES users(id),
                    occurred_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS portal_session_events_user_id ON portal_session_events(user_id)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_action_audits (
                    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    actor_user_id INTEGER NOT NULL REFERENCES users(id),
                    action TEXT NOT NULL,
                    class_id INTEGER REFERENCES classes(id),
                    session_id INTEGER REFERENCES class_sessions(id),
                    arguments_json TEXT NOT NULL,
                    invocation_channel TEXT NOT NULL,
                    occurred_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS agent_action_audits_actor_user_id ON agent_action_audits(actor_user_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS agent_action_audits_target ON agent_action_audits(class_id, session_id)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runtime_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS extension_handoff_nonces (
                    nonce TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS router_model_templates (
                    user_id INTEGER PRIMARY KEY REFERENCES users(id),
                    document_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            # VC-230 (ADR 0113): each Portal Session becomes a Router Sign-in; old rows are Google.
            # Delete after production and the owner's SQLite have both run it.
            conn.execute(
                "ALTER TABLE portal_sessions ADD COLUMN IF NOT EXISTS sign_in_method TEXT NOT NULL DEFAULT 'google'"
            )
            # VC-279 (ADR 0116): the Google photo address. Delete after production and the owner's SQLite have both run it.
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS picture_url TEXT")
            # ADR 0119: gpt-live-transcribe gets the captions shelf. Delete after production and the owner's SQLite have both run it.
            self._move_live_transcribe_to_captions_shelf(conn)

    def _archive_prompt_log_batch(self, cutoff: str, archived_at: datetime, limit: int) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                self._sql(
                    """
                    WITH picked AS (
                        SELECT id
                        FROM prompt_logs
                        WHERE created_at < ?
                        ORDER BY created_at, id
                        LIMIT ?
                    ),
                    inserted AS (
                        INSERT INTO prompt_logs_archive(
                            id, user_id, class_id, session_id, raw_prompt, final_prompt, model, status,
                            prompt_tokens, completion_tokens, total_tokens, client_ip, created_at, archived_at,
                            message_preview, messages_json, api_endpoint, response_preview,
                            tier_name, tier_confidence
                        )
                        SELECT
                            l.id, l.user_id, l.class_id, l.session_id, l.raw_prompt, l.final_prompt,
                            l.model, l.status,
                            COALESCE(l.prompt_tokens, 0), COALESCE(l.completion_tokens, 0),
                            COALESCE(l.total_tokens, 0),
                            l.client_ip, l.created_at, ?,
                            COALESCE(l.message_preview, ''), COALESCE(l.messages_json, ''),
                            COALESCE(l.api_endpoint, ''), COALESCE(l.response_preview, ''),
                            l.tier_name, l.tier_confidence
                        FROM prompt_logs l
                        JOIN picked ON picked.id = l.id
                        RETURNING id
                    ),
                    deleted AS (
                        DELETE FROM prompt_logs
                        WHERE id IN (SELECT id FROM inserted)
                        RETURNING id
                    )
                    SELECT COUNT(*) AS n FROM deleted
                    """
                ),
                (cutoff, limit, dt(archived_at)),
            )
            row = cur.fetchone()
            return int(row["n"] if row is not None else 0)

    def _purge_archived_before(self, cutoff: str) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                self._sql("DELETE FROM prompt_logs_archive WHERE created_at < ?"),
                (cutoff,),
            )
            return int(cur.rowcount or 0)

    def _clear_all_archived(self) -> int:
        with self._connect() as conn:
            count = conn.execute(self._sql("SELECT COUNT(*) AS n FROM prompt_logs_archive")).fetchone()["n"]
            conn.execute(self._sql("DELETE FROM prompt_logs_archive"))
            return int(count)

    def _archived_counts_by_user(self) -> dict[int, int]:
        with self._connect() as conn:
            rows = conn.execute(
                self._sql(
                    """
                    SELECT user_id, COUNT(*) AS cnt
                    FROM prompt_logs_archive
                    WHERE user_id IS NOT NULL
                    GROUP BY user_id
                    """
                )
            ).fetchall()
        return {int(row["user_id"]): int(row["cnt"]) for row in rows}

    def _delete_archived_for_users(self, user_ids: list[int]) -> int:
        if not user_ids:
            return 0
        placeholders = ", ".join("?" for _ in user_ids)
        with self._connect() as conn:
            cur = conn.execute(
                self._sql(f"DELETE FROM prompt_logs_archive WHERE user_id IN ({placeholders})"),
                tuple(user_ids),
            )
            return int(cur.rowcount or 0)
