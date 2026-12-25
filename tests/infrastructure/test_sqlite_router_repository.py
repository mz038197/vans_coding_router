from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
import sqlite3

import pytest

from src.domain.auto_tier import TierSelection, without_auto_tiers
from src.domain.session_model_allowlist import template_model_ids
from src.domain.vcr_auto import SELECTOR_USAGE_ENDPOINT
from src.domain.live_call import LiveCall, LiveSeconds
from src.domain.voice_conversation_usage import (
    ConversationTokens,
    VoiceConversation,
    VoiceConversationCost,
)
from src.infrastructure.config import AuthSettings, DatabaseSettings, PromptLogSettings, RouterSettings
from src.infrastructure.repositories.sqlite_router_repository import SqliteRouterRepository
from src.infrastructure.vscode.merge_chat_language_models import load_vans_template
from tests.infrastructure.fresh_schema_snapshot import SHARED_TABLE_COLUMNS
from tests.infrastructure.live_transcribe_move_documents import (
    DAMAGED_TEXTS,
    MOVED_DOCUMENT,
    NOTHING_TO_MOVE,
    OLD_DOCUMENT,
    PARTLY_DAMAGED_MOVED,
    PARTLY_DAMAGED_TEXT,
    SHELVES_DOCUMENT,
    check_allowlist_change_keeps_the_other_shelves,
    check_repository_reads_shelves,
)
from tests.infrastructure.realtime_translation_rows import (
    check_class_usage_has_the_translations,
    check_translations_keep_their_usage,
)


def _settings(tmp_path) -> RouterSettings:
    return RouterSettings(
        database=DatabaseSettings(
            path=str(tmp_path / "router.db"),
            archive_dir=str(tmp_path / "archive"),
        )
    )


def test_portal_session_authenticates_with_server_issued_opaque_token(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(
            path=str(tmp_path / "router.db"),
            archive_dir=str(tmp_path / "archive"),
        )
    )
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("teacher@example.com", "Teacher")

    token, issued = repo.create_router_sign_in(user["id"], "Chrome on Windows")

    authenticated = repo.authenticate_router_sign_in(token)
    assert authenticated is not None
    assert authenticated.sign_in_id == issued.sign_in_id
    assert authenticated.user_id == user["id"]
    assert authenticated.browser_description == "Chrome on Windows"
    assert repo.authenticate_router_sign_in(str(user["id"])) is None


def test_user_can_list_and_revoke_one_portal_session(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(
            path=str(tmp_path / "router.db"),
            archive_dir=str(tmp_path / "archive"),
        )
    )
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("teacher@example.com", "Teacher")
    first_token, first = repo.create_router_sign_in(user["id"], "Chrome on Windows")
    second_token, second = repo.create_router_sign_in(user["id"], "Safari on macOS")

    sessions = repo.list_router_sign_ins(user["id"])
    assert {item["id"] for item in sessions} == {first.sign_in_id, second.sign_in_id}
    assert all("token" not in item and "token_hash" not in item for item in sessions)

    assert repo.revoke_router_sign_in(user["id"], first.sign_in_id, "user_logout")
    assert repo.authenticate_router_sign_in(first_token) is None
    assert repo.authenticate_router_sign_in(second_token) is not None


def test_eleventh_portal_session_revokes_least_recently_active(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(
            path=str(tmp_path / "router.db"),
            archive_dir=str(tmp_path / "archive"),
        )
    )
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("teacher@example.com", "Teacher")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    issued = [
        repo.create_router_sign_in(
            user["id"],
            f"Browser {index}",
            now=start + timedelta(minutes=index),
        )
        for index in range(11)
    ]

    assert repo.authenticate_router_sign_in(issued[0][0], now=start + timedelta(minutes=11)) is None
    assert len(repo.list_router_sign_ins(user["id"], now=start + timedelta(minutes=11))) == 10


