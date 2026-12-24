"""What the table of the Realtime Translations must do, for SQLite and for Postgres (ADR 0120)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from src.domain.realtime_translation_usage import RealtimeTranslation
from src.infrastructure.repositories.router_repository_base import RouterRepositoryBase

MODEL = "openai@gpt-realtime-translate"
START = datetime(2026, 12, 25, 4, 0, tzinfo=UTC)


def check_translations_keep_their_usage(start_repository: Callable[[], RouterRepositoryBase]) -> None:
    """`start_repository` opens the same database each time, as each start of the router does."""
    start_repository()
    repo = start_repository()
    student = repo.upsert_google_user("student@school.edu", "Student")["id"]

    def translation(translation_id: str, **changes) -> RealtimeTranslation:
        row = RealtimeTranslation(
            translation_id=translation_id, user_id=student, class_id=3, session_id=4, model=MODEL, started_at=START
        )
        return replace(row, **changes)

    def table(name: str) -> list[dict]:
        with repo._connect() as conn:
            return [dict(row) for row in conn.execute(f"SELECT * FROM {name} ORDER BY id").fetchall()]

    def rows() -> dict[str, dict]:
        return {row["translation_id"]: row for row in table("realtime_translations")}

    def token_usage() -> list[tuple]:
        return [
            (row["user_id"], row["class_id"], row["session_id"], row["model"], row["api_endpoint"],
             row["prompt_tokens"], row["completion_tokens"], row["total_tokens"])
            for row in table("token_usage")
        ]

    # Each write holds the whole usage, so a repeated or a lost write changes nothing.
    known = translation("known", sound_seconds=90.5, cost_usd=0.05)
    repo.save_realtime_translation(translation("known", cost_usd=0.0))
    repo.save_realtime_translation(known)
    repo.save_realtime_translation(known)
    assert token_usage() == []
    ended = replace(known, sound_seconds=120.0, cost_usd=0.068, ended_at=START + timedelta(minutes=2), end_reason="client_close")
    repo.finish_realtime_translation(ended)
    repo.finish_realtime_translation(replace(ended, sound_seconds=1.0, end_reason="other"))
    repo.save_realtime_translation(translation("known"))
    row = rows()["known"]
    assert (row["user_id"], row["class_id"], row["session_id"], row["model"]) == (student, 3, 4, MODEL)
    assert (row["sound_seconds"], row["cost_usd"], row["end_reason"]) == (120.0, 0.068, "client_close")
    assert datetime.fromisoformat(row["started_at"]) == START
    assert datetime.fromisoformat(row["ended_at"]) == START + timedelta(minutes=2)
    counted = (student, 3, 4, MODEL, "/v1/realtime/translations", 0, 0, 0)
    assert token_usage() == [counted]

    # Unknown is not 0. The first write of a translation can be its last.
    personal = translation("unknown", class_id=None, session_id=None, sound_seconds=3.0)
    repo.finish_realtime_translation(replace(personal, ended_at=START, end_reason="upstream_error"))
    assert rows()["unknown"]["cost_usd"] is None
    assert token_usage() == [counted, (student, None, None, MODEL, "/v1/realtime/translations", 0, 0, 0)]

    # An admin deletes the records of the person, also while a translation goes on. The usage stays.
    running = translation("running", sound_seconds=15.0, cost_usd=0.0085)
    repo.save_realtime_translation(running)
    repo.delete_prompt_logs_for_users([student])
    assert {row["user_id"] for row in rows().values()} == {None}
    assert (rows()["known"]["sound_seconds"], rows()["known"]["cost_usd"]) == (120.0, 0.068)
    repo.save_realtime_translation(replace(running, sound_seconds=30.0, cost_usd=0.017))
    assert (rows()["running"]["user_id"], rows()["running"]["sound_seconds"]) == (None, 30.0)

    # The next start of the router ends the rows that a stop left open, once.
    repo.save_realtime_translation(translation("mine", sound_seconds=60.0, cost_usd=0.034))
    restart = START + timedelta(hours=1)
    repo = start_repository()
    assert repo.end_interrupted_realtime_translations(restart) == 2
    assert repo.end_interrupted_realtime_translations(restart) == 0
    mine = rows()["mine"]
    assert (mine["end_reason"], mine["sound_seconds"], mine["cost_usd"]) == ("router_restarted", 60.0, 0.034)
    assert datetime.fromisoformat(mine["ended_at"]) == restart
    assert rows()["running"]["sound_seconds"] == 30.0
    assert rows()["known"]["end_reason"] == "client_close"
    # Only "mine" adds a record. A row that lost its person cannot have one.
    assert token_usage() == [counted]


def check_class_usage_has_the_translations(repo: RouterRepositoryBase) -> None:
    teacher = repo.upsert_google_user("teacher@school.edu", "Teacher")["id"]
    repo.update_user(teacher, roles=["teacher"])
    student = repo.upsert_google_user("student@school.edu", "Student")["id"]
    klass = repo.create_class(teacher, "AI 素養", None)["id"]
    sitting = repo.create_class_session(klass, teacher, "第一堂")
    first, second = sitting["id"], repo.create_class_session(klass, teacher, "第二堂")["id"]
    repo.redeem_invite(sitting["invite_code"], student)

    def usage() -> tuple[dict | None, dict[int, dict | None]]:
        [row] = repo.class_usage(teacher, klass)
        return row["realtime_translations"], {s["session_id"]: s["realtime_translations"] for s in row["sessions"]}

    assert usage() == (None, {first: None, second: None})

    known = RealtimeTranslation(
        translation_id="known", user_id=student, class_id=klass, session_id=first, model=MODEL, started_at=START,
        sound_seconds=90.0, cost_usd=0.5, ended_at=START + timedelta(minutes=2), end_reason="client_close",
    )
    repo.finish_realtime_translation(known)
    repo.finish_realtime_translation(replace(known, translation_id="again", sound_seconds=30.0, cost_usd=0.25))
    repo.save_realtime_translation(
        replace(known, translation_id="running", session_id=second, sound_seconds=15.0, cost_usd=None)
    )
    repo.save_realtime_translation(replace(known, translation_id="personal", class_id=None, session_id=None))
    assert usage() == (
        {"translations": 3, "sound_seconds": 135.0, "known_usd": 0.75, "unknown": 1, "running": 1},
        {
            first: {"translations": 2, "sound_seconds": 120.0, "known_usd": 0.75, "unknown": 0, "running": 0},
            second: {"translations": 1, "sound_seconds": 15.0, "known_usd": 0.0, "unknown": 1, "running": 1},
        },
    )

    repo.delete_prompt_logs_for_users([student])
    assert usage() == (None, {first: None, second: None})
