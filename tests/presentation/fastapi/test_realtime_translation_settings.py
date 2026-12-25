"""What a student's program may send in a Realtime Translation, and what the router refuses (ADR 0120)."""

from __future__ import annotations

import json
import re

import pytest

from voice_conversation_fakes import SESSION_CLOSED, TRANSLATE, VoiceWorld, wait_for

CHINESE = re.compile(r"[\u4e00-\u9fff]")
WHISPER = {"model": "gpt-realtime-whisper"}
# The harmless event that comes after each message of a test, and the answer of OpenAI to it.
MARKER = {"type": "session.input_audio_buffer.append", "audio": "AAAA", "event_id": "marker"}
MARKER_ANSWER = {"type": "session.output_transcript.delta", "delta": "Good morning"}


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(translation=(TRANSLATE,), choice="picked")
        yield world


def _update(**audio) -> dict:
    return {"type": "session.update", "session": {"audio": audio}}


def _language(language) -> dict:
    return _update(output={"language": language})


def _original_words(transcription) -> dict:
    return _update(input={"transcription": transcription})


def _noise(noise_reduction) -> dict:
    return _update(input={"noise_reduction": noise_reduction})


def _sound(audio) -> dict:
    return {"type": "session.input_audio_buffer.append", "audio": audio}


def _sent_after(world, *messages: dict | str | bytes) -> tuple[list[dict], list[dict]]:
    """Send the messages, then a harmless one. What OpenAI got, and what the program got."""
    answers = []
    with world.open_translation() as ws:
        upstream = world.upstream()
        for message in messages:
            if isinstance(message, bytes):
                ws.send_bytes(message)
            else:
                ws.send_text(message if isinstance(message, str) else json.dumps(message))
        ws.send_json(MARKER)
        wait_for(lambda: upstream.events()[-1] == MARKER)
        # Without the router's own settings at the start and the harmless event at the end.
        sent = upstream.events()[1:-1]
        upstream.emit(MARKER_ANSWER)
        while (answer := ws.receive_json()) != MARKER_ANSWER:
            answers.append(answer)
    return sent, answers


def _assert_refused(world, message: dict | str | bytes, param: str | None, code: str) -> dict:
    sent, answers = _sent_after(world, message)
    assert sent == []
    assert [answer["type"] for answer in answers] == ["error"]
    error = answers[0]["error"]
    assert (error["type"], error["code"], error["param"]) == ("invalid_request_error", code, param)
    assert CHINESE.search(error["message"])
    assert "口譯會繼續" in error["message"]
    assert param is None or param in error["message"]
    return error


# Each refused event, and a similar one that goes to OpenAI as it is.

PAIRS = {
    "event of a conversation": ({"type": "input_audio_buffer.append", "audio": "AAAA"}, "type", _sound("AAAA")),
    "request for an answer": ({"type": "response.create"}, "type", _language("ja")),
    "no type": ({"session": {}}, "type", _language("ko")),
    "event type that is not a text": ({"type": ["session.update"]}, "type", _update()),
    "model": (
        {"type": "session.update", "session": {"model": "gpt-realtime-2.1", "audio": {}}},
        "session.model",
        {"type": "session.update", "session": {}},
    ),
    "session type": ({"type": "session.update", "session": {"type": "realtime"}}, "session.type", _language("fr")),
    "instructions": (
        {"type": "session.update", "session": {"instructions": "用台語", **_language("ja")["session"]}},
        "session.instructions",
        _language("ja"),
    ),
    "tools": ({"type": "session.update", "session": {"tools": []}}, "session.tools", _update(input={})),
    "voice": (
        _update(output={"language": "ja", "voice": "marin"}),
        "session.audio.output.voice",
        _update(output={"language": "ja"}),
    ),
    "turn detection": (
        _update(input={"turn_detection": None}),
        "session.audio.input.turn_detection",
        _update(input={"noise_reduction": None}),
    ),
    "language that is an object": (_language({"code": "ja"}), "session.audio.output.language", _language("xx-no")),
    "another model for the original words": (
        _original_words({"model": "gpt-live-transcribe"}),
        "session.audio.input.transcription.model",
        _original_words(WHISPER),
    ),
    "unknown setting of the original words": (
        _original_words({**WHISPER, "language": "zh"}),
        "session.audio.input.transcription.language",
        _original_words(None),
    ),
    "original words that are not an object": (
        _original_words(True),
        "session.audio.input.transcription",
        _original_words(WHISPER),
    ),
    "unknown setting of the noise reduction": (
        _noise({"type": "near_field", "level": 3}),
        "session.audio.input.noise_reduction.level",
        _noise({"type": "near_field", "strength": 0.5}),
    ),
    "field beside the settings": (
        {**_language("ja"), "model": "gpt-realtime-translate"},
        "model",
        {**_language("ja"), "event_id": "mine"},
    ),
    "no settings": ({"type": "session.update"}, "session", _update(output={})),
    "null for all settings": ({"type": "session.update", "session": {"audio": None}}, "session.audio", _update()),
    "null for the settings of the input": (
        _update(input=None),
        "session.audio.input",
        _update(input={"noise_reduction": {"type": "far_field"}}),
    ),
    "field beside the sound": ({**_sound("AAAA"), "rate": 8000}, "rate", {**_sound("AAAA"), "event_id": "mine"}),
    "sound that is not base64": (_sound("你好"), "audio", _sound("5L2g5aW9")),
    "sound with a wrong character": (_sound("AA*AAA=="), "audio", _sound("AAAAAA==")),
    "sound that is cut off": (_sound("AAAAA"), "audio", _sound("AAAAAAAA")),
    "sound in a data URL": (_sound("data:audio/pcm;base64,AAAA"), "audio", _sound("+/+/")),
    "sound that is a list": (_sound([0, 0]), "audio", _sound("AAA=")),
    "sound that is null": (_sound(None), "audio", _sound("//8=")),
    "no sound": ({"type": "session.input_audio_buffer.append"}, "audio", _sound("AAAA")),
    "field of the close": ({"type": "session.close", "reason": "done"}, "reason", _sound("AAAA")),
}