def test_portal_session_lasts_two_hours_from_sign_in(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("student@gmail.com", "Student")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    token, issued = repo.create_router_sign_in(user["id"], "Firefox on Linux", now=start)

    assert issued.absolute_expires_at == start + timedelta(hours=2)
    assert repo.authenticate_router_sign_in(
        token, now=start + timedelta(hours=2) - timedelta(seconds=1)
    ) is not None
    assert repo.authenticate_router_sign_in(token, now=start + timedelta(hours=2)) is None


def test_portal_session_activity_does_not_extend_two_hours_and_refresh_is_throttled(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("student@gmail.com", "Student")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    token, _ = repo.create_router_sign_in(user["id"], "Firefox on Linux", now=start)

    assert repo.authenticate_router_sign_in(token, now=start + timedelta(minutes=4)) is not None
    unchanged = repo.list_router_sign_ins(user["id"], now=start + timedelta(minutes=4))[0]
    assert unchanged["last_seen_at"] == start.isoformat()

    for minutes in range(5, 120, 5):
        assert repo.authenticate_router_sign_in(token, now=start + timedelta(minutes=minutes)) is not None
    refreshed = repo.list_router_sign_ins(user["id"], now=start + timedelta(minutes=115))[0]
    assert refreshed["last_seen_at"] == (start + timedelta(minutes=115)).isoformat()

    assert repo.authenticate_router_sign_in(token, now=start + timedelta(hours=2)) is None
    assert repo.list_router_sign_ins(user["id"], now=start + timedelta(hours=2)) == []


def test_portal_session_from_before_the_two_hour_rule_stops_two_hours_after_creation(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("teacher@example.com", "Teacher")
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    created_at = now - timedelta(hours=3)
    token, issued = repo.create_router_sign_in(user["id"], "Chrome", now=created_at)
    with repo._connect() as conn:
        conn.execute(
            "UPDATE portal_sessions SET absolute_expires_at = ? WHERE id = ?",
            ((created_at + timedelta(days=7)).isoformat(), issued.sign_in_id),
        )

    assert repo.list_router_sign_ins(user["id"], now=now) == []
    assert repo.authenticate_router_sign_in(token, now=now) is None


def test_listed_portal_session_from_before_the_two_hour_rule_shows_expiry_two_hours_after_creation(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("teacher@example.com", "Teacher")
    created_at = datetime(2026, 1, 1, 12, tzinfo=UTC)
    _token, issued = repo.create_router_sign_in(user["id"], "Chrome", now=created_at)
    with repo._connect() as conn:
        conn.execute(
            "UPDATE portal_sessions SET absolute_expires_at = ? WHERE id = ?",
            ("2026-01-08T12:00:00+00:00", issued.sign_in_id),
        )

    listed = repo.list_router_sign_ins(user["id"], now=created_at + timedelta(minutes=30))

    assert listed[0]["absolute_expires_at"] == "2026-01-01T14:00:00+00:00"


def test_portal_session_limit_counts_only_portal_sessions_that_did_not_stop(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("teacher@example.com", "Teacher")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for index in range(5):
        repo.create_router_sign_in(user["id"], f"Old {index}", now=start + timedelta(minutes=index))
    later = start + timedelta(hours=3)
    issued = [
        repo.create_router_sign_in(user["id"], f"New {index}", now=later + timedelta(minutes=index))
        for index in range(10)
    ]

    check = later + timedelta(minutes=10)
    assert len(repo.list_router_sign_ins(user["id"], now=check)) == 10
    assert all(repo.authenticate_router_sign_in(token, now=check) is not None for token, _ in issued)


def test_purge_deletes_a_portal_session_30_days_after_it_stopped(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("teacher@example.com", "Teacher")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    repo.create_router_sign_in(user["id"], "Chrome", now=start)

    assert repo.purge_router_sign_ins(now=start + timedelta(days=30, hours=2)) == 0
    assert repo.purge_router_sign_ins(now=start + timedelta(days=30, hours=3)) == 1


def test_non_activity_validation_does_not_refresh_last_seen(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("student@gmail.com", "Student")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    token, _ = repo.create_router_sign_in(user["id"], "Chrome", now=start)

    assert repo.authenticate_router_sign_in(
        token,
        now=start + timedelta(minutes=10),
        refresh_activity=False,
    ) is not None
    session = repo.list_router_sign_ins(user["id"], now=start + timedelta(minutes=10))[0]
    assert session["last_seen_at"] == start.isoformat()


def test_suspending_user_revokes_sessions_and_disables_keys(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("teacher@school.edu", "Teacher")
    token, _ = repo.create_router_sign_in(user["id"], "Chrome")
    api_key = repo.issue_long_lived_key(user["id"])

    repo.update_user(user["id"], status="inactive")

    assert repo.authenticate_router_sign_in(token) is None
    assert repo.verify_api_key(api_key)[0] is False


def test_portal_session_events_exclude_secrets_and_old_sessions_are_purged(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("student@gmail.com", "Student")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    token, session = repo.create_router_sign_in(user["id"], "Safari", now=start)
    repo.revoke_router_sign_in(
        user["id"],
        session.sign_in_id,
        "user_logout",
        now=start + timedelta(hours=1),
    )

    with sqlite3.connect(settings.database.path) as conn:
        conn.row_factory = sqlite3.Row
        events = [dict(row) for row in conn.execute("SELECT * FROM portal_session_events")]
        assert [event["event_type"] for event in events] == [
            "session_created",
            "session_revoked_user_logout",
        ]
        assert all(token not in str(event) for event in events)

    assert repo.purge_router_sign_ins(now=start + timedelta(days=31, hours=2)) == 1


def test_sqlite_session_key_redeem_verify_and_prompt_log(tmp_path):
    settings = RouterSettings(
        auth=AuthSettings(
            teacher_domain="school.edu",
            admin_emails=("admin@school.edu",),
            session_secret="test-secret",
        ),
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)

    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    assert teacher["role"] == "teacher"
    assert student["role"] == "student"

    klass = repo.create_class(
        teacher_id=teacher["id"],
        name="AI 課程",
        ends_at=(datetime.now(UTC) + timedelta(days=1)).isoformat(),
    )
    session = repo.create_class_session(klass["id"], teacher["id"], "Test Session")
    redeemed = repo.redeem_invite(session["invite_code"], student["id"])

    context = repo.verify_api_key_context(redeemed["api_key"])
    assert context is not None
    assert context.user_id == student["id"]
    assert context.class_id == klass["id"]
    assert context.session_id == session["id"]

    repo.log_prompt(context, "user: hello", "user: hello", "fake-model", "ok", "127.0.0.1")
    logs = repo.list_prompt_logs(teacher["id"], klass["id"])
    assert logs[0]["user_name"] == "Student"
    assert logs[0]["user_email"] == "student@gmail.com"
    assert logs[0]["raw_prompt"] == "user: hello"


def test_prompt_log_stores_text_that_holds_nul_bytes_as_postgres_would(tmp_path):
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), _settings(tmp_path))
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "NUL", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    context = repo.verify_api_key_context(repo.redeem_invite(session["invite_code"], student["id"])["api_key"])

    repo.log_prompt(
        context,
        "user: before\x00after",
        "user: before\x00after",
        "fake-model",
        "ok",
        None,
        message_preview="before\x00after",
        response_preview="reply\x00tail",
    )

    [log] = repo.list_prompt_logs(teacher["id"], klass["id"])
    assert (log["raw_prompt"], log["message_preview"], log["response_preview"]) == (
        "user: before�after",
        "before�after",
        "reply�tail",
    )


def test_prompt_logs_can_be_filtered_by_time_range(tmp_path):
    settings = RouterSettings(database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")))
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Test Session")
    redeemed = repo.redeem_invite(session["invite_code"], student["id"])
    context = repo.verify_api_key_context(redeemed["api_key"])
    assert context is not None

    repo.log_prompt(context, "old prompt", "old prompt", "fake-model", "ok", None)
    repo.log_prompt(context, "new prompt", "new prompt", "fake-model", "ok", None)
    with repo._connect() as conn:
        conn.execute("UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?", ("2026-01-01T00:00:00+00:00", "old prompt"))
        conn.execute("UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?", ("2026-02-01T00:00:00+00:00", "new prompt"))

    logs = repo.list_prompt_logs(
        teacher_id=teacher["id"],
        class_id=klass["id"],
        start_at="2026-01-15T00:00:00+00:00",
        end_at="2026-02-15T00:00:00+00:00",
    )

    assert [log["raw_prompt"] for log in logs] == ["new prompt"]


def test_archive_prompt_logs_moves_old_logs_and_keeps_young_logs_on_an_ended_class(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        prompt_logs=PromptLogSettings(archive_after_days=15, delete_after_days=30),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")

    active = repo.create_class(teacher["id"], "Active", None)
    ended = repo.create_class(teacher["id"], "Ended", None)
    repo.set_class_status(ended["id"], "ended")
    active_session = repo.create_class_session(active["id"], teacher["id"], "Active Session")
    repo.set_class_status(ended["id"], "active")
    ended_session = repo.create_class_session(ended["id"], teacher["id"], "Ended Session")
    repo.set_class_status(ended["id"], "ended")

    active_key = repo.redeem_invite(active_session["invite_code"], student["id"])["api_key"]
    repo.set_class_status(ended["id"], "active")
    ended_key = repo.redeem_invite(ended_session["invite_code"], student["id"])["api_key"]
    repo.set_class_status(ended["id"], "ended")

    active_context = repo.verify_api_key_context(active_key)
    assert active_context is not None
    ended_context = active_context.__class__(
        user_id=student["id"],
        email="student@example.com",
        name="Student",
        role="student",
        session_id=ended_session["id"],
        class_id=ended["id"],
    )
    repo.log_prompt(active_context, "old active", "old active", "fake-model", "ok", None)
    repo.log_prompt(ended_context, "recent ended", "recent ended", "fake-model", "ok", None)
    repo.log_prompt(active_context, "recent active", "recent active", "fake-model", "ok", None)
    with repo._connect() as conn:
        conn.execute("UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?", ("2025-01-01T00:00:00+00:00", "old active"))
        conn.execute("UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?", ("2026-06-16T00:00:00+00:00", "recent ended"))
        conn.execute("UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?", ("2026-06-10T00:00:00+00:00", "recent active"))

    result = repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC), archive_after_days=15)

    assert result["archived"] == 1
    assert [log["raw_prompt"] for log in repo.list_prompt_logs(teacher["id"], active["id"])] == ["recent active"]
    assert [log["raw_prompt"] for log in repo.list_prompt_logs(teacher["id"], ended["id"])] == ["recent ended"]
    with sqlite3.connect(tmp_path / "archive" / "archive_2025.db") as conn:
        archived_2025 = conn.execute("SELECT raw_prompt, archived_at FROM prompt_logs_archive").fetchall()
    assert [row[0] for row in archived_2025] == ["old active"]
    assert archived_2025[0][1]


def test_archive_keeps_the_tier_name_and_confidence_in_an_older_archive_file(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        prompt_logs=PromptLogSettings(archive_after_days=15, delete_after_days=30),
    )
    (tmp_path / "archive").mkdir()
    with sqlite3.connect(tmp_path / "archive" / "archive_2025.db") as conn:
        conn.execute(
            """
            CREATE TABLE prompt_logs_archive (
                id INTEGER, user_id INTEGER, class_id INTEGER, session_id INTEGER,
                raw_prompt TEXT NOT NULL, final_prompt TEXT NOT NULL, model TEXT NOT NULL,
                status TEXT NOT NULL, client_ip TEXT, created_at TEXT NOT NULL,
                archived_at TEXT NOT NULL, message_preview TEXT, messages_json TEXT
            )
            """
        )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "Active", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    context = repo.verify_api_key_context(repo.redeem_invite(session["invite_code"], student["id"])["api_key"])
    repo.log_prompt(context, "tiered", "tiered", "openrouter@vendor/strong", "ok", None, tier=TierSelection("t-strong", "進階", 0.92))
    repo.log_prompt(context, "untiered", "untiered", "openrouter@vendor/light", "ok", None)
    with repo._connect() as conn:
        conn.execute("UPDATE prompt_logs SET created_at = ?", ("2025-01-01T00:00:00+00:00",))

    assert repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC), archive_after_days=15)["archived"] == 2

    with sqlite3.connect(tmp_path / "archive" / "archive_2025.db") as conn:
        rows = conn.execute(
            "SELECT raw_prompt, tier_name, tier_confidence FROM prompt_logs_archive ORDER BY raw_prompt"
        ).fetchall()
    assert rows == [("tiered", "進階", 0.92), ("untiered", None, None)]


def _archive_two_logs_with_token_counts(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        prompt_logs=PromptLogSettings(archive_after_days=15, delete_after_days=30),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "Active", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    context = repo.verify_api_key_context(repo.redeem_invite(session["invite_code"], student["id"])["api_key"])
    repo.log_prompt(context, "counted", "counted", "fake-model", "ok", None, 12, 30, 42)
    repo.log_prompt(context, "uncounted", "uncounted", "fake-model", "error", None)
    with repo._connect() as conn:
        conn.execute("UPDATE prompt_logs SET created_at = ?", ("2025-01-01T00:00:00+00:00",))

    assert repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC), archive_after_days=15)["archived"] == 2

    with sqlite3.connect(tmp_path / "archive" / "archive_2025.db") as conn:
        return conn.execute(
            "SELECT raw_prompt, prompt_tokens, completion_tokens, total_tokens"
            " FROM prompt_logs_archive ORDER BY raw_prompt"
        ).fetchall()


def test_archive_keeps_prompt_log_token_counts(tmp_path):
    assert _archive_two_logs_with_token_counts(tmp_path) == [("counted", 12, 30, 42), ("uncounted", 0, 0, 0)]


def test_archive_adds_token_columns_to_an_older_archive_file(tmp_path):
    (tmp_path / "archive").mkdir()
    with sqlite3.connect(tmp_path / "archive" / "archive_2025.db") as conn:
        conn.execute(
            """
            CREATE TABLE prompt_logs_archive (
                id INTEGER, user_id INTEGER, class_id INTEGER, session_id INTEGER,
                raw_prompt TEXT NOT NULL, final_prompt TEXT NOT NULL, model TEXT NOT NULL,
                status TEXT NOT NULL, client_ip TEXT, created_at TEXT NOT NULL,
                archived_at TEXT NOT NULL, message_preview TEXT, messages_json TEXT,
                api_endpoint TEXT, response_preview TEXT, tier_name TEXT, tier_confidence REAL
            )
            """
        )
        conn.execute(
            "INSERT INTO prompt_logs_archive(id, raw_prompt, final_prompt, model, status, created_at, archived_at)"
            " VALUES (999, 'already archived', 'already archived', 'fake-model', 'ok',"
            " '2025-01-01T00:00:00+00:00', '2025-02-01T00:00:00+00:00')"
        )

    assert _archive_two_logs_with_token_counts(tmp_path) == [
        ("already archived", 0, 0, 0),
        ("counted", 12, 30, 42),
        ("uncounted", 0, 0, 0),
    ]


def test_archive_prompt_logs_finishes_a_backlog_larger_than_one_batch(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        prompt_logs=PromptLogSettings(archive_after_days=15, delete_after_days=30),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "Active", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]
    context = repo.verify_api_key_context(key)
    assert context is not None
    for index in range(21):
        repo.log_prompt(context, f"old {index}", f"old {index}", "fake-model", "ok", None)
    with repo._connect() as conn:
        conn.execute("UPDATE prompt_logs SET created_at = ?", ("2026-01-01T00:00:00+00:00",))

    result = repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC), archive_after_days=15)

    assert result["archived"] == 21
    assert repo.list_prompt_logs(teacher["id"], klass["id"]) == []


def test_purge_archived_prompt_logs_deletes_by_created_at(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        prompt_logs=PromptLogSettings(archive_after_days=15, delete_after_days=30),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "Active", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]
    context = repo.verify_api_key_context(key)
    assert context is not None
    repo.log_prompt(context, "keep me", "keep me", "fake-model", "ok", None)
    repo.log_prompt(context, "delete me", "delete me", "fake-model", "ok", None)
    with repo._connect() as conn:
        conn.execute("UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?", ("2026-05-01T00:00:00+00:00", "delete me"))
        conn.execute("UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?", ("2026-06-10T00:00:00+00:00", "keep me"))
    now = datetime(2026, 6, 18, tzinfo=UTC)
    assert repo.archive_prompt_logs(now=now, archive_after_days=15)["archived"] == 1
    purged = repo.purge_archived_prompt_logs(now=now, delete_after_days=30)
    assert purged["deleted"] == 1
    with sqlite3.connect(tmp_path / "archive" / "archive_2026.db") as conn:
        rows = conn.execute("SELECT raw_prompt FROM prompt_logs_archive").fetchall()
    assert rows == []


def test_clear_all_archived_prompt_logs(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        prompt_logs=PromptLogSettings(archive_after_days=15, delete_after_days=30),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    ended = repo.create_class(teacher["id"], "Ended", None)
    session = repo.create_class_session(ended["id"], teacher["id"], "Session")
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]
    context = repo.verify_api_key_context(key)
    assert context is not None
    repo.log_prompt(context, "ended log", "ended log", "fake-model", "ok", None)
    repo.set_class_status(ended["id"], "ended")
    with repo._connect() as conn:
        conn.execute(
            "UPDATE prompt_logs SET created_at = ? WHERE raw_prompt = ?",
            ("2026-05-01T00:00:00+00:00", "ended log"),
        )
    assert repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC))["archived"] == 1
    cleared = repo.clear_all_archived_prompt_logs()
    assert cleared["deleted"] == 1
    with sqlite3.connect(tmp_path / "archive" / "archive_2026.db") as conn:
        count = conn.execute("SELECT COUNT(*) FROM prompt_logs_archive").fetchone()[0]
    assert count == 0


