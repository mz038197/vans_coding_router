"""One Realtime Translation is one Prompt Log: the translated text, the original words if on, and no sound (ADR 0120)."""

from __future__ import annotations

import base64
import json
import logging

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from src.domain.log_resource_type import endpoints_of_resource_type
from voice_conversation_fakes import OPENAI_KEY, TRANSLATE, TRANSLATE_OPENROUTER, VoiceWorld, wait_for

NOT_ON = "（語音，沒有開原文）"
SOUND = base64.b64encode(b"the sound of a person" * 20).decode()
WHISPER = {"model": "gpt-realtime-whisper"}


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(translation=(TRANSLATE,), choice="picked")
        yield world


# Events of OpenAI.


def translated(delta: object) -> dict:
    return {"type": "session.output_transcript.delta", "delta": delta}


def original(delta: object) -> dict:
    return {"type": "session.input_transcript.delta", "delta": delta}


def updated(transcription: dict | None) -> dict:
    session = {"id": "s1", "type": "translation", "audio": {"input": {"transcription": transcription}}}
    return {"type": "session.updated", "session": session}


ON, OFF = updated(WHISPER), updated(None)


def hold(world, *events: dict, model: str = TRANSLATE, key: str | None = None) -> None:
    """One translation with these events, which the program then leaves."""
    with world.open_translation(model, key=key) as ws:
        world.upstream().emit(*events)
        for event in events:
            assert ws.receive_json() == event
        ws.close()
        wait_for(lambda: world.slots_in_use() == 0)


def turns(world) -> list[tuple[str, str]]:
    return world.logged_turns("translation")


# What the log holds.


def test_a_translation_is_one_log_with_the_translated_text(world):
    hold(world, OFF, translated("Good "), translated("morning"), translated(", everyone."))
    assert turns(world) == [("user", NOT_ON), ("assistant", "Good morning, everyone.")]
    [log] = world.prompt_logs("translation")
    assert log["api_endpoint"] == "/v1/realtime/translations"
    assert (log["model"], log["status"], log["user_id"]) == (TRANSLATE, "ok", world.student["id"])
    assert (log["message_preview"], log["response_preview"]) == (NOT_ON, "Good morning, everyone.")
    assert world.prompt_logs("voice") == world.prompt_logs("caption") == []


def test_the_model_of_the_log_is_the_one_that_translated(world):
    world.check(translation=(TRANSLATE_OPENROUTER, TRANSLATE), choice="automatic")
    hold(world, translated("Hi"), model="vcr-auto")
    assert [log["model"] for log in world.prompt_logs("translation")] == [TRANSLATE]


def test_the_original_words_are_in_the_log_when_they_are_on(world):
    hold(world, OFF, ON, original("大家"), translated("Good "), original("早安"), translated("morning"))
    assert turns(world) == [("user", "大家早安"), ("assistant", "Good morning")]


def test_original_words_that_are_on_but_empty_get_no_stand_in(world):
    """The stand-in would say that they were off."""
    hold(world, OFF, ON, translated("Good morning"))
    assert turns(world) == [("assistant", "Good morning")]


def test_the_stand_in_takes_the_place_of_the_part_without_original_words(world):
    hold(
        world,
        OFF,
        translated("One. "),
        ON,
        original("二"),
        translated("Two. "),
        # Another setting, such as the language, changes nothing here.
        ON,
        original("三"),
        OFF,
        # The last words that OpenAI heard before the change can come after it.
        original("。"),
        translated("Three. "),
        translated("Four."),
    )
    assert turns(world) == [("user", f"{NOT_ON}\n二三。\n{NOT_ON}"), ("assistant", "One. Two. Three. Four.")]


def test_original_words_that_go_off_before_the_end_leave_no_empty_stand_in(world):
    hold(world, ON, original("你好"), translated("Hello"), OFF)
    assert turns(world) == [("user", "你好"), ("assistant", "Hello")]


def test_original_words_that_openai_did_not_turn_on_get_the_stand_in(world):
    """OpenAI refused the whole update because of its language."""
    with world.open_translation() as ws:
        upstream = world.upstream()
        audio = {"input": {"transcription": WHISPER}, "output": {"language": "xx"}}
        ws.send_json({"type": "session.update", "session": {"audio": audio}})
        wait_for(lambda: len(upstream.sent) == 2)
        upstream.emit({"type": "error", "error": {"code": "invalid_value"}}, translated("Hello"))
        ws.receive_json()
        ws.receive_json()
        ws.close()
        wait_for(lambda: world.slots_in_use() == 0)
    assert turns(world) == [("user", NOT_ON), ("assistant", "Hello")]


def test_a_translation_without_text_is_a_log_too(world):
    hold(world)
    assert turns(world) == [("user", NOT_ON)]


# Who gets a log.


