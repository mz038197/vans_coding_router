"""The Realtime Translations in the usage of a Class: translations in, the teacher's usage endpoint out."""

import base64
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from class_usage import by_sitting, get_usage, members
from src.domain.realtime_translation_usage import RealtimeTranslation
from src.domain.voice_conversation_usage import VoiceConversation
from voice_conversation_fakes import REALTIME, TRANSLATE, TRANSLATE_NEXT, VoiceWorld

FEATURE = "realtime_translations"
START = datetime(2026, 12, 25, 4, 0, tzinfo=UTC)
# 24 kHz, one channel, 16 bits.
ONE_SECOND = base64.b64encode(b"\x00" * 48_000).decode()


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(translation=(TRANSLATE, TRANSLATE_NEXT), choice="picked")
        yield world


def translate(world: VoiceWorld, model: str = TRANSLATE, *, key: str | None = None, ended: int) -> None:
    """One translation of 3 seconds of silence. `ended`: how many translations have ended after it."""
    with world.open_translation(model, key=key) as ws:
        world.upstream()
        for _ in range(3):
            ws.send_json({"type": "session.input_audio_buffer.append", "audio": ONE_SECOND})
        ws.send_json({"type": "session.close"})
        assert ws.receive_json()["type"] == "session.closed"
    world.ended_rows(ended, table=FEATURE)


def store(world: VoiceWorld, name: str, *, ended: bool = True, **changes) -> None:
    row = RealtimeTranslation(
        translation_id=name,
        user_id=world.student["id"],
        class_id=world.klass["id"],
        session_id=world.session["id"],
        model=TRANSLATE,
        started_at=START,
    )
    row = replace(row, **changes)
    if ended:
        world.repo.finish_realtime_translation(replace(row, ended_at=START, end_reason="client_close"))
    else:
        world.repo.save_realtime_translation(row)


def usage(translations: int, sound_seconds, known_usd, *, unknown: int = 0, running: int = 0) -> dict:
    return {
        "translations": translations,
        "sound_seconds": sound_seconds,
        "known_usd": known_usd,
        "unknown": unknown,
        "running": running,
    }


def test_a_student_who_only_translates_is_in_the_usage_with_the_length_and_the_cost(world):
    translate(world, ended=1)

    student = members(world)[world.student["id"]]
    assert student[FEATURE] == usage(1, 3, pytest.approx(0.0017))
    assert by_sitting(student, FEATURE) == {world.session["id"]: usage(1, 3, pytest.approx(0.0017))}
    assert (student["total_tokens"], student["request_count"]) == (0, 1)


def test_a_translation_without_a_price_is_unknown_and_keeps_its_length(world):
    translate(world, TRANSLATE_NEXT, ended=1)
    assert members(world)[world.student["id"]][FEATURE] == usage(1, 3, 0, unknown=1)

    store(world, "known", sound_seconds=60.0, cost_usd=0.034)
    assert members(world)[world.student["id"]][FEATURE] == usage(2, 63, pytest.approx(0.034), unknown=1)


def test_the_usage_of_each_sitting_and_of_the_whole_class(world):
    first = world.session["id"]
    second = world.repo.create_class_session(world.klass["id"], world.teacher["id"], "第二堂")["id"]
    other_class = world.repo.create_class(world.teacher["id"], "另一門課", None)["id"]
    other_sitting = world.repo.create_class_session(other_class, world.teacher["id"], "第一堂")["id"]
    store(world, "a", sound_seconds=60.0, cost_usd=0.25)
    store(world, "b", sound_seconds=30.0, cost_usd=0.5)
    store(world, "c", sound_seconds=120.0, cost_usd=1.0, session_id=second)
    store(world, "elsewhere", sound_seconds=600.0, cost_usd=8.0, class_id=other_class, session_id=other_sitting)

    student = members(world)[world.student["id"]]
    assert student[FEATURE] == usage(3, 210, 1.75)
    assert by_sitting(student, FEATURE) == {first: usage(2, 90, 0.75), second: usage(1, 120, 1.0)}


def test_a_translation_that_runs_now_is_marked_and_has_its_usage_up_to_now(world):
    store(world, "ended", sound_seconds=60.0, cost_usd=0.5)
    store(world, "running", sound_seconds=15.0, cost_usd=0.25, ended=False)

    assert members(world)[world.student["id"]][FEATURE] == usage(2, 75, 0.75, running=1)


def test_each_student_has_only_their_own_usage(world):
    other = world.repo.upsert_google_user("other@school.edu", "Other")
    world.redeem(other["id"])
    store(world, "a", sound_seconds=60.0, cost_usd=0.5)

    found = members(world)
    assert found[world.student["id"]][FEATURE] == usage(1, 60, 0.5)
    assert found[other["id"]][FEATURE] is None
    assert by_sitting(found[other["id"]], FEATURE) == {world.session["id"]: None}


def test_a_personal_api_key_translation_is_not_in_the_usage_of_the_class(world):
    world.redeem(world.teacher["id"])
    translate(world, key=world.personal_key(translation=(TRANSLATE,)), ended=1)

    found = members(world)
    assert set(found) == {world.student["id"], world.teacher["id"]}
    assert [item[FEATURE] for item in found.values()] == [None, None]


def test_translations_and_voice_conversations_stay_apart(world):
    store(world, "translation", sound_seconds=60.0, cost_usd=0.5)
    world.repo.save_voice_conversation(
        VoiceConversation(
            conversation_id="conversation",
            user_id=world.student["id"],
            class_id=world.klass["id"],
            session_id=world.session["id"],
            model=REALTIME,
            started_at=START,
            conversation_cost_usd=0.25,
        )
    )

    student = members(world)[world.student["id"]]
    conversation = {"conversations": 1, "known_usd": 0.25, "unknown": 0, "incomplete": 0, "running": 1}
    assert (student[FEATURE], student["voice_conversations"]) == (usage(1, 60, 0.5), conversation)


def test_a_translation_that_lost_its_person_does_not_break_the_usage(world):
    store(world, "before", sound_seconds=60.0, cost_usd=0.5)
    world.repo.delete_prompt_logs_for_users([world.student["id"]])
    assert members(world)[world.student["id"]][FEATURE] is None


def test_another_teacher_cannot_read_the_translations_of_the_class(world):
    store(world, "a", sound_seconds=60.0, cost_usd=0.5)
    other = world.repo.upsert_google_user("other-teacher@school.edu", "Other")
    world.repo.update_user(other["id"], roles=["teacher"])

    response = get_usage(world, other)
    assert response.status_code in (403, 404)
    assert FEATURE not in response.text
