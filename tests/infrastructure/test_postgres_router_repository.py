import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from src.domain.auto_tier import TierSelection
from src.domain.session_model_allowlist import template_model_ids
from src.domain.vcr_auto import SELECTOR_USAGE_ENDPOINT
from src.domain.live_call import LiveCall, LiveSeconds
from src.domain.voice_conversation_usage import (
    ConversationTokens,
    VoiceConversation,
    VoiceConversationCost,
)
from src.infrastructure.config import AuthSettings, DatabaseSettings, RouterSettings
from src.infrastructure.repositories.factory import build_router_repository
from src.infrastructure.vscode.merge_chat_language_models import load_vans_template
from tests.infrastructure.fresh_schema_snapshot import POSTGRES_ONLY_TABLE_COLUMNS, SHARED_TABLE_COLUMNS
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


def _settings(url: str) -> RouterSettings:
    return RouterSettings(
        auth=AuthSettings(
            teacher_domain="school.edu",
            admin_emails=("admin@school.edu",),
            session_secret="test-secret",
        ),
        database=DatabaseSettings(
            url=url,
            archive_dir="/tmp/vcr-archive",
        ),
    )


@pytest.fixture
def open_repo(postgres_url):
    """Open a repository on the test database, like one more start of the router. Its pool closes after the test."""
    opened = []

    def open_one():
        opened.append(build_router_repository(_settings(postgres_url)))
        return opened[-1]

    yield open_one
    for repo in opened:
        repo.close()


@pytest.fixture
def postgres_repo(open_repo):
    repo = open_repo()
    yield repo
    with repo._connect() as conn:
        conn.execute(
            """
            TRUNCATE realtime_translations, voice_conversations, live_calls, token_usage, prompt_logs_archive, prompt_logs, api_keys, session_redemptions,
            class_members, class_sessions, classes, user_roles, users
            RESTART IDENTITY CASCADE
            """
        )


def test_postgres_portal_session_roundtrip(postgres_repo):
    user = postgres_repo.upsert_google_user("student@gmail.com", "Student")
    token, issued = postgres_repo.create_router_sign_in(user["id"], "Chrome on Linux")

    authenticated = postgres_repo.authenticate_router_sign_in(token)

    assert authenticated is not None
    assert authenticated.sign_in_id == issued.sign_in_id
    assert postgres_repo.list_router_sign_ins(user["id"])[0]["browser_description"] == "Chrome on Linux"


def test_postgres_portal_session_lasts_two_hours_from_sign_in(postgres_repo):
    user = postgres_repo.upsert_google_user("student@gmail.com", "Student")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    token, issued = postgres_repo.create_router_sign_in(user["id"], "Chrome", now=start)

    assert issued.absolute_expires_at == start + timedelta(hours=2)
    assert postgres_repo.authenticate_router_sign_in(
        token, now=start + timedelta(hours=2) - timedelta(seconds=1)
    ) is not None
    assert postgres_repo.authenticate_router_sign_in(token, now=start + timedelta(hours=2)) is None


def test_postgres_portal_session_activity_does_not_extend_two_hours(postgres_repo):
    user = postgres_repo.upsert_google_user("student@gmail.com", "Student")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    token, _ = postgres_repo.create_router_sign_in(user["id"], "Chrome", now=start)

    for minutes in range(5, 120, 5):
        assert postgres_repo.authenticate_router_sign_in(token, now=start + timedelta(minutes=minutes)) is not None

    assert postgres_repo.authenticate_router_sign_in(token, now=start + timedelta(hours=2)) is None
    assert postgres_repo.list_router_sign_ins(user["id"], now=start + timedelta(hours=2)) == []


def test_postgres_portal_session_from_before_the_two_hour_rule_stops_two_hours_after_creation(postgres_repo):
    user = postgres_repo.upsert_google_user("teacher@school.edu", "Teacher")
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    created_at = now - timedelta(hours=3)
    token, issued = postgres_repo.create_router_sign_in(user["id"], "Chrome", now=created_at)
    with postgres_repo._connect() as conn:
        conn.execute(
            "UPDATE portal_sessions SET absolute_expires_at = %s WHERE id = %s",
            ((created_at + timedelta(days=7)).isoformat(), issued.sign_in_id),
        )

    assert postgres_repo.list_router_sign_ins(user["id"], now=now) == []
    assert postgres_repo.authenticate_router_sign_in(token, now=now) is None


def test_postgres_listed_portal_session_from_before_the_two_hour_rule_shows_expiry_two_hours_after_creation(
    postgres_repo,
):
    user = postgres_repo.upsert_google_user("teacher@school.edu", "Teacher")
    created_at = datetime(2026, 1, 1, 12, tzinfo=UTC)
    _token, issued = postgres_repo.create_router_sign_in(user["id"], "Chrome", now=created_at)
    with postgres_repo._connect() as conn:
        conn.execute(
            "UPDATE portal_sessions SET absolute_expires_at = %s WHERE id = %s",
            ("2026-01-08T12:00:00+00:00", issued.sign_in_id),
        )

    listed = postgres_repo.list_router_sign_ins(user["id"], now=created_at + timedelta(minutes=30))

    assert listed[0]["absolute_expires_at"] == "2026-01-01T14:00:00+00:00"