def test_a_sitting_with_prompt_logging_off_stores_nothing(world):
    world.repo.update_class_session(world.klass["id"], world.session["id"], prompt_logging_enabled=False)
    hold(world, ON, original("秘密的話"), translated("a secret"))
    assert world.prompt_logs("translation") == []
    assert "秘密的話" not in str(world.api.logger.entries)
    assert "a secret" not in str(world.api.logger.entries)


def test_a_personal_key_always_gets_a_log_that_only_its_holder_reads(world):
    hold(world, translated("Hello"), key=world.personal_key(translation=(TRANSLATE,)))
    [log] = world.repo.list_personal_prompt_logs(
        world.teacher["id"], api_endpoints=endpoints_of_resource_type("translation")
    )
    assert (log["model"], log["response_preview"]) == (TRANSLATE, "Hello")
    assert world.prompt_logs("translation") == []
    assert world.repo.get_personal_prompt_log(world.student["id"], log["id"]) is None


# However the translation ends.


@pytest.mark.parametrize(
    "end", [ConnectionClosedError(Close(4000, "session_expired"), None), ConnectionClosedError(None, None), None]
)
def test_a_translation_that_breaks_keeps_its_text(world, end):
    with world.open_translation() as ws:
        world.upstream().emit(ON, original("說到一"), translated("Half a sen"), end)
        for _ in range(3):
            ws.receive_json()
        assert ws.receive_json()["type"] == "error"
        wait_for(lambda: world.slots_in_use() == 0)
    assert turns(world) == [("user", "說到一"), ("assistant", "Half a sen")]


def test_a_cancelled_request_keeps_its_text(world):
    with world.open_translation() as ws:
        world.upstream().emit(translated("Hello"))
        ws.receive_json()
    # The test client cancels the request when the block ends.
    wait_for(lambda: world.slots_in_use() == 0)
    assert turns(world) == [("user", NOT_ON), ("assistant", "Hello")]


def test_the_text_that_comes_after_the_session_close_is_in_the_log(world):
    with world.open_translation() as ws:
        upstream = world.upstream()
        upstream.answers_session_close = False
        ws.close()
        wait_for(lambda: upstream.events()[-1] == {"type": "session.close"})
        upstream.emit(translated("The last words"), {"type": "session.closed"})
        wait_for(lambda: world.slots_in_use() == 0)
    assert turns(world) == [("user", NOT_ON), ("assistant", "The last words")]


def test_a_translation_that_never_started_has_no_log(world):
    world.openai.connect_error = OSError("connection refused")
    with world.open_translation() as ws:
        ws.receive_json()
        wait_for(lambda: world.slots_in_use() == 0)
    assert world.prompt_logs("translation") == []


def test_a_translation_that_openai_refuses_after_the_connect_has_no_log(world):
    world.openai.greets = False
    with world.open_translation() as ws:
        world.upstream().emit({"type": "error", "error": {"code": "model_not_found"}}, None)
        ws.receive_json()
        ws.receive_json()
        wait_for(lambda: world.slots_in_use() == 0)
    assert world.prompt_logs("translation") == []


def test_a_log_that_cannot_be_written_changes_nothing_for_the_student(world, monkeypatch):
    def broken(**_kwargs):
        raise RuntimeError("database is down")

    monkeypatch.setattr(world.repo, "log_prompt", broken)
    with world.open_translation() as ws:
        world.upstream().emit(translated("Hello"), None)
        ws.receive_json()
        assert ws.receive_json()["error"]["code"] == "upstream_unavailable"
        wait_for(lambda: world.slots_in_use() == 0)


def test_events_of_a_strange_shape_do_not_end_the_translation(world):
    hold(
        world,
        translated(5),
        translated(None),
        original(["x"]),
        {"type": "session.output_transcript.delta"},
        {"type": "session.updated", "session": "text"},
        {"type": "session.updated", "session": {"audio": {"input": 3}}},
        {"type": ["x"]},
        translated("half \ud800 emoji"),
    )
    assert turns(world) == [("user", NOT_ON), ("assistant", "half ? emoji")]


# No sound and no key.


def test_no_sound_and_no_key_in_the_log(world, caplog):
    append = {"type": "session.input_audio_buffer.append", "audio": SOUND}
    with caplog.at_level(logging.DEBUG), world.open_translation() as ws:
        upstream = world.upstream()
        ws.send_text(json.dumps(append))
        wait_for(lambda: len(upstream.sent) == 2)
        upstream.emit({"type": "session.output_audio.delta", "delta": SOUND}, translated("Hello"))
        ws.receive_json()
        ws.receive_json()
        ws.close()
        wait_for(lambda: world.slots_in_use() == 0)
    assert turns(world) == [("user", NOT_ON), ("assistant", "Hello")]
    everything = str(world.rows("prompt_logs")) + caplog.text + str(world.api.logger.entries)
    assert SOUND[:40] not in everything
    assert OPENAI_KEY not in everything
