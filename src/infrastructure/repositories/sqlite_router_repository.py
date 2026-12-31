from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from src.application.key_check_timing import current_key_check
from src.infrastructure.config import RouterSettings
from src.infrastructure.repositories.key_check_queries import KeyCheckQueries
from src.infrastructure.repositories.router_repository_base import RouterRepositoryBase
from src.infrastructure.repositories.router_repository_helpers import dt


class SqliteRouterRepository(RouterRepositoryBase):
    def __init__(self, db_path: str, settings: RouterSettings):
        self.db_path = str(Path(db_path).expanduser())
        super().__init__(settings)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @property
    def dialect(self) -> str:
        return "sqlite"

    def close(self) -> None:
        """Nothing to do: each call closes its own connection."""

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        timing = current_key_check.get()
        conn = sqlite3.connect(self.db_path) if timing is None else timing.acquire.measure(sqlite3.connect, self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn if timing is None else KeyCheckQueries(conn, timing.query)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    google_sub TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS user_roles (
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    role TEXT NOT NULL,
                    granted_at TEXT NOT NULL,
                    PRIMARY KEY(user_id, role)
                );
                CREATE TABLE IF NOT EXISTS classes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    teacher_id INTEGER NOT NULL REFERENCES users(id),
                    status TEXT NOT NULL DEFAULT 'active',
                    ends_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS class_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    class_id INTEGER NOT NULL REFERENCES classes(id),
                    invite_code TEXT NOT NULL UNIQUE,
                    expires_at TEXT NOT NULL,
                    created_by INTEGER NOT NULL REFERENCES users(id),
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    session_at TEXT,
                    name TEXT,
                    image_generation_enabled INTEGER NOT NULL DEFAULT 1,
                    tts_enabled INTEGER NOT NULL DEFAULT 1,
                    speech_transcription_enabled INTEGER NOT NULL DEFAULT 0,
                    decision_enabled INTEGER NOT NULL DEFAULT 0,
                    decision_model_allowlist_json TEXT,
                    decision_model TEXT NOT NULL DEFAULT '',
                    prompt_logging_enabled INTEGER NOT NULL DEFAULT 1,
                    web_search_enabled INTEGER NOT NULL DEFAULT 0,
                    course_catalog_yaml TEXT NOT NULL DEFAULT 'actions: []
',
                    seat_limit INTEGER NOT NULL DEFAULT 60,
                    model_allowlist_json TEXT,
                    session_chat_language_models_json TEXT,
                    classroom_model_choice TEXT
                );
                CREATE TABLE IF NOT EXISTS api_keys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    session_id INTEGER REFERENCES class_sessions(id),
                    key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    expires_at TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT
                );
                CREATE TABLE IF NOT EXISTS session_redemptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL REFERENCES class_sessions(id),
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    redeemed_at TEXT NOT NULL,
                    UNIQUE(session_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS class_members (
                    class_id INTEGER NOT NULL REFERENCES classes(id),
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    role TEXT NOT NULL DEFAULT 'student',
                    status TEXT NOT NULL DEFAULT 'active',
                    joined_at TEXT NOT NULL,
                    classroom_nickname TEXT,
                    PRIMARY KEY(class_id, user_id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS class_members_classroom_nickname
                ON class_members(class_id, classroom_nickname)
                WHERE classroom_nickname IS NOT NULL;
                CREATE TABLE IF NOT EXISTS prompt_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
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
                    tier_confidence REAL
                );
                CREATE TABLE IF NOT EXISTS token_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    class_id INTEGER,
                    session_id INTEGER,
                    model TEXT NOT NULL,
                    api_endpoint TEXT NOT NULL DEFAULT '',
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS token_usage_class_user ON token_usage(class_id, user_id);
                CREATE INDEX IF NOT EXISTS token_usage_session_user ON token_usage(session_id, user_id);
                CREATE INDEX IF NOT EXISTS token_usage_user ON token_usage(user_id);
                CREATE TABLE IF NOT EXISTS live_calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id TEXT NOT NULL UNIQUE,
                    user_id INTEGER,
                    class_id INTEGER,
                    session_id INTEGER,
                    model TEXT NOT NULL,
                    upstream_session_id TEXT NOT NULL,
                    key_env TEXT NOT NULL,
                    video INTEGER NOT NULL,
                    started_at TEXT NOT NULL,
                    last_heartbeat_at TEXT NOT NULL,
                    close_requested_at TEXT,
                    ended_at TEXT,
                    seconds INTEGER,
                    reason TEXT,
                    estimated INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS live_calls_started_at ON live_calls(started_at);
                CREATE TABLE IF NOT EXISTS voice_conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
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
                    caption_seconds REAL NOT NULL DEFAULT 0,
                    conversation_cost_usd REAL,
                    caption_cost_usd REAL,
                    incomplete INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS voice_conversations_user_started ON voice_conversations(user_id, started_at);
                CREATE INDEX IF NOT EXISTS voice_conversations_class_user ON voice_conversations(class_id, user_id);
                CREATE INDEX IF NOT EXISTS voice_conversations_session_user ON voice_conversations(session_id, user_id);
                CREATE TABLE IF NOT EXISTS realtime_translations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    translation_id TEXT NOT NULL UNIQUE,
                    user_id INTEGER,
                    class_id INTEGER,
                    session_id INTEGER,
                    model TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    end_reason TEXT,
                    sound_seconds REAL NOT NULL DEFAULT 0,
                    cost_usd REAL
                );
                CREATE INDEX IF NOT EXISTS realtime_translations_class_user ON realtime_translations(class_id, user_id);
                CREATE TABLE IF NOT EXISTS runtime_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS extension_handoff_nonces (
                    nonce TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portal_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    token_hash TEXT NOT NULL UNIQUE,
                    browser_description TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    absolute_expires_at TEXT NOT NULL,
                    revoked_at TEXT,
                    revoked_by INTEGER REFERENCES users(id),
                    revocation_reason TEXT
                );
                CREATE INDEX IF NOT EXISTS portal_sessions_user_id
                ON portal_sessions(user_id);
                CREATE TABLE IF NOT EXISTS portal_session_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    session_id INTEGER REFERENCES portal_sessions(id) ON DELETE SET NULL,
                    event_type TEXT NOT NULL,
                    actor_user_id INTEGER REFERENCES users(id),
                    occurred_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS portal_session_events_user_id
                ON portal_session_events(user_id);
                CREATE TABLE IF NOT EXISTS agent_action_audits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor_user_id INTEGER NOT NULL REFERENCES users(id),
                    action TEXT NOT NULL,
                    class_id INTEGER REFERENCES classes(id),
                    session_id INTEGER REFERENCES class_sessions(id),
                    arguments_json TEXT NOT NULL,
                    invocation_channel TEXT NOT NULL,
                    occurred_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS agent_action_audits_actor_user_id
                ON agent_action_audits(actor_user_id);
                CREATE INDEX IF NOT EXISTS agent_action_audits_target
                ON agent_action_audits(class_id, session_id);
                CREATE TABLE IF NOT EXISTS router_model_templates (
                    user_id INTEGER PRIMARY KEY REFERENCES users(id),
                    document_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            # VC-230 (ADR 0113): each Portal Session becomes a Router Sign-in; old rows are Google.
            # Delete after production and the owner's SQLite have both run it.
            self._ensure_column(conn, "portal_sessions", "sign_in_method", "TEXT NOT NULL DEFAULT 'google'")
            # VC-279 (ADR 0116): the Google photo address. Delete after production and the owner's SQLite have both run it.
            self._ensure_column(conn, "users", "picture_url", "TEXT")
            # ADR 0119: gpt-live-transcribe gets the captions shelf. Delete after production and the owner's SQLite have both run it.
            self._move_live_transcribe_to_captions_shelf(conn)

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _archive_row(self, row: dict[str, Any], archived_at: datetime) -> None:
        from src.infrastructure.repositories.router_repository_helpers import parse_dt

        created = parse_dt(row["created_at"]) or archived_at
        archive_dir = Path(self.settings.database.archive_dir).expanduser()
        archive_dir.mkdir(parents=True, exist_ok=True)
        archive_path = archive_dir / f"archive_{created.year}.db"
        with sqlite3.connect(archive_path) as conn:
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
                    client_ip TEXT,
                    created_at TEXT NOT NULL,
                    archived_at TEXT NOT NULL,
                    message_preview TEXT,
                    messages_json TEXT,
                    api_endpoint TEXT,
                    response_preview TEXT,
                    tier_name TEXT,
                    tier_confidence REAL,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            # Upgrades yearly archive files written by older versions: prompt_logs columns added
            # since the archive began, and the token counts from #121. Keep indefinitely: old
            # archive files stay on disk and are never migrated in bulk.
            self._ensure_column(conn, "prompt_logs_archive", "message_preview", "TEXT")
            self._ensure_column(conn, "prompt_logs_archive", "messages_json", "TEXT")
            self._ensure_column(conn, "prompt_logs_archive", "api_endpoint", "TEXT")
            self._ensure_column(conn, "prompt_logs_archive", "response_preview", "TEXT")
            self._ensure_column(conn, "prompt_logs_archive", "tier_name", "TEXT")
            self._ensure_column(conn, "prompt_logs_archive", "tier_confidence", "REAL")
            for token_column in ("prompt_tokens", "completion_tokens", "total_tokens"):
                self._ensure_column(conn, "prompt_logs_archive", token_column, "INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                INSERT INTO prompt_logs_archive(
                    id, user_id, class_id, session_id, raw_prompt, final_prompt, model, status,
                    client_ip, created_at, archived_at, message_preview, messages_json,
                    api_endpoint, response_preview, tier_name, tier_confidence,
                    prompt_tokens, completion_tokens, total_tokens
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["user_id"],
                    row["class_id"],
                    row["session_id"],
                    row["raw_prompt"],
                    row["final_prompt"],
                    row["model"],
                    row["status"],
                    row["client_ip"],
                    row["created_at"],
                    dt(archived_at),
                    row.get("message_preview") or "",
                    row.get("messages_json") or "",
                    row.get("api_endpoint") or "",
                    row.get("response_preview") or "",
                    row.get("tier_name"),
                    row.get("tier_confidence"),
                    row.get("prompt_tokens") or 0,
                    row.get("completion_tokens") or 0,
                    row.get("total_tokens") or 0,
                ),
            )
            conn.commit()

    def _purge_archived_before(self, cutoff: str) -> int:
        archive_dir = Path(self.settings.database.archive_dir).expanduser()
        if not archive_dir.exists():
            return 0
        deleted = 0
        for archive_path in sorted(archive_dir.glob("archive_*.db")):
            with sqlite3.connect(archive_path) as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='prompt_logs_archive'"
                    ).fetchall()
                }
                if not tables:
                    continue
                cur = conn.execute(
                    "DELETE FROM prompt_logs_archive WHERE created_at < ?",
                    (cutoff,),
                )
                file_deleted = int(cur.rowcount or 0)
                deleted += file_deleted
                conn.commit()
            if file_deleted > 0:
                with sqlite3.connect(archive_path, isolation_level=None) as conn:
                    conn.execute("VACUUM")
        return deleted

    def _clear_all_archived(self) -> int:
        archive_dir = Path(self.settings.database.archive_dir).expanduser()
        if not archive_dir.exists():
            return 0
        deleted = 0
        for archive_path in sorted(archive_dir.glob("archive_*.db")):
            with sqlite3.connect(archive_path) as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='prompt_logs_archive'"
                    ).fetchall()
                }
                if not tables:
                    continue
                count = conn.execute("SELECT COUNT(*) FROM prompt_logs_archive").fetchone()[0]
                conn.execute("DELETE FROM prompt_logs_archive")
                conn.commit()
                deleted += int(count)
            with sqlite3.connect(archive_path, isolation_level=None) as conn:
                conn.execute("VACUUM")
        return deleted

    def _after_archive(self, archived_count: int) -> None:
        if archived_count <= 0:
            return
        with sqlite3.connect(self.db_path, isolation_level=None) as conn:
            conn.execute("VACUUM")

    def _archived_counts_by_user(self) -> dict[int, int]:
        archive_dir = Path(self.settings.database.archive_dir).expanduser()
        if not archive_dir.exists():
            return {}
        counts: dict[int, int] = {}
        for archive_path in sorted(archive_dir.glob("archive_*.db")):
            with sqlite3.connect(archive_path) as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='prompt_logs_archive'"
                    ).fetchall()
                }
                if not tables:
                    continue
                rows = conn.execute(
                    """
                    SELECT user_id, COUNT(*) AS cnt
                    FROM prompt_logs_archive
                    WHERE user_id IS NOT NULL
                    GROUP BY user_id
                    """
                ).fetchall()
                for user_id, cnt in rows:
                    key = int(user_id)
                    counts[key] = counts.get(key, 0) + int(cnt)
        return counts

    def _delete_archived_for_users(self, user_ids: list[int]) -> int:
        if not user_ids:
            return 0
        archive_dir = Path(self.settings.database.archive_dir).expanduser()
        if not archive_dir.exists():
            return 0
        placeholders = ", ".join("?" for _ in user_ids)
        deleted = 0
        for archive_path in sorted(archive_dir.glob("archive_*.db")):
            with sqlite3.connect(archive_path) as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='prompt_logs_archive'"
                    ).fetchall()
                }
                if not tables:
                    continue
                cur = conn.execute(
                    f"DELETE FROM prompt_logs_archive WHERE user_id IN ({placeholders})",
                    tuple(user_ids),
                )
                file_deleted = int(cur.rowcount or 0)
                deleted += file_deleted
                conn.commit()
            if file_deleted > 0:
                with sqlite3.connect(archive_path, isolation_level=None) as conn:
                    conn.execute("VACUUM")
        return deleted

    def _after_user_prompt_delete(self, deleted_live: int) -> None:
        if deleted_live <= 0:
            return
        with sqlite3.connect(self.db_path, isolation_level=None) as conn:
            conn.execute("VACUUM")