def test_delete_prompt_logs_for_users_keeps_other_users(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
        prompt_logs=PromptLogSettings(archive_after_days=15, delete_after_days=30),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    user_a = repo.upsert_google_user("a@example.com", "A")
    user_b = repo.upsert_google_user("b@example.com", "B")
    klass = repo.create_class(teacher["id"], "Class", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    key_a = repo.redeem_invite(session["invite_code"], user_a["id"])["api_key"]
    key_b = repo.redeem_invite(session["invite_code"], user_b["id"])["api_key"]
    ctx_a = repo.verify_api_key_context(key_a)
    ctx_b = repo.verify_api_key_context(key_b)
    assert ctx_a is not None and ctx_b is not None
    repo.log_prompt(ctx_a, "a-live", "a-live", "fake-model", "ok", None)
    repo.log_prompt(ctx_b, "b-live", "b-live", "fake-model", "ok", None)
    repo.set_class_status(klass["id"], "ended")
    with repo._connect() as conn:
        conn.execute("UPDATE prompt_logs SET created_at = ?", ("2026-05-01T00:00:00+00:00",))
    assert repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC))["archived"] == 2

    # new class for fresh live logs after archive
    live_class = repo.create_class(teacher["id"], "Live", None)
    live_session = repo.create_class_session(live_class["id"], teacher["id"], "Live Session")
    key_a2 = repo.redeem_invite(live_session["invite_code"], user_a["id"])["api_key"]
    key_b2 = repo.redeem_invite(live_session["invite_code"], user_b["id"])["api_key"]
    ctx_a2 = repo.verify_api_key_context(key_a2)
    ctx_b2 = repo.verify_api_key_context(key_b2)
    assert ctx_a2 is not None and ctx_b2 is not None
    repo.log_prompt(ctx_a2, "a-again", "a-again", "fake-model", "ok", None)
    repo.log_prompt(ctx_b2, "b-again", "b-again", "fake-model", "ok", None)

    usage = {item["user_id"]: item for item in repo.prompt_log_usage_by_user()}
    assert usage[user_a["id"]]["live_count"] == 1
    assert usage[user_a["id"]]["archive_count"] == 1
    assert usage[user_b["id"]]["live_count"] == 1
    assert usage[user_b["id"]]["archive_count"] == 1

    assert repo.delete_prompt_logs_for_users([]) == {"deleted_live": 0, "deleted_archive": 0, "deleted_token_usage": 0}
    result = repo.delete_prompt_logs_for_users([user_a["id"]])
    assert result == {"deleted_live": 1, "deleted_archive": 1, "deleted_token_usage": 0}

    remaining = repo.list_prompt_logs(teacher["id"], live_class["id"])
    assert [row["raw_prompt"] for row in remaining] == ["b-again"]
    with sqlite3.connect(tmp_path / "archive" / "archive_2026.db") as conn:
        archived = [row[0] for row in conn.execute("SELECT raw_prompt FROM prompt_logs_archive").fetchall()]
    assert archived == ["b-live"]
    usage_after = {item["user_id"]: item for item in repo.prompt_log_usage_by_user()}
    assert usage_after[user_a["id"]]["total_count"] == 0
    assert usage_after[user_b["id"]]["total_count"] == 2