def test_postgres_portal_session_limit_counts_only_portal_sessions_that_did_not_stop(postgres_repo):
    user = postgres_repo.upsert_google_user("teacher@school.edu", "Teacher")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for index in range(5):
        postgres_repo.create_router_sign_in(user["id"], f"Old {index}", now=start + timedelta(minutes=index))
    later = start + timedelta(hours=3)
    issued = [
        postgres_repo.create_router_sign_in(user["id"], f"New {index}", now=later + timedelta(minutes=index))
        for index in range(10)
    ]

    check = later + timedelta(minutes=10)
    assert len(postgres_repo.list_router_sign_ins(user["id"], now=check)) == 10
    assert all(postgres_repo.authenticate_router_sign_in(token, now=check) is not None for token, _ in issued)


def test_postgres_purge_deletes_a_portal_session_30_days_after_it_stopped(postgres_repo):
    user = postgres_repo.upsert_google_user("teacher@school.edu", "Teacher")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    postgres_repo.create_router_sign_in(user["id"], "Chrome", now=start)

    assert postgres_repo.purge_router_sign_ins(now=start + timedelta(days=30, hours=2)) == 0
    assert postgres_repo.purge_router_sign_ins(now=start + timedelta(days=30, hours=3)) == 1


def test_postgres_session_key_redeem_verify_and_prompt_log(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    assert teacher["role"] == "teacher"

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

    repo.log_prompt(context, "user: hello", "user: hello", "fake-model", "ok", "127.0.0.1")
    logs = repo.list_prompt_logs(klass["id"])
    assert logs[0]["raw_prompt"] == "user: hello"


def test_postgres_replaced_personal_api_key_is_invalid_and_a_disabled_users_is_disabled(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    old_key = repo.issue_long_lived_key(teacher["id"])
    new_key = repo.issue_long_lived_key(teacher["id"])

    assert repo.verify_api_key_with_reason(old_key) == (None, "invalid")
    assert repo.verify_api_key_with_reason(new_key)[1] is None

    repo.update_user(teacher["id"], status="inactive")
    assert repo.verify_api_key_with_reason(new_key) == (None, "disabled")


def test_postgres_archive_moves_logs_to_archive_table(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    ended = repo.create_class(teacher["id"], "Ended", None)
    repo.set_class_status(ended["id"], "ended")
    repo.set_class_status(ended["id"], "active")
    ended_session = repo.create_class_session(ended["id"], teacher["id"], "Ended Session")
    repo.set_class_status(ended["id"], "ended")
    repo.set_class_status(ended["id"], "active")
    ended_key = repo.redeem_invite(ended_session["invite_code"], student["id"])["api_key"]
    context = repo.verify_api_key_context(ended_key)
    assert context is not None
    repo.set_class_status(ended["id"], "ended")
    repo.log_prompt(context, "ended log", "ended log", "fake-model", "ok", None)
    with repo._connect() as conn:
        conn.execute(
            "UPDATE prompt_logs SET created_at = %s WHERE raw_prompt = %s",
            ("2026-05-01T00:00:00+00:00", "ended log"),
        )

    result = repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC), archive_after_days=15)
    assert result["archived"] == 1
    assert repo.list_prompt_logs(ended["id"]) == []

    with repo._connect() as conn:
        archived = conn.execute(
            "SELECT raw_prompt FROM prompt_logs_archive WHERE raw_prompt = %s",
            ("ended log",),
        ).fetchall()
    assert len(archived) == 1

    cleared = repo.clear_all_archived_prompt_logs()
    assert cleared["deleted"] == 1
    with repo._connect() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM prompt_logs_archive").fetchone()["n"] == 0


def _student_context(repo):
    teacher = repo.upsert_google_user("teacher@example.com", "Teacher")
    repo.update_user(teacher["id"], role="teacher")
    student = repo.upsert_google_user("student@example.com", "Student")
    klass = repo.create_class(teacher["id"], "Tiers", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Session")
    context = repo.verify_api_key_context(repo.redeem_invite(session["invite_code"], student["id"])["api_key"])
    assert context is not None
    return teacher, klass, context


def test_postgres_prompt_log_keeps_tier_name_and_confidence(postgres_repo):
    repo = postgres_repo
    teacher, klass, context = _student_context(repo)
    repo.log_prompt(context, "tiered", "tiered", "openrouter@vendor/strong", "ok", None, tier=TierSelection("t-strong", "進階", 0.92))
    repo.log_prompt(context, "untiered", "untiered", "openrouter@vendor/light", "ok", None)

    logs = repo.list_prompt_logs(klass["id"])

    assert sorted((log["raw_prompt"], log["tier_name"], log["tier_confidence"]) for log in logs) == [
        ("tiered", "進階", 0.92),
        ("untiered", None, None),
    ]


def test_postgres_prompt_log_stores_text_that_holds_nul_bytes(postgres_repo):
    # Postgres TEXT rejects NUL (0x00); a coding agent's prompt can carry one.
    repo = postgres_repo
    teacher, klass, context = _student_context(repo)

    repo.log_prompt(
        context,
        "user: before\x00after",
        "user: before\x00after",
        "openrouter@vendor/model",
        "ok",
        None,
        message_preview="before\x00after",
        response_preview="reply\x00tail",
    )

    [log] = repo.list_prompt_logs(klass["id"])
    assert (log["raw_prompt"], log["message_preview"], log["response_preview"]) == (
        "user: before�after",
        "before�after",
        "reply�tail",
    )


def test_postgres_archive_keeps_tier_name_and_confidence(postgres_repo):
    repo = postgres_repo
    _, _, context = _student_context(repo)
    repo.log_prompt(context, "tiered", "tiered", "openrouter@vendor/strong", "ok", None, tier=TierSelection("t-strong", "進階", 0.92))
    repo.log_prompt(context, "untiered", "untiered", "openrouter@vendor/light", "ok", None)
    with repo._connect() as conn:
        conn.execute("UPDATE prompt_logs SET created_at = %s", ("2026-05-01T00:00:00+00:00",))

    assert repo.archive_prompt_logs(now=datetime(2026, 6, 18, tzinfo=UTC), archive_after_days=15)["archived"] == 2

    with repo._connect() as conn:
        rows = conn.execute(
            "SELECT raw_prompt, tier_name, tier_confidence FROM prompt_logs_archive ORDER BY raw_prompt"
        ).fetchall()
    assert [(r["raw_prompt"], r["tier_name"], r["tier_confidence"]) for r in rows] == [
        ("tiered", "進階", 0.92),
        ("untiered", None, None),
    ]


def test_postgres_nickname_redeem_identity_is_per_class(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    first = repo.redeem_invite_with_nickname(session["invite_code"], "Ada")
    again = repo.redeem_invite_with_nickname(session["invite_code"], "Ada")
    assert first["api_key"] == again["api_key"]

    other = repo.create_class(teacher["id"], "Other", None)
    other_session = repo.create_class_session(other["id"], teacher["id"], "Week 1")
    other_redeem = repo.redeem_invite_with_nickname(other_session["invite_code"], "Ada")
    user_a = repo.verify_api_key_context(first["api_key"]).user_id
    user_b = repo.verify_api_key_context(other_redeem["api_key"]).user_id
    assert user_a != user_b


def test_postgres_session_seat_limit_blocks_new_identities(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    assert session["seat_limit"] == 60
    repo.update_class_session(klass["id"], session["id"], seat_limit=1)
    first = repo.redeem_invite_with_nickname(session["invite_code"], "Ada")
    assert first["api_key"].startswith("vcr_sk_")
    with pytest.raises(ValueError, match="座位已滿"):
        repo.redeem_invite_with_nickname(session["invite_code"], "Bob")
    again = repo.redeem_invite_with_nickname(session["invite_code"], "Ada")
    assert again["api_key"] == first["api_key"]
    items = repo.list_class_sessions(klass["id"])
    assert "nickname_seat_count" not in items[0]
    assert items[0]["redemption_count"] == 1
    assert items[0]["seat_limit"] == 1
    student = repo.upsert_google_user("student@gmail.com", "Student")
    with pytest.raises(ValueError, match="無法領取"):
        repo.redeem_invite(session["invite_code"], student["id"])


def test_postgres_web_search_switch_is_off_until_turned_on(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    assert session["web_search_enabled"] is False
    assert repo.is_web_search_enabled(session["id"]) is False
    updated = repo.update_class_session(klass["id"], session["id"], web_search_enabled=True)
    assert updated["web_search_enabled"] is True
    assert repo.is_web_search_enabled(session["id"]) is True
    repo.update_class_session(klass["id"], session["id"], web_search_enabled=False)
    assert repo.is_web_search_enabled(session["id"]) is False


def _carries_auto_tiers(document) -> bool:
    return any(
        "autoTiers" in provider or any("autoTier" in model for model in provider.get("models", []))
        for provider in document
    )


def test_postgres_sitting_filled_from_the_starter_gets_no_auto_tiers(postgres_repo):
    assert _carries_auto_tiers(load_vans_template()), "the starter ships default Auto Tiers"
    repo = postgres_repo
    owner = repo.upsert_google_user("owner@gmail.com", "Owner")
    klass = repo.create_class(owner["id"], "No template", None)
    repo.create_class_session(klass["id"], owner["id"], "Week 1")

    document = repo.list_class_sessions(klass["id"])[0]["session_chat_language_models"]

    assert template_model_ids(document) == template_model_ids(load_vans_template())
    assert not _carries_auto_tiers(document)


def _usage_world(repo):
    teacher, klass, context = _student_context(repo)
    return teacher, context.user_id, klass, context


def test_postgres_token_usage_is_recorded_queried_and_deleted_per_user(postgres_repo):
    repo = postgres_repo
    teacher, student_id, klass, context = _usage_world(repo)
    repo.record_token_usage(context, "m", "/v1/chat/completions", 1, 2, 3)
    repo.record_token_usage(context, "m", "/v1/responses", 10, 20, 30)
    personal = context.__class__(user_id=student_id, email=None, name=None)
    repo.record_token_usage(personal, "m", "/v1/chat/completions", 100, 100, 200)

    row = next(r for r in repo.class_usage(klass["id"]) if r["user_id"] == student_id)
    assert (row["prompt_tokens"], row["completion_tokens"], row["total_tokens"], row["request_count"]) == (11, 22, 33, 2)

    assert repo.delete_prompt_logs_for_users([student_id])["deleted_token_usage"] == 3
    row = next(r for r in repo.class_usage(klass["id"]) if r["user_id"] == student_id)
    assert (row["total_tokens"], row["request_count"]) == (0, 0)


def test_postgres_selector_usage_adds_tokens_but_not_requests_per_student_and_per_class_session(postgres_repo):
    repo = postgres_repo
    teacher, student_id, klass, context = _usage_world(repo)
    repo.record_token_usage(context, "selector", SELECTOR_USAGE_ENDPOINT, 5, 1, 6)
    repo.record_token_usage(context, "m", "/v1/chat/completions", 1, 2, 3)

    row = next(r for r in repo.class_usage(klass["id"]) if r["user_id"] == student_id)
    assert (row["prompt_tokens"], row["completion_tokens"], row["total_tokens"], row["request_count"]) == (6, 3, 9, 1)
    sitting = next(s for s in row["sessions"] if s["session_id"] == context.session_id)
    assert (sitting["total_tokens"], sitting["request_count"]) == (9, 1)

    assert repo.delete_prompt_logs_for_users([student_id])["deleted_token_usage"] == 2


def _postgres_last_used_at(repo, api_key_id: int) -> str | None:
    with repo._connect() as conn:
        row = conn.execute("SELECT last_used_at FROM api_keys WHERE id = %s", (api_key_id,)).fetchone()
    return row["last_used_at"]


def test_postgres_v1_check_writes_last_used_at_on_every_pass_while_the_key_check_waits_a_minute(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
    api_key = repo.redeem_invite_with_nickname(session["invite_code"], "Ada")["api_key"]
    minute = timedelta(seconds=60)
    key_check_at = datetime.now(UTC) + timedelta(seconds=1)

    context, _ = repo.verify_api_key_with_reason(api_key, now=key_check_at, last_used_write_interval=minute)
    assert _postgres_last_used_at(repo, context.api_key_id) == key_check_at.isoformat()
    repo.verify_api_key_with_reason(
        api_key, now=key_check_at + timedelta(seconds=10), last_used_write_interval=minute
    )
    assert _postgres_last_used_at(repo, context.api_key_id) == key_check_at.isoformat()
    repo.verify_api_key_with_reason(
        api_key, now=key_check_at + timedelta(seconds=61), last_used_write_interval=minute
    )
    assert _postgres_last_used_at(repo, context.api_key_id) == (key_check_at + timedelta(seconds=61)).isoformat()

    # `/v1/*` checks the same key a moment later, then again: each pass writes.
    for _ in range(2):
        written_a_second_ago = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        with repo._connect() as conn:
            conn.execute(
                "UPDATE api_keys SET last_used_at = %s WHERE id = %s", (written_a_second_ago, context.api_key_id)
            )
        assert repo.verify_api_key_context(api_key) is not None
        assert _postgres_last_used_at(repo, context.api_key_id) != written_a_second_ago


def test_postgres_role_table_roles_ignore_the_legacy_role_column(postgres_repo):
    repo = postgres_repo
    admin = repo.upsert_google_user("admin@school.edu", "Admin")
    legacy = repo.upsert_google_user("legacy@gmail.com", "Legacy")
    with repo._connect() as conn:
        conn.execute("UPDATE users SET role = 'admin' WHERE id = %s", (legacy["id"],))
        conn.execute("DELETE FROM user_roles WHERE user_id = %s", (legacy["id"],))

    assert repo.role_table_roles(admin["id"]) == ("admin", "student", "teacher")
    assert repo.role_table_roles(legacy["id"]) == ()


def test_postgres_issued_classroom_api_key_follows_the_edited_session_window(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    klass = repo.create_class(teacher["id"], "AI 課程", None)
    start = datetime.now(UTC) - timedelta(minutes=5)
    session = repo.create_class_session(
        klass["id"], teacher["id"], "第一堂",
        session_at=start.isoformat(), expires_at=(start + timedelta(hours=2)).isoformat(),
    )
    key = repo.redeem_invite(session["invite_code"], student["id"])["api_key"]

    repo.update_class_session(klass["id"], session["id"], expires_at=(start + timedelta(hours=6)).isoformat())
    assert repo.verify_api_key_with_reason(key, now=start + timedelta(hours=4))[1] is None

    repo.update_class_session(
        klass["id"], session["id"], session_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat()
    )
    assert repo.verify_api_key_with_reason(key) == (None, "not_started")


def test_postgres_a_fresh_database_has_exactly_the_snapshot_columns(postgres_repo, postgres_url):
    schema = f"fresh_schema_{uuid.uuid4().hex[:12]}"
    base_url = postgres_url
    separator = "&" if "?" in base_url else "?"
    fresh_url = f"{base_url}{separator}options=-csearch_path%3D{schema}"
    with psycopg.connect(base_url, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
    try:
        settings = _settings(postgres_repo.database_url)
        build_router_repository(
            replace(settings, database=replace(settings.database, url=fresh_url))
        ).close()
        with psycopg.connect(base_url) as conn:
            rows = conn.execute(
                "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = %s",
                (schema,),
            ).fetchall()
    finally:
        with psycopg.connect(base_url, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")

    columns: dict[str, set[str]] = {}
    for table, column in rows:
        columns.setdefault(table, set()).add(column)

    # Postgres archives Prompt Logs in a table; SQLite uses yearly files instead.
    assert {table: frozenset(names) for table, names in columns.items()} == {
        **SHARED_TABLE_COLUMNS,
        **POSTGRES_ONLY_TABLE_COLUMNS,
    }


def test_postgres_get_class_session_finds_a_sitting_by_id_alone(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Week 1")

    found = repo.get_class_session(session["id"])

    assert found["id"] == session["id"]
    assert found["class_id"] == klass["id"]
    assert found["expires_at"] == session["expires_at"]
    assert repo.get_class_session(session["id"] + 1000) is None


def test_postgres_class_sessions_of_many_classes_in_one_call(postgres_repo):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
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


def test_postgres_personal_prompt_logs_list_own_rows_with_no_session_and_apply_filters(postgres_repo):
    from src.domain.entities.auth import AuthContext

    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    other = repo.upsert_google_user("other@school.edu", "Other")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Sitting")
    classroom = repo.verify_api_key_context(repo.redeem_invite(session["invite_code"], student["id"])["api_key"])

    def personal(user, prompt, **kwargs):
        repo.log_prompt(AuthContext(user_id=user["id"], email=None, name=None), prompt, prompt, "m", "ok", None, **kwargs)

    personal(teacher, "alpha", message_preview="needle-msg")
    personal(teacher, "beta", response_preview="needle-reply")
    personal(teacher, "gamma")
    personal(other, "other alpha")
    repo.log_prompt(classroom, "classroom alpha", "classroom alpha", "m", "ok", None)
    with repo._connect() as conn:
        for day, prompt in enumerate(["alpha", "beta", "gamma"], start=1):
            conn.execute(
                "UPDATE prompt_logs SET created_at = %s WHERE raw_prompt = %s",
                (f"2026-06-0{day}T00:00:00+00:00", prompt),
            )

    own = repo.list_personal_prompt_logs(teacher["id"])
    keyword = repo.list_personal_prompt_logs(teacher["id"], keyword="needle")
    by_name = repo.list_personal_prompt_logs(teacher["id"], keyword="Teacher")
    ranged = repo.list_personal_prompt_logs(
        teacher["id"], start_at="2026-06-02T00:00:00+00:00", end_at="2026-06-02T23:00:00+00:00"
    )

    assert [row["raw_prompt"] for row in own] == ["gamma", "beta", "alpha"]
    assert sorted(row["raw_prompt"] for row in keyword) == ["alpha", "beta"]
    assert by_name == []
    assert [row["raw_prompt"] for row in ranged] == ["beta"]
    assert repo.list_personal_prompt_logs(student["id"]) == []
    assert len(repo.list_personal_prompt_logs(teacher["id"], limit=2)) == 2


def test_postgres_get_personal_prompt_log_hits_own_row_and_misses_other_classroom_and_absent(postgres_repo):
    from src.domain.entities.auth import AuthContext

    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    other = repo.upsert_google_user("other@school.edu", "Other")
    student = repo.upsert_google_user("student@gmail.com", "Student")
    klass = repo.create_class(teacher["id"], "AI", None)
    session = repo.create_class_session(klass["id"], teacher["id"], "Sitting")
    classroom = repo.verify_api_key_context(repo.redeem_invite(session["invite_code"], student["id"])["api_key"])

    repo.log_prompt(
        AuthContext(user_id=teacher["id"], email=None, name=None), "mine", "mine", "m", "ok", None,
        response_preview="reply", api_endpoint="/v1/chat/completions",
        messages_json='[{"role":"user","content":"mine"}]',
    )
    repo.log_prompt(AuthContext(user_id=other["id"], email=None, name=None), "theirs", "theirs", "m", "ok", None)
    repo.log_prompt(classroom, "classroom", "classroom", "m", "ok", None)
    with repo._connect() as conn:
        ids = {
            row["raw_prompt"]: row["id"]
            for row in conn.execute("SELECT id, raw_prompt FROM prompt_logs").fetchall()
        }

    hit = repo.get_personal_prompt_log(teacher["id"], ids["mine"])

    assert hit == {
        "messages": [{"role": "user", "content": "mine"}],
        "api_endpoint": "/v1/chat/completions",
        "response_preview": "reply",
    }
    assert repo.get_personal_prompt_log(teacher["id"], ids["theirs"]) is None
    assert repo.get_personal_prompt_log(student["id"], ids["classroom"]) is None
    assert repo.get_personal_prompt_log(teacher["id"], 999999) is None


def test_postgres_prompt_logs_filter_by_api_endpoints(postgres_repo):
    from src.domain.entities.auth import AuthContext

    repo = postgres_repo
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

    class_text = repo.list_prompt_logs(klass["id"], api_endpoints=text)
    personal_text = repo.list_personal_prompt_logs(teacher["id"], api_endpoints=text)

    assert sorted(row["api_endpoint"] for row in class_text) == text
    assert sorted(row["api_endpoint"] for row in personal_text) == text
    assert len(repo.list_prompt_logs(klass["id"])) == 3
    assert repo.list_personal_prompt_logs(teacher["id"], api_endpoints=[]) == []


def test_postgres_router_sign_in_records_how_the_user_signed_in(postgres_repo):
    user = postgres_repo.upsert_google_user("student@gmail.com", "Student")

    google_token, _ = postgres_repo.create_router_sign_in(user["id"], "Chrome")
    nickname_token, _ = postgres_repo.create_router_sign_in(user["id"], "Edge", sign_in_method="nickname")

    assert postgres_repo.authenticate_router_sign_in(google_token).sign_in_method == "google"
    assert postgres_repo.authenticate_router_sign_in(nickname_token).sign_in_method == "nickname"
    listed = {
        item["browser_description"]: item["sign_in_method"]
        for item in postgres_repo.list_router_sign_ins(user["id"])
    }
    assert listed == {"Chrome": "google", "Edge": "nickname"}


def test_postgres_portal_session_from_before_the_sign_in_method_becomes_a_google_router_sign_in(postgres_repo, open_repo):
    user = postgres_repo.upsert_google_user("teacher@school.edu", "Teacher")
    token, issued = postgres_repo.create_router_sign_in(user["id"], "Chrome")
    with postgres_repo._connect() as conn:
        conn.execute("ALTER TABLE portal_sessions DROP COLUMN sign_in_method")

    # The startup migration runs on every start; the second start must change nothing.
    open_repo()
    reopened = open_repo()

    context = reopened.authenticate_router_sign_in(token)
    assert context is not None
    assert context.sign_in_id == issued.sign_in_id
    assert context.sign_in_method == "google"


def test_postgres_database_from_before_the_photo_address_gets_the_column(postgres_repo, open_repo):
    user = postgres_repo.upsert_google_user("student@example.com", "Student")
    with postgres_repo._connect() as conn:
        conn.execute("ALTER TABLE users DROP COLUMN picture_url")

    reopened = open_repo()
    assert reopened.get_user(user["id"])["name"] == "Student"
    assert reopened.own_picture_url(user["id"]) is None
    reopened.upsert_google_user("student@example.com", "Student", picture_url="https://photos.example.com/a.png")

    # The startup migration runs on every start; the next start must keep the address.
    again = open_repo()
    assert again.own_picture_url(user["id"]) == "https://photos.example.com/a.png"


def test_postgres_a_google_login_keeps_the_photo_address_and_no_user_row_shows_it(postgres_repo):
    address = "https://photos.example.com/a.png"
    user = postgres_repo.upsert_google_user("student@example.com", "Student", picture_url=address)
    postgres_repo.upsert_google_user("student@example.com", "Student")

    assert postgres_repo.own_picture_url(user["id"]) == address
    rows = [user, postgres_repo.get_user(user["id"]), postgres_repo.get_user_by_email("student@example.com")]
    rows += [postgres_repo.update_user(user["id"], status="active"), *postgres_repo.list_users()]
    assert all("picture_url" not in row for row in rows)


def test_postgres_a_nickname_student_redeems_only_a_sitting_of_the_own_class(postgres_repo):
    repo = postgres_repo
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


def test_postgres_live_calls_count_per_user_and_month_and_keep_their_seconds_after_a_delete(postgres_repo):
    repo = postgres_repo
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


def test_postgres_class_usage_has_the_cost_of_voice_conversations(postgres_repo):
    repo = postgres_repo
    teacher, student_id, klass, context = _usage_world(repo)
    second = repo.create_class_session(klass["id"], teacher["id"], "第二堂")["id"]

    def usage() -> tuple[dict | None, dict[int, dict | None]]:
        row = next(r for r in repo.class_usage(klass["id"]) if r["user_id"] == student_id)
        return row["voice_conversations"], {s["session_id"]: s["voice_conversations"] for s in row["sessions"]}

    assert usage() == (None, {context.session_id: None, second: None})

    ended = VoiceConversation(
        conversation_id="ended", user_id=student_id, class_id=klass["id"], session_id=context.session_id,
        model="openai@gpt-realtime-2.1", started_at=datetime(2026, 12, 24, 4, tzinfo=UTC),
        conversation_cost_usd=0.25, caption_cost_usd=0.5, incomplete=True,
        ended_at=datetime(2026, 12, 24, 5, tzinfo=UTC), end_reason="client_close",
    )
    repo.finish_voice_conversation(ended, counts_as_request=True)
    repo.save_voice_conversation(
        replace(ended, conversation_id="running", session_id=second, conversation_cost_usd=None, incomplete=False)
    )
    repo.save_voice_conversation(replace(ended, conversation_id="personal", class_id=None, session_id=None))
    first_cost = {"conversations": 1, "known_usd": 0.75, "unknown": 0, "incomplete": 1, "running": 0}
    second_cost = {"conversations": 1, "known_usd": 0.5, "unknown": 1, "incomplete": 0, "running": 1}
    assert usage() == (
        {"conversations": 2, "known_usd": 1.25, "unknown": 1, "incomplete": 1, "running": 1},
        {context.session_id: first_cost, second: second_cost},
    )

    repo.delete_prompt_logs_for_users([student_id])
    assert usage() == (None, {context.session_id: None, second: None})


def test_postgres_realtime_translations_keep_their_usage(postgres_repo, open_repo):
    check_translations_keep_their_usage(open_repo)


def test_postgres_class_usage_has_the_realtime_translations(postgres_repo):
    check_class_usage_has_the_translations(postgres_repo)


def test_postgres_voice_conversations_keep_their_usage(postgres_repo):
    repo = postgres_repo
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


def test_two_calls_at_once_can_both_find_the_router_model_template_missing(postgres_repo, monkeypatch):
    repo = postgres_repo
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")
    with repo._connect() as conn:
        conn.execute("DELETE FROM router_model_templates WHERE user_id = %s", (teacher["id"],))
    # The starter is made between the read and the write, so both calls read before one writes.
    both_read = threading.Barrier(2, timeout=5)
    starter = repo._starter_template_json
    monkeypatch.setattr(repo, "_starter_template_json", lambda: (both_read.wait(), starter())[1])

    with ThreadPoolExecutor(2) as threads:
        loaded = list(threads.map(repo.get_router_model_template, [teacher["id"]] * 2))

    assert loaded == [load_vans_template()] * 2


def _store_document_texts(repo, texts: list) -> tuple[list[int], list[int]]:
    """Write each text as it is, as the document of one sitting and of one Router Model Template."""
    sessions, teachers = [], []
    for index, text in enumerate(texts):
        teacher = repo.upsert_google_user(f"teacher{index}@school.edu", "Teacher")
        klass = repo.create_class(teacher["id"], f"C{index}", None)
        sitting = repo.create_class_session(klass["id"], teacher["id"], "Week 1")
        with repo._connect() as conn:
            conn.execute(
                "UPDATE class_sessions SET session_chat_language_models_json = %s WHERE id = %s", (text, sitting["id"])
            )
            conn.execute("DELETE FROM router_model_templates WHERE user_id = %s", (teacher["id"],))
            # The template column is NOT NULL, so an empty text stands for a missing document.
            conn.execute(
                "INSERT INTO router_model_templates(user_id, document_json, updated_at) VALUES (%s, %s, 'before')",
                (teacher["id"], text or ""),
            )
        sessions.append(sitting["id"])
        teachers.append(teacher["id"])
    return sessions, teachers


def _stored_document_texts(repo) -> tuple[list, list]:
    with repo._connect() as conn:
        sittings = conn.execute(
            "SELECT session_chat_language_models_json AS text FROM class_sessions ORDER BY id"
        ).fetchall()
        templates = conn.execute("SELECT document_json AS text FROM router_model_templates ORDER BY user_id").fetchall()
    return [row["text"] for row in sittings], [row["text"] for row in templates]


def _document_row_versions(repo) -> list:
    """Postgres gives a row a new xmin and ctid on each write, also when the values stay the same."""
    with repo._connect() as conn:
        return conn.execute(
            "SELECT xmin::text AS version, ctid::text AS place FROM class_sessions "
            "UNION ALL SELECT xmin::text, ctid::text FROM router_model_templates ORDER BY 1, 2"
        ).fetchall()


def test_postgres_a_start_moves_the_captions_model_to_its_own_shelf_in_sittings_and_templates(postgres_repo, open_repo):
    [session_id], [teacher_id] = _store_document_texts(postgres_repo, [json.dumps(OLD_DOCUMENT, ensure_ascii=False)])

    reopened = open_repo()

    assert reopened.get_session_chat_language_models(session_id) == MOVED_DOCUMENT
    assert reopened.get_router_model_template(teacher_id) == MOVED_DOCUMENT


def test_postgres_a_second_start_writes_nothing_after_the_move(postgres_repo, open_repo):
    _store_document_texts(postgres_repo, [json.dumps(OLD_DOCUMENT, ensure_ascii=False)])
    open_repo()
    moved = _stored_document_texts(postgres_repo)
    assert json.loads(moved[0][0]) == MOVED_DOCUMENT

    before = _document_row_versions(postgres_repo)
    open_repo()
    assert _document_row_versions(postgres_repo) == before

    assert _stored_document_texts(postgres_repo) == moved


def test_postgres_a_start_writes_nothing_when_the_captions_model_is_not_on_the_file_transcription_shelf(postgres_repo, open_repo):
    texts = [json.dumps(document) for document in NOTHING_TO_MOVE]
    _store_document_texts(postgres_repo, texts)

    before = _document_row_versions(postgres_repo)
    open_repo()
    assert _document_row_versions(postgres_repo) == before

    assert _stored_document_texts(postgres_repo) == (texts, texts)


def test_postgres_a_start_keeps_damaged_documents_and_still_moves_the_others(postgres_repo, open_repo):
    old = json.dumps(OLD_DOCUMENT)
    _store_document_texts(postgres_repo, [old, None, *DAMAGED_TEXTS, old])

    open_repo()

    sittings, templates = _stored_document_texts(postgres_repo)
    assert sittings[1:-1] == [None, *DAMAGED_TEXTS]
    assert templates[1:-1] == ["", *DAMAGED_TEXTS]
    for text in (sittings[0], sittings[-1], templates[0], templates[-1]):
        assert json.loads(text) == MOVED_DOCUMENT


def test_postgres_a_start_moves_a_good_entry_next_to_damaged_parts(postgres_repo, open_repo):
    [session_id], [teacher_id] = _store_document_texts(postgres_repo, [PARTLY_DAMAGED_TEXT])

    reopened = open_repo()

    assert reopened.get_session_chat_language_models(session_id) == PARTLY_DAMAGED_MOVED
    assert reopened.get_router_model_template(teacher_id) == PARTLY_DAMAGED_MOVED


def test_postgres_a_document_with_shelves_is_read_and_a_start_does_not_change_its_text(postgres_repo, open_repo):
    text = json.dumps(SHELVES_DOCUMENT, ensure_ascii=False, indent=1)
    [session_id], [teacher_id] = _store_document_texts(postgres_repo, [text])

    before = _document_row_versions(postgres_repo)
    reopened = open_repo()

    check_repository_reads_shelves(reopened, session_id, teacher_id)
    assert _document_row_versions(postgres_repo) == before
    assert _stored_document_texts(postgres_repo) == ([text], [text])


def test_postgres_an_allowlist_change_takes_a_model_off_the_text_shelf_only(postgres_repo):
    [session_id], _ = _store_document_texts(postgres_repo, [json.dumps(SHELVES_DOCUMENT)])
    check_allowlist_change_keeps_the_other_shelves(postgres_repo, session_id)


def test_postgres_lists_users_with_a_teacher_role_or_a_class(postgres_repo):
    repo = postgres_repo
    users = {
        name: repo.upsert_google_user(f"{name}@gmail.com", name)["id"]
        for name in ("admin", "former", "student", "teacher")
    }
    repo.update_user(users["admin"], roles=["admin", "teacher"])
    repo.update_user(users["teacher"], roles=["teacher"])
    for name in ("第一門", "第二門"):
        repo.create_class(users["former"], name, None)

    listed = repo.list_teachers_and_class_owners()

    assert listed == [
        {"id": users["admin"], "name": "admin", "email": "admin@gmail.com", "owns_class": False},
        {"id": users["former"], "name": "former", "email": "former@gmail.com", "owns_class": True},
        {"id": users["teacher"], "name": "teacher", "email": "teacher@gmail.com", "owns_class": False},
    ]