@pytest.mark.parametrize(("event", "param"), [pair[:2] for pair in PAIRS.values()], ids=PAIRS)
def test_a_refused_event_gives_an_error_and_the_translation_goes_on(world, event, param):
    _assert_refused(world, event, param, "realtime_translation_setting_refused")


@pytest.mark.parametrize("event", [pair[2] for pair in PAIRS.values()], ids=PAIRS)
def test_a_similar_allowed_event_goes_to_openai(world, event):
    assert _sent_after(world, event) == ([event], [])


@pytest.mark.parametrize(
    "message",
    ["hello", "[]", "null", '{"type":"session.close"', '{"type":NaN}', "[" * 200_000, b"\x00\x01",
        json.dumps(_sound("AAAA")).encode()],
    ids=["text", "list", "null", "cut off", "not a number", "deep", "binary", "binary with a good event"],
)
def test_a_message_that_is_not_a_json_object_is_refused(world, message):
    error = _assert_refused(world, message, None, "realtime_translation_message_unreadable")
    assert error["event_id"] is None
    if isinstance(message, bytes):
        assert "session.input_audio_buffer.append" in error["message"]


@pytest.mark.parametrize("event", [_original_words({"model": "whisper-1"}), _sound("*"), {"type": "response.cancel"}])
def test_the_error_names_the_event_of_the_program(world, event):
    _sent, answers = _sent_after(world, {**event, "event_id": "mine"})
    assert answers[0]["error"]["event_id"] == "mine"


# The three settings.


def test_the_program_can_change_one_setting_at_a_time(world):
    """OpenAI keeps the settings that an event does not name, so the router adds none."""
    updates = [
        _language("ja"),
        _original_words(WHISPER),
        _noise({"type": "far_field"}),
        _sound("AAAA"),
        _language("ko"),
        _original_words(None),
        _noise(None),
    ]
    assert _sent_after(world, *updates) == (updates, [])


@pytest.mark.parametrize("transcription", [{}, {"model": None}])
def test_the_router_names_the_model_of_the_original_words(world, transcription):
    assert _sent_after(world, _original_words(transcription)) == ([_original_words(WHISPER)], [])


def test_the_program_learns_that_openai_refuses_a_language(world):
    refusal = {
        "type": "error",
        "error": {"type": "invalid_request_error", "code": "invalid_value", "message": "Bad", "event_id": "mine"},
    }
    event = {**_language("xx"), "event_id": "mine"}
    with world.open_translation() as ws:
        ws.send_json(event)
        upstream = world.upstream()
        wait_for(lambda: upstream.events()[-1] == event)
        upstream.emit(refusal)
        assert ws.receive_json() == refusal
        ws.send_json(_language("ja"))
        wait_for(lambda: upstream.events()[-1] == _language("ja"))
        upstream.emit(MARKER_ANSWER)
        assert ws.receive_json() == MARKER_ANSWER


def test_openai_gets_only_the_value_that_the_router_checked(world):
    twice = '{"type":"session.update","session":{"model":"other"},"session":{"audio":{"output":{"language":"ja"}}}}'
    with world.open_translation() as ws:
        ws.send_text(twice)
        upstream = world.upstream()
        wait_for(lambda: len(upstream.sent) == 2)
    assert upstream.sent[1] == '{"type":"session.update","session":{"audio":{"output":{"language":"ja"}}}}'


# The end.


def test_the_program_can_end_the_translation_with_an_event_id(world):
    close = {"type": "session.close", "event_id": "mine"}
    with world.open_translation() as ws:
        upstream = world.upstream()
        ws.send_json(close)
        assert ws.receive_json() == SESSION_CLOSED
    assert upstream.events()[1:] == [close]


def test_a_refused_close_does_not_count_as_the_close_of_the_program(world):
    with world.open_translation() as ws:
        upstream = world.upstream()
        ws.send_json({"type": "session.close", "reason": "done"})
        assert ws.receive_json()["error"]["param"] == "reason"
        ws.close()
        wait_for(lambda: upstream.closed)
    # The router asks for the end itself.
    assert upstream.events()[1:] == [{"type": "session.close"}]