def test_session_key_hash_updates_when_session_secret_rotates(tmp_path):
    settings = RouterSettings(
        auth=AuthSettings(session_secret="secret-a"),
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    klass = repo.create_class(
        teacher["id"],
        "AI",
        (datetime.now(UTC) + timedelta(days=1)).isoformat(),
    )
    session = repo.create_class_session(klass["id"], teacher["id"], "Test Session")
    repo.redeem_invite(session["invite_code"], student["id"])

    repo.settings = RouterSettings(
        auth=AuthSettings(session_secret="secret-b"),
        database=settings.database,
    )
    rotated = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]
    context = repo.verify_api_key_context(rotated)
    assert context is not None
    assert context.user_id == student["id"]


def test_verify_api_key_strips_surrounding_whitespace(tmp_path):
    settings = RouterSettings(
        auth=AuthSettings(session_secret="test-secret"),
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Test Session")
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]

    assert repo.verify_api_key_context(f"  {key}  ") is not None
    assert repo.verify_api_key_context(f"{key}\n") is not None


def test_create_session_with_session_at_sets_expires_at(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session_at = datetime(2026, 6, 21, 14, 0, tzinfo=UTC).isoformat()
    session = repo.create_class_session(
        klass["id"],
        teacher["id"],
        "第一堂",
        session_at=session_at,
        expires_at=datetime(2026, 6, 21, 17, 0, tzinfo=UTC).isoformat(),
    )
    assert session["session_at"] == session_at
    assert session["name"] == "第一堂"
    assert session["expires_at"] == datetime(2026, 6, 21, 17, 0, tzinfo=UTC).isoformat()


def _class_with_session_starting_at(tmp_path, session_at: datetime):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(
        klass["id"], teacher["id"], "第一堂",
        session_at=session_at.isoformat(),
        expires_at=(session_at + timedelta(hours=3)).isoformat(),
    )
    return repo, session


def test_classroom_api_key_is_not_started_before_session_at(tmp_path):
    repo, session = _class_with_session_starting_at(tmp_path, datetime.now(UTC) - timedelta(minutes=5))
    student = repo.upsert_google_user("student@example.com", "Student")
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]
    with repo._connect() as conn:
        conn.execute(
            "UPDATE class_sessions SET session_at = ? WHERE id = ?",
            ((datetime.now(UTC) + timedelta(hours=1)).isoformat(), session["id"]),
        )

    assert repo.verify_api_key_with_reason(key) == (None, "not_started")
    assert repo.verify_api_key_context(key) is None


def test_issued_classroom_api_key_follows_the_edited_session_window(tmp_path):
    start = datetime.now(UTC) - timedelta(minutes=5)
    repo, session = _class_with_session_starting_at(tmp_path, start)
    student = repo.upsert_google_user("student@example.com", "Student")
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]
    later_than_old_end = start + timedelta(hours=4)

    repo.update_class_session(
        session["class_id"], session["id"], expires_at=(start + timedelta(hours=6)).isoformat()
    )
    assert repo.verify_api_key_with_reason(key, now=later_than_old_end)[1] is None

    repo.update_class_session(
        session["class_id"], session["id"], session_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat()
    )
    assert repo.verify_api_key_with_reason(key) == (None, "not_started")


def test_personal_api_key_replaced_by_a_newer_one_is_invalid(tmp_path):
    repo, _ = _class_with_session_starting_at(tmp_path, datetime.now(UTC) - timedelta(minutes=5))
    teacher = repo.get_user_by_email("teacher@example.com")
    old_key = repo.issue_long_lived_key(teacher["id"])
    new_key = repo.issue_long_lived_key(teacher["id"])

    assert repo.verify_api_key_with_reason(old_key) == (None, "invalid")
    assert repo.verify_api_key_with_reason(new_key)[1] is None


def test_personal_api_key_of_a_disabled_user_is_disabled(tmp_path):
    repo, _ = _class_with_session_starting_at(tmp_path, datetime.now(UTC) - timedelta(minutes=5))
    teacher = repo.get_user_by_email("teacher@example.com")
    key = repo.issue_long_lived_key(teacher["id"])
    repo.update_user(teacher["id"], status="inactive")

    assert repo.verify_api_key_with_reason(key) == (None, "disabled")


def test_invite_cannot_be_redeemed_before_session_at(tmp_path):
    repo, session = _class_with_session_starting_at(tmp_path, datetime.now(UTC) + timedelta(hours=1))
    student = repo.upsert_google_user("student@example.com", "Student")

    with pytest.raises(ValueError, match="尚未開始"):
        repo.redeem_invite(session["invite_code"], student["id"])
    with pytest.raises(ValueError, match="尚未開始"):
        repo.redeem_invite_with_nickname(session["invite_code"], "小明")


def test_classroom_api_key_works_once_session_at_has_passed(tmp_path):
    repo, session = _class_with_session_starting_at(tmp_path, datetime.now(UTC) - timedelta(minutes=1))
    student = repo.upsert_google_user("student@example.com", "Student")
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]

    context, failure = repo.verify_api_key_with_reason(key)
    assert failure is None
    assert context is not None


def test_create_session_requires_name(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    with pytest.raises(ValueError, match="課堂名稱"):
        repo.create_class_session(klass["id"], teacher["id"], "   ")


def test_update_session_name(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Old Name")
    updated = repo.update_class_session(klass["id"], session["id"], name="New Name")
    assert updated is not None
    assert updated["name"] == "New Name"


def test_session_model_allowlist_round_trip(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "第一堂")
    template = load_vans_template()
    assert session["session_chat_language_models"] == without_auto_tiers(template)
    assert session["model_allowlist"] == template_model_ids(template)
    assert repo.get_session_model_allowlist(session["id"]) == template_model_ids(template)

    updated = repo.update_class_session(
        klass["id"],
        session["id"],
        model_allowlist=["ollama_cloud@minimax-m3:cloud"],
    )
    assert updated is not None
    assert updated["model_allowlist"] == ["ollama_cloud@minimax-m3:cloud"]
    assert repo.get_session_model_allowlist(session["id"]) == ["ollama_cloud@minimax-m3:cloud"]

    emptied = repo.update_class_session(klass["id"], session["id"], model_allowlist=[])
    assert emptied is not None
    assert emptied["model_allowlist"] == []
    assert repo.get_session_model_allowlist(session["id"]) == []

    restored = repo.update_class_session(
        klass["id"],
        session["id"],
        session_chat_language_models=template,
    )
    assert restored is not None
    assert restored["session_chat_language_models"] == template
    assert restored["model_allowlist"] == template_model_ids(template)
    assert repo.get_session_model_allowlist(session["id"]) == template_model_ids(template)


def test_get_active_keys_includes_session_name(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "AI Course", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Lesson 1")
    repo.redeem_invite(session["invite_code"], student["id"])
    keys = repo.get_active_keys(student["id"])
    session_keys = [k for k in keys if k["session_id"]]
    assert len(session_keys) == 1
    assert session_keys[0]["class_name"] == "AI Course"
    assert session_keys[0]["session_name"] == "Lesson 1"
    assert session_keys[0]["session_at"] is not None


def test_list_class_sessions_includes_redemption_count(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Test Session")
    repo.redeem_invite(session["invite_code"], student["id"])
    items = repo.list_class_sessions(klass["id"])
    assert len(items) == 1
    assert items[0]["redemption_count"] == 1


def test_redeem_same_invite_returns_same_key(tmp_path):
    settings = RouterSettings(
        auth=AuthSettings(session_secret="test-secret"),
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Test Session")
    first = repo.redeem_invite(session["invite_code"], student["id"])
    second = repo.redeem_invite(session["invite_code"], student["id"])
    assert first["api_key"] == second["api_key"]
    assert repo.verify_api_key_context(first["api_key"]) is not None


def test_end_session_invalidates_key_and_blocks_redeem(tmp_path):
    settings = RouterSettings(
        auth=AuthSettings(session_secret="test-secret"),
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Test Session")
    redeemed = repo.redeem_invite(session["invite_code"], student["id"])
    assert repo.verify_api_key_context(redeemed["api_key"]) is not None

    ended = repo.update_class_session(klass["id"], session["id"], status="ended")
    assert ended["status"] == "ended"
    assert parse_dt_iso(ended["expires_at"]) <= datetime.now(UTC)
    assert repo.verify_api_key_context(redeemed["api_key"]) is None
    with pytest.raises(ValueError):
        repo.redeem_invite(session["invite_code"], student["id"])

    with pytest.raises(ValueError, match="到期時間"):
        repo.update_class_session(klass["id"], session["id"], status="active")

    future = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    reopened = repo.update_class_session(klass["id"], session["id"], expires_at=future)
    assert reopened["status"] == "active"
    assert parse_dt_iso(reopened["expires_at"]) > datetime.now(UTC)
    assert repo.verify_api_key_context(redeemed["api_key"]) is not None


def test_agent_action_audit_accepts_a_target_outside_any_class_session(tmp_path):
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), _settings(tmp_path))
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")

    repo.record_agent_action_audit(
        actor_user_id=teacher["id"],
        action="release_key_quarantine",
        class_id=None,
        session_id=None,
        arguments={"provider": "ollama_cloud", "key_index": 0},
        invocation_channel="webmcp",
    )

    audits = repo.list_agent_action_audits()
    assert len(audits) == 1
    assert audits[0]["class_id"] is None
    assert audits[0]["session_id"] is None


def test_update_session_expires_at_syncs_api_keys(tmp_path):
    settings = RouterSettings(
        auth=AuthSettings(session_secret="test-secret"),
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Test Session")
    redeemed = repo.redeem_invite(session["invite_code"], student["id"])
    new_expires = (datetime.now(UTC) + timedelta(hours=5)).isoformat()
    updated = repo.update_class_session(klass["id"], session["id"], expires_at=new_expires)
    assert updated is not None
    keys = repo.get_active_keys(student["id"])
    session_key = next(k for k in keys if k["session_id"] == session["id"])
    assert parse_dt_iso(session_key["expires_at"]) == parse_dt_iso(updated["expires_at"])
    assert repo.verify_api_key_context(redeemed["api_key"]) is not None


def parse_dt_iso(value: str):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _carries_auto_tiers(document) -> bool:
    return any(
        "autoTiers" in provider or any("autoTier" in model for model in provider.get("models", []))
        for provider in document
    )


def test_a_sitting_filled_from_the_starter_gets_no_auto_tiers(tmp_path):
    assert _carries_auto_tiers(load_vans_template()), "the starter ships default Auto Tiers"
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), _settings(tmp_path))
    owner = repo.upsert_google_user("owner@gmail.com", "Owner")
    klass = repo.create_class(owner["id"], "No template", None)
    repo.create_class_session(klass["id"], owner["id"], "Week 1")

    document = repo.list_class_sessions(klass["id"])[0]["session_chat_language_models"]

    assert template_model_ids(document) == template_model_ids(load_vans_template())
    assert not _carries_auto_tiers(document)


def _usage_world(repo):
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "Usage", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    context = repo.verify_api_key_context(repo.redeem_invite(session["invite_code"], student["id"])["api_key"])
    assert context is not None
    return teacher, student, klass, context


def test_token_usage_is_recorded_queried_and_deleted_per_user(tmp_path):
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), _settings(tmp_path))
    teacher, student, klass, context = _usage_world(repo)
    repo.record_token_usage(context, "m", "/v1/chat/completions", 1, 2, 3)
    repo.record_token_usage(context, "m", "/v1/responses", 10, 20, 30)
    personal = context.__class__(user_id=student["id"], email=None, name=None)
    repo.record_token_usage(personal, "m", "/v1/chat/completions", 100, 100, 200)

    row = next(r for r in repo.class_usage(teacher["id"], klass["id"]) if r["user_id"] == student["id"])
    assert (row["prompt_tokens"], row["completion_tokens"], row["total_tokens"], row["request_count"]) == (11, 22, 33, 2)

    assert repo.delete_prompt_logs_for_users([student["id"]])["deleted_token_usage"] == 3
    row = next(r for r in repo.class_usage(teacher["id"], klass["id"]) if r["user_id"] == student["id"])
    assert (row["total_tokens"], row["request_count"]) == (0, 0)


def test_selector_usage_adds_tokens_but_not_requests_per_student_and_per_class_session(tmp_path):
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), _settings(tmp_path))
    teacher, student, klass, context = _usage_world(repo)
    student_id = student["id"]
    repo.record_token_usage(context, "selector", SELECTOR_USAGE_ENDPOINT, 5, 1, 6)
    repo.record_token_usage(context, "m", "/v1/chat/completions", 1, 2, 3)

    row = next(r for r in repo.class_usage(teacher["id"], klass["id"]) if r["user_id"] == student_id)
    assert (row["prompt_tokens"], row["completion_tokens"], row["total_tokens"], row["request_count"]) == (6, 3, 9, 1)
    sitting = next(s for s in row["sessions"] if s["session_id"] == context.session_id)
    assert (sitting["total_tokens"], sitting["request_count"]) == (9, 1)

    assert repo.delete_prompt_logs_for_users([student_id])["deleted_token_usage"] == 2


def _stored_last_used_at(repo, api_key_id: int) -> str | None:
    with repo._connect() as conn:
        row = conn.execute("SELECT last_used_at FROM api_keys WHERE id = ?", (api_key_id,)).fetchone()
    return row["last_used_at"]


def test_v1_check_writes_last_used_at_on_every_pass_while_the_key_check_waits_a_minute(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    api_key = repo.redeem_invite_with_nickname(session["invite_code"], "Ada")["api_key"]
    minute = timedelta(seconds=60)
    key_check_at = datetime.now(UTC) + timedelta(seconds=1)

    context, _ = repo.verify_api_key_with_reason(api_key, now=key_check_at, last_used_write_interval=minute)
    assert _stored_last_used_at(repo, context.api_key_id) == key_check_at.isoformat()
    repo.verify_api_key_with_reason(
        api_key, now=key_check_at + timedelta(seconds=10), last_used_write_interval=minute
    )
    assert _stored_last_used_at(repo, context.api_key_id) == key_check_at.isoformat()

    # `/v1/*` checks the same key a moment later, then again: each pass writes.
    for _ in range(2):
        written_a_second_ago = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        with repo._connect() as conn:
            conn.execute(
                "UPDATE api_keys SET last_used_at = ? WHERE id = ?", (written_a_second_ago, context.api_key_id)
            )
        assert repo.verify_api_key_context(api_key) is not None
        assert _stored_last_used_at(repo, context.api_key_id) != written_a_second_ago


def test_a_fresh_database_has_exactly_the_snapshot_columns(tmp_path):
    settings = _settings(tmp_path)
    SqliteRouterRepository(settings.database.path, settings)

    with sqlite3.connect(settings.database.path) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        columns = {
            table: frozenset(row[1] for row in conn.execute(f"PRAGMA table_info({table})"))
            for table in tables
        }

    # SQLite archives Prompt Logs in yearly files, so prompt_logs_archive is Postgres only.
    assert columns == SHARED_TABLE_COLUMNS


def test_class_sessions_of_many_classes_in_one_call(tmp_path):
    settings = RouterSettings(
        database=DatabaseSettings(path=str(tmp_path / "router.db"), archive_dir=str(tmp_path / "archive")),
    )
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), settings)
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    first = repo.create_class(teacher["id"], "AI", None)
    second = repo.create_class(teacher["id"], "ML", None)
    other = repo.create_class(teacher["id"], "Not asked", None)
    a = repo.create_class_session(first["id"], teacher["id"], "Week 1")
    b = repo.create_class_session(second["id"], teacher["id"], "Week 1")
    repo.create_class_session(other["id"], teacher["id"], "Week 1")

    sessions = sorted(repo.list_class_sessions_of_classes([first["id"], second["id"]]), key=lambda row: row["id"])

    assert sessions == [
        {"id": a["id"], "class_id": first["id"], "name": "Week 1", "session_at": a["session_at"], "expires_at": a["expires_at"]},
        {"id": b["id"], "class_id": second["id"], "name": "Week 1", "session_at": b["session_at"], "expires_at": b["expires_at"]},
    ]
    assert repo.list_class_sessions_of_classes([]) == []


def test_prompt_logs_filter_by_api_endpoints(tmp_path):
    from src.domain.entities.auth import AuthContext

    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Sitting")
    classroom = repo.verify_api_key_context(repo.redeem_invite(session["invite_code"], student["id"])["api_key"])
    personal = AuthContext(user_id=teacher["id"], email=None, name=None)
    for endpoint in ("/v1/chat/completions", "/v1/responses", "/v1/images"):
        repo.log_prompt(classroom, endpoint, endpoint, "m", "ok", None, api_endpoint=endpoint)
        repo.log_prompt(personal, endpoint, endpoint, "m", "ok", None, api_endpoint=endpoint)
    text = ["/v1/chat/completions", "/v1/responses"]

    class_text = repo.list_prompt_logs(teacher["id"], klass["id"], api_endpoints=text)
    personal_text = repo.list_personal_prompt_logs(teacher["id"], api_endpoints=text)

    assert sorted(row["api_endpoint"] for row in class_text) == text
    assert sorted(row["api_endpoint"] for row in personal_text) == text
    assert len(repo.list_prompt_logs(teacher["id"], klass["id"])) == 3
    assert repo.list_personal_prompt_logs(teacher["id"], api_endpoints=[]) == []


def test_a_router_sign_in_records_how_the_user_signed_in(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("student@gmail.com", "Student")

    google_token, _ = repo.create_router_sign_in(user["id"], "Chrome")
    nickname_token, _ = repo.create_router_sign_in(user["id"], "Edge", sign_in_method="nickname")

    assert repo.authenticate_router_sign_in(google_token).sign_in_method == "google"
    assert repo.authenticate_router_sign_in(nickname_token).sign_in_method == "nickname"
    listed = {item["browser_description"]: item["sign_in_method"] for item in repo.list_router_sign_ins(user["id"])}
    assert listed == {"Chrome": "google", "Edge": "nickname"}


def test_a_router_sign_in_refuses_an_unknown_sign_in_method(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("student@gmail.com", "Student")

    with pytest.raises(ValueError):
        repo.create_router_sign_in(user["id"], "Chrome", sign_in_method="password")


def test_a_portal_session_from_before_the_sign_in_method_becomes_a_google_router_sign_in(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("teacher@school.edu", "Teacher")
    token, issued = repo.create_router_sign_in(user["id"], "Chrome")
    with sqlite3.connect(settings.database.path) as conn:
        conn.execute("ALTER TABLE portal_sessions DROP COLUMN sign_in_method")

    # The startup migration runs on every start; the second start must change nothing.
    SqliteRouterRepository(settings.database.path, settings)
    reopened = SqliteRouterRepository(settings.database.path, settings)

    context = reopened.authenticate_router_sign_in(token)
    assert context is not None
    assert context.sign_in_id == issued.sign_in_id
    assert context.sign_in_method == "google"


def test_a_database_from_before_the_photo_address_gets_the_column(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    user = repo.upsert_google_user("student@example.com", "Student")
    with sqlite3.connect(settings.database.path) as conn:
        conn.execute("ALTER TABLE users DROP COLUMN picture_url")

    reopened = SqliteRouterRepository(settings.database.path, settings)
    assert reopened.get_user(user["id"])["name"] == "Student"
    assert reopened.own_picture_url(user["id"]) is None
    reopened.upsert_google_user("student@example.com", "Student", picture_url="https://photos.example.com/a.png")

    # The startup migration runs on every start; the next start must keep the address.
    again = SqliteRouterRepository(settings.database.path, settings)
    assert again.own_picture_url(user["id"]) == "https://photos.example.com/a.png"


def test_a_nickname_student_redeems_only_a_sitting_of_the_own_class(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "302", None)
    first = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    second = repo.create_class_session(klass["id"], teacher["id"], "Week 2")
    other = repo.create_class_session(repo.create_class(teacher["id"], "305", None)["id"], teacher["id"], "Week 1")
    student_id = repo.verify_api_key_context(
        repo.redeem_invite_with_nickname(first["invite_code"], "Ada")["api_key"]
    ).user_id

    same_class = repo.redeem_invite(second["invite_code"], student_id, own_class_only=True)

    assert repo.verify_api_key_context(same_class["api_key"]).user_id == student_id
    with pytest.raises(ValueError, match="暱稱"):
        repo.redeem_invite(other["invite_code"], student_id, own_class_only=True)
    assert set(repo.seat_session_ids(student_id)) == {first["id"], second["id"]}


def test_live_calls_count_per_user_and_month_and_keep_their_seconds_after_a_delete(tmp_path):
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), _settings(tmp_path))
    start = datetime(2026, 12, 19, 4, 0, tzinfo=UTC)
    december = (datetime(2026, 11, 30, 16, tzinfo=UTC), datetime(2026, 12, 31, 16, tzinfo=UTC))

    def add(call_id: str, user_id: int, *, video: bool = False, started_at: datetime = start) -> None:
        repo.add_live_call(
            LiveCall(
                call_id=call_id, user_id=user_id, class_id=3, session_id=4, model="openai@gpt-live-1.2",
                upstream_session_id=f"live_{call_id}", key_env="OPENAI_LIVE_API_KEY", video=video,
                started_at=started_at, last_heartbeat_at=started_at,
            )
        )

    add("a", 1)
    add("b", 1, video=True)
    add("c", 2)
    add("next-month", 1, started_at=december[1])
    later = start + timedelta(seconds=30)
    assert repo.record_live_heartbeat("a", later) is True
    repo.request_live_call_close("a", "client_close", later)
    repo.request_live_call_close("a", "heartbeat_timeout", later)
    assert repo.record_live_heartbeat("a", later) is False
    assert repo.get_live_call("a").closing
    assert [call.call_id for call in repo.list_open_live_calls()] == ["a", "b", "c", "next-month"]

    # "b" runs for 30 seconds, "c" too; "a" is closing but still counts.
    assert repo.live_seconds(*december, later) == {1: LiveSeconds(30, 30), 2: LiveSeconds(30, 0)}

    repo.finish_live_call("a", 100, None, estimated=False, at=later)
    repo.finish_live_call("a", 999, "expired", estimated=True, at=later)
    repo.finish_live_call("b", 50, "expired", estimated=True, at=later)
    repo.finish_live_call("c", 7, None, estimated=False, at=later)
    repo.finish_live_call("next-month", 1000, None, estimated=False, at=later)
    first, second = repo.get_live_call("a"), repo.get_live_call("b")
    assert (first.seconds, first.reason, first.estimated, first.last_heartbeat_at) == (100, "client_close", False, later)
    assert (second.seconds, second.reason, second.estimated, second.video) == (50, "expired", True, True)
    assert repo.live_seconds(*december, later) == {1: LiveSeconds(100, 50), 2: LiveSeconds(7, 0)}

    repo.delete_prompt_logs_for_users([1])
    assert repo.get_live_call("a").user_id is None
    assert repo.live_seconds(*december, later) == {None: LiveSeconds(100, 50), 2: LiveSeconds(7, 0)}
    assert repo.get_live_call("missing") is None


def test_voice_conversations_keep_their_usage(tmp_path):
    repo = SqliteRouterRepository(str(tmp_path / "router.db"), _settings(tmp_path))
    start = datetime(2026, 12, 19, 4, 0, tzinfo=UTC)
    december = (datetime(2026, 11, 30, 16, tzinfo=UTC), datetime(2026, 12, 31, 16, tzinfo=UTC))
    student = repo.upsert_google_user("student@school.edu", "Student")["id"]

    def conversation(conversation_id: str, **changes) -> VoiceConversation:
        row = VoiceConversation(
            conversation_id=conversation_id, user_id=student, class_id=3, session_id=4,
            model="openai@gpt-realtime-2.1", started_at=start,
        )
        return replace(row, **changes)

    def rows() -> dict[str, dict]:
        with repo._connect() as conn:
            found = conn.execute("SELECT * FROM voice_conversations ORDER BY id").fetchall()
        return {row["conversation_id"]: dict(row) for row in found}

    def token_usage() -> list[tuple]:
        with repo._connect() as conn:
            found = conn.execute("SELECT * FROM token_usage ORDER BY id").fetchall()
        return [
            (row["user_id"], row["class_id"], row["session_id"], row["model"], row["api_endpoint"],
             row["prompt_tokens"], row["completion_tokens"], row["total_tokens"])
            for row in found
        ]

    tokens = ConversationTokens(10, 20, 3, 4, 50, 60)
    known = conversation("known", tokens=tokens, conversation_cost_usd=0.25, caption_seconds=2.5, caption_cost_usd=0.05)
    # Each write holds the whole usage, so a repeated or a lost write changes nothing.
    repo.save_voice_conversation(conversation("known", conversation_cost_usd=0.0))
    repo.save_voice_conversation(known)
    repo.save_voice_conversation(known)
    assert token_usage() == []
    ended = replace(known, ended_at=start + timedelta(minutes=2), end_reason="client_close")
    repo.finish_voice_conversation(ended, counts_as_request=True)
    repo.finish_voice_conversation(replace(ended, end_reason="other", incomplete=True), counts_as_request=True)
    repo.save_voice_conversation(replace(known, tokens=ConversationTokens()))
    row = rows()["known"]
    assert (row["user_id"], row["class_id"], row["session_id"], row["model"]) == (student, 3, 4, "openai@gpt-realtime-2.1")
    assert [row[f"{kind}_tokens"] for kind in (
        "input_audio", "input_text", "cached_audio", "cached_text", "output_audio", "output_text"
    )] == [10, 20, 3, 4, 50, 60]
    assert (row["conversation_cost_usd"], row["caption_seconds"], row["caption_cost_usd"]) == (0.25, 2.5, 0.05)
    assert (row["end_reason"], bool(row["incomplete"])) == ("client_close", False)
    assert datetime.fromisoformat(row["ended_at"]) == ended.ended_at
    counted = (student, 3, 4, "openai@gpt-realtime-2.1", "/v1/realtime/conversation", 30, 110, 140)
    assert token_usage() == [counted]

    # A refused conversation is not a request. The first write of a conversation can be its last.
    refused = conversation("refused", conversation_cost_usd=0.0, ended_at=start, end_reason="upstream_error")
    repo.finish_voice_conversation(refused, counts_as_request=False)
    assert token_usage() == [counted]
    assert repo.voice_conversation_cost(student, *december) == VoiceConversationCost(2, pytest.approx(0.3), 0, 0)

    # Unknown is not 0, also when the captions have a price.
    repo.save_voice_conversation(conversation("unknown", tokens=tokens, caption_cost_usd=0.1))
    repo.save_voice_conversation(conversation("next-month", conversation_cost_usd=9.0, started_at=december[1]))
    repo.save_voice_conversation(conversation("personal", conversation_cost_usd=1.0, class_id=None, session_id=None))
    assert rows()["unknown"]["conversation_cost_usd"] is None
    assert repo.voice_conversation_cost(student, *december) == VoiceConversationCost(4, pytest.approx(1.4), 1, 0)
    assert repo.voice_conversation_cost(student + 1, *december) == VoiceConversationCost()

    # The next start of the router ends the rows that a stop left open, once.
    repo.delete_prompt_logs_for_users([student])
    assert {row["user_id"] for row in rows().values()} == {None}
    repo.save_voice_conversation(conversation("mine", tokens=tokens, conversation_cost_usd=0.5))
    restart = start + timedelta(hours=1)
    assert repo.end_interrupted_voice_conversations(restart) == 4
    assert repo.end_interrupted_voice_conversations(restart) == 0
    mine = rows()["mine"]
    assert (mine["end_reason"], bool(mine["incomplete"]), mine["output_text_tokens"]) == ("router_restarted", True, 60)
    assert mine["conversation_cost_usd"] == 0.5
    assert rows()["known"]["end_reason"] == "client_close"
    # Only "mine" adds a record. A row that lost its person cannot have one.
    assert token_usage() == [counted]
    assert repo.voice_conversation_cost(student, *december) == VoiceConversationCost(1, 0.5, 0, 1)


def test_realtime_translations_keep_their_usage(tmp_path):
    check_translations_keep_their_usage(
        lambda: SqliteRouterRepository(str(tmp_path / "router.db"), _settings(tmp_path))
    )


def test_class_usage_has_the_realtime_translations(tmp_path):
    check_class_usage_has_the_translations(SqliteRouterRepository(str(tmp_path / "router.db"), _settings(tmp_path)))


def _store_document_texts(repo: SqliteRouterRepository, texts: list) -> tuple[list[int], list[int]]:
    """Write each text as it is, as the document of one sitting and of one Router Model Template."""
    sessions, teachers = [], []
    for index, text in enumerate(texts):
        teacher = repo.upsert_google_user(f"teacher{index}@school.edu", "Teacher")
        klass = repo.create_class(teacher["id"], f"C{index}", None)
        sitting = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
        with sqlite3.connect(repo.db_path) as conn:
            conn.execute(
                "UPDATE class_sessions SET session_chat_language_models_json = ? WHERE id = ?", (text, sitting["id"])
            )
            conn.execute("DELETE FROM router_model_templates WHERE user_id = ?", (teacher["id"],))
            # The template column is NOT NULL, so an empty text stands for a missing document.
            conn.execute(
                "INSERT INTO router_model_templates(user_id, document_json, updated_at) VALUES (?, ?, 'before')",
                (teacher["id"], text or ""),
            )
        sessions.append(sitting["id"])
        teachers.append(teacher["id"])
    return sessions, teachers


def _stored_document_texts(path: str) -> tuple[list, list]:
    with sqlite3.connect(path) as conn:
        sittings = conn.execute(
            "SELECT session_chat_language_models_json AS text FROM class_sessions ORDER BY id"
        ).fetchall()
        templates = conn.execute("SELECT document_json AS text FROM router_model_templates ORDER BY user_id").fetchall()
    return [row[0] for row in sittings], [row[0] for row in templates]


def test_a_start_moves_the_captions_model_to_its_own_shelf_in_sittings_and_templates(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    [session_id], [teacher_id] = _store_document_texts(repo, [json.dumps(OLD_DOCUMENT, ensure_ascii=False)])

    reopened = SqliteRouterRepository(settings.database.path, settings)

    assert reopened.get_session_chat_language_models(session_id) == MOVED_DOCUMENT
    assert reopened.get_router_model_template(teacher_id) == MOVED_DOCUMENT


def test_a_second_start_writes_nothing_after_the_move(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    _store_document_texts(repo, [json.dumps(OLD_DOCUMENT, ensure_ascii=False)])
    SqliteRouterRepository(settings.database.path, settings)
    moved = _stored_document_texts(settings.database.path)
    assert json.loads(moved[0][0]) == MOVED_DOCUMENT

    with sqlite3.connect(settings.database.path) as watcher:
        # data_version changes when another connection writes to the file.
        before = watcher.execute("PRAGMA data_version").fetchone()
        SqliteRouterRepository(settings.database.path, settings)
        assert watcher.execute("PRAGMA data_version").fetchone() == before

    assert _stored_document_texts(settings.database.path) == moved


def test_a_start_writes_nothing_when_the_captions_model_is_not_on_the_file_transcription_shelf(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    texts = [json.dumps(document) for document in NOTHING_TO_MOVE]
    _store_document_texts(repo, texts)

    with sqlite3.connect(settings.database.path) as watcher:
        # data_version changes when another connection writes to the file.
        before = watcher.execute("PRAGMA data_version").fetchone()
        SqliteRouterRepository(settings.database.path, settings)
        assert watcher.execute("PRAGMA data_version").fetchone() == before

    assert _stored_document_texts(settings.database.path) == (texts, texts)


def test_a_start_keeps_damaged_documents_and_still_moves_the_others(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    old = json.dumps(OLD_DOCUMENT)
    _store_document_texts(repo, [old, None, *DAMAGED_TEXTS, old])

    SqliteRouterRepository(settings.database.path, settings)

    sittings, templates = _stored_document_texts(settings.database.path)
    assert sittings[1:-1] == [None, *DAMAGED_TEXTS]
    assert templates[1:-1] == ["", *DAMAGED_TEXTS]
    for text in (sittings[0], sittings[-1], templates[0], templates[-1]):
        assert json.loads(text) == MOVED_DOCUMENT


def test_a_start_keeps_a_document_with_invalid_utf8_and_still_moves_the_others(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    old = json.dumps(OLD_DOCUMENT, ensure_ascii=False)
    # Without the bad byte, this document would move.
    damaged = old.encode("utf-8").replace(b"VCRouter", b"VCRouter\xff")
    sessions, teachers = _store_document_texts(repo, [old, "", old])
    columns = (
        ("class_sessions", "id", "session_chat_language_models_json", sessions),
        ("router_model_templates", "user_id", "document_json", teachers),
    )
    with sqlite3.connect(settings.database.path) as conn:
        for table, key, column, ids in columns:
            conn.execute(f"UPDATE {table} SET {column} = CAST(? AS TEXT) WHERE {key} = ?", (damaged, ids[1]))

    SqliteRouterRepository(settings.database.path, settings)

    with sqlite3.connect(settings.database.path) as conn:
        for table, key, column, _ in columns:
            rows = conn.execute(f"SELECT typeof({column}), CAST({column} AS BLOB) FROM {table} ORDER BY {key}").fetchall()
            assert [row[0] for row in rows] == ["text"] * 3
            assert rows[1][1] == damaged
            assert json.loads(rows[0][1]) == json.loads(rows[2][1]) == MOVED_DOCUMENT


def test_a_start_moves_a_good_entry_next_to_damaged_parts(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    [session_id], [teacher_id] = _store_document_texts(repo, [PARTLY_DAMAGED_TEXT])

    reopened = SqliteRouterRepository(settings.database.path, settings)

    assert reopened.get_session_chat_language_models(session_id) == PARTLY_DAMAGED_MOVED
    assert reopened.get_router_model_template(teacher_id) == PARTLY_DAMAGED_MOVED


def test_a_document_with_shelves_is_read_and_a_start_does_not_change_its_text(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    text = json.dumps(SHELVES_DOCUMENT, ensure_ascii=False, indent=1)
    [session_id], [teacher_id] = _store_document_texts(repo, [text])

    reopened = SqliteRouterRepository(settings.database.path, settings)

    check_repository_reads_shelves(reopened, session_id, teacher_id)
    assert _stored_document_texts(settings.database.path) == ([text], [text])


def test_an_allowlist_change_takes_a_model_off_the_text_shelf_only(tmp_path):
    settings = _settings(tmp_path)
    repo = SqliteRouterRepository(settings.database.path, settings)
    [session_id], _ = _store_document_texts(repo, [json.dumps(SHELVES_DOCUMENT)])
    check_allowlist_change_keeps_the_other_shelves(repo, session_id)
