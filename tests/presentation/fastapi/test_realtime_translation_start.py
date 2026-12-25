"""A student's program starts a Realtime Translation at /v1/realtime/translations (ADR 0120)."""

from __future__ import annotations

import asyncio
import logging
import re

import pytest
from starlette.websockets import WebSocketDisconnect
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from fakes import FakeRequestLogger
from src.application.use_cases.api_use_case import ApiUseCase
from voice_conversation_fakes import (
    CAPTIONS,
    OPENAI_KEY,
    REALTIME,
    SESSION_CLOSED,
    TRANSLATE,
    TRANSLATE_NEXT,
    TRANSLATE_OPENROUTER,
    VoiceWorld,
    read_failure,
    rejection,
    wait_for,
    wait_for_timer,
)

TRANSLATIONS_URL = "wss://api.openai.com/v1/realtime/translations?model=gpt-realtime-translate"
CHINESE = re.compile(r"[\u4e00-\u9fff]")
APPEND = {"type": "session.input_audio_buffer.append", "audio": "AAAA"}
CLOSE = {"type": "session.close"}
SOUND = {"type": "session.output_audio.delta", "delta": "AAAA", "sample_rate": 24000}
TEXT = {"type": "session.output_transcript.delta", "delta": "Good morning"}


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(translation=(TRANSLATE,), choice="picked")
        yield world


def _assert_ended_normally(ws) -> None:
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_text()
    assert closed.value.code == 1000


# The translation itself.


def test_the_sound_goes_to_openai_and_the_translation_comes_back(world):
    with world.open_translation() as ws:
        ws.send_json(APPEND)
        upstream = world.upstream()
        wait_for(lambda: len(upstream.sent) == 2)
        upstream.emit(SOUND, TEXT)
        assert [ws.receive_json(), ws.receive_json()] == [SOUND, TEXT]
    assert upstream.url == TRANSLATIONS_URL
    assert upstream.headers == {"Authorization": f"Bearer {OPENAI_KEY}"}
    # The settings of the router come first.
    assert upstream.events()[:2] == [
        {
            "type": "session.update",
            "session": {"audio": {"input": {"transcription": None}, "output": {"language": "en"}}},
        },
        APPEND,
    ]


def test_vcr_auto_takes_the_first_openai_model_of_the_shelf(world):
    world.check(translation=(TRANSLATE_OPENROUTER, TRANSLATE_NEXT, TRANSLATE), choice="automatic")
    with world.open_translation("vcr-auto"):
        assert world.upstream().url.endswith("/translations?model=gpt-realtime-translate-next")


def test_a_translation_keeps_its_model_when_the_shelf_changes(world):
    world.check(translation=(TRANSLATE, TRANSLATE_NEXT), choice="automatic")
    with world.open_translation("vcr-auto") as ws:
        upstream = world.upstream()
        world.check(translation=(TRANSLATE_NEXT, TRANSLATE))
        ws.send_json(APPEND)
        wait_for(lambda: upstream.events()[-1] == APPEND)
        upstream.emit(TEXT)
        assert ws.receive_json() == TEXT
    assert world.openai.connects == 1


# Who cannot start one.


def _refused(world, model: str, code: str, *, key: str | None = None) -> str:
    """The message of a refusal. The router did not connect to OpenAI and kept no slot."""
    with world.open_translation(model, key=key) as ws:
        error, closed = read_failure(ws)
    assert (closed.code, closed.reason, error["code"]) == (1008, code, code)
    assert CHINESE.search(error["message"])
    assert world.openai.connects == 0
    assert world.slots_in_use() == 0
    return error["message"]


@pytest.mark.parametrize(("model", "choice"), [(TRANSLATE, "picked"), ("vcr-auto", "automatic")])
def test_an_empty_shelf_gives_no_translation(world, model, choice):
    # The shelves of the other features do not count.
    world.check(realtime=(REALTIME,), captions=(CAPTIONS,), choice=choice)
    assert "即時口譯" in _refused(world, model, "realtime_translation_disabled")


@pytest.mark.parametrize(("model", "choice"), [(TRANSLATE_OPENROUTER, "picked"), ("vcr-auto", "automatic")])
def test_only_an_openai_model_can_translate(world, model, choice):
    world.check(translation=(TRANSLATE_OPENROUTER,), choice=choice)
    assert "OpenAI" in _refused(world, model, "realtime_translation_not_supported")


@pytest.mark.parametrize("model", [TRANSLATE_NEXT, REALTIME, ""])
def test_a_model_that_is_not_on_the_shelf_is_refused(world, model):
    world.check(translation=(TRANSLATE,), realtime=(REALTIME,), choice="picked")
    _refused(world, model, "model_not_allowed")


def test_a_sitting_with_automatic_models_refuses_a_named_model(world):
    world.check(translation=(TRANSLATE,), choice="automatic")
    assert "vcr-auto" in _refused(world, TRANSLATE, "model_not_allowed")


def test_a_personal_key_uses_the_models_of_its_holder(world):
    key = world.personal_key(translation=(TRANSLATE,))
    _refused(world, TRANSLATE_NEXT, "model_not_allowed", key=key)
    for model in (TRANSLATE, "vcr-auto"):
        with world.open_translation(model, key=key):
            assert world.upstream().url == TRANSLATIONS_URL


def test_a_key_with_no_user_gets_no_translation(world, fake_repo):
    world.client = world.client_for(ApiUseCase(world.gateway, fake_repo, FakeRequestLogger()))
    with world.client:
        for model in (TRANSLATE, "vcr-auto"):
            _refused(world, model, "realtime_translation_user_required", key="valid-key")


def test_an_invalid_key_gets_no_translation(world):
    _refused(world, TRANSLATE, "invalid_api_key", key="not-a-key")


def test_a_translation_model_gives_no_conversation(world):
    with world.open(TRANSLATE) as ws:
        error, _closed = read_failure(ws)
    assert error["code"] == "voice_conversation_disabled"


# The slot of the key pool.


@pytest.mark.parametrize(("model", "choice"), [(TRANSLATE, "picked"), ("vcr-auto", "automatic")])
def test_a_translation_holds_one_slot_until_the_program_leaves(world, model, choice):
    world.check(translation=(TRANSLATE,), choice=choice)
    with world.open_translation(model) as ws:
        upstream = world.upstream()
        assert world.slots_in_use() == 1
        ws.close()
        wait_for(lambda: world.slots_in_use() == 0)
    assert upstream.closed
    # An open session at OpenAI must not stay behind.
    assert upstream.events()[-1] == CLOSE


def test_a_cancelled_translation_gives_its_slot_back(world):
    with world.open_translation():
        upstream = world.upstream()
    # The test client cancels the request when the block ends.
    wait_for(lambda: world.slots_in_use() == 0)
    assert upstream.closed
    assert upstream.events()[-1] == CLOSE


def test_a_program_that_leaves_during_the_connect_gives_its_slot_back(world):
    world.openai.connect_gate = asyncio.Event()
    with world.open_translation():
        wait_for(lambda: world.openai.connects == 1)
        assert world.slots_in_use() == 1
    wait_for(lambda: world.slots_in_use() == 0)


def test_a_full_key_pool_refuses_the_translation_of_one_more_person(tmp_path):
    with VoiceWorld(tmp_path, cap=1) as world:
        world.check(translation=(TRANSLATE,), choice="picked")
        with world.open_translation():
            world.upstream()
            with world.open_translation(key=world.personal_key(translation=(TRANSLATE,))) as second:
                error, closed = read_failure(second)
            assert (closed.code, error["code"]) == (1013, "upstream_busy")
            assert world.slots_in_use() == 1


# The program ends the translation.


def test_the_program_gets_the_last_translation_after_its_session_close(world):
    with world.open_translation() as ws:
        upstream = world.upstream()
        upstream.answers_session_close = False
        ws.send_json(CLOSE)
        wait_for(lambda: upstream.events()[-1] == CLOSE)
        upstream.emit(SOUND, TEXT)
        assert [ws.receive_json(), ws.receive_json()] == [SOUND, TEXT]
        assert world.slots_in_use() == 1
        # The router does not wait for OpenAI to close the connection too.
        upstream.emit(SESSION_CLOSED)
        assert ws.receive_json() == SESSION_CLOSED
        _assert_ended_normally(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert upstream.closed
    assert upstream.events().count(CLOSE) == 1


def test_sound_after_the_end_at_openai_does_not_hide_the_normal_end(world):
    closed_by_openai = ConnectionClosedError(Close(1000, ""), None)
    with world.open_translation() as ws:
        upstream = world.upstream()
        upstream.answers_session_close = False
        ws.send_json(CLOSE)
        wait_for(lambda: upstream.events()[-1] == CLOSE)
        upstream.send_error = closed_by_openai
        ws.send_json(APPEND)
        upstream.emit(TEXT, SESSION_CLOSED, closed_by_openai)
        assert [ws.receive_json(), ws.receive_json()] == [TEXT, SESSION_CLOSED]
        _assert_ended_normally(ws)


@pytest.mark.parametrize("asked", [True, False])
def test_a_program_that_leaves_keeps_the_slot_for_5_seconds_at_most(world, asked):
    with world.open_translation() as ws:
        upstream = world.upstream()
        upstream.answers_session_close = False
        if asked:
            ws.send_json(CLOSE)
        ws.close()
        wait_for_timer(world, 5)
        wait_for(lambda: upstream.events()[-1] == CLOSE)
        world.clock.advance(4)
        assert world.slots_in_use() == 1
        world.clock.advance(1)
        wait_for(lambda: world.slots_in_use() == 0)
    assert upstream.closed
    assert upstream.events().count(CLOSE) == 1


# OpenAI refuses, or the connection breaks.


@pytest.mark.parametrize(
    ("connect_error", "code", "message", "logged"),
    [
        (
            rejection(401, f'{{"error":{{"message":"Incorrect API key: {OPENAI_KEY}"}}}}'),
            "upstream_error",
            "authentication",
            True,
        ),
        (rejection(429, '{"error":{"message":"quota used up"}}'), "upstream_error", "quota used up", False),
        (OSError("connection refused"), "upstream_unavailable", "unavailable", True),
        (RuntimeError("boom"), "realtime_proxy_error", "Internal server error", True),
    ],
)
def test_the_program_learns_why_the_router_cannot_connect(world, caplog, connect_error, code, message, logged):
    world.openai.connect_error = connect_error
    with caplog.at_level(logging.DEBUG), world.open_translation() as ws:
        error, closed = read_failure(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert closed.reason == error["code"] == code
    assert message in error["message"]
    assert OPENAI_KEY not in error["message"] + caplog.text
    assert sum(record.levelno == logging.ERROR for record in caplog.records) == logged


@pytest.mark.parametrize("asked", [True, False])
@pytest.mark.parametrize(
    ("end", "code", "message"),
    [
        (ConnectionClosedError(Close(4000, "session_expired"), None), "upstream_error", "session_expired"),
        (ConnectionClosedError(None, None), "upstream_unavailable", "lost"),
        (None, "upstream_unavailable", "OpenAI 結束了這次口譯"),
    ],
)
def test_the_program_learns_that_the_connection_to_openai_is_lost(world, end, code, message, asked):
    """Also after `session.close`: without `session.closed`, the last translation can be missing."""
    with world.open_translation() as ws:
        upstream = world.upstream()
        upstream.answers_session_close = False
        if asked:
            ws.send_json(CLOSE)
            wait_for(lambda: upstream.events()[-1] == CLOSE)
        upstream.emit(TEXT, end)
        assert ws.receive_json() == TEXT
        error, closed = read_failure(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert closed.reason == error["code"] == code
    assert message in error["message"]
    assert upstream.closed


def test_the_program_learns_the_reason_when_openai_closes_a_session_that_nobody_ended(world):
    with world.open_translation() as ws:
        world.upstream().emit(SESSION_CLOSED)
        error, _closed = read_failure(ws)
    assert error["code"] == "upstream_unavailable"
    assert "OpenAI 結束了這次口譯" in error["message"]


def test_other_errors_of_openai_reach_the_program_and_the_translation_goes_on(world):
    event = {"type": "error", "error": {"code": "invalid_value", "message": "Bad language"}}
    with world.open_translation() as ws:
        world.upstream().emit(event, TEXT)
        assert [ws.receive_json(), ws.receive_json()] == [event, TEXT]


def test_a_key_error_of_the_router_is_only_for_the_operator(world, caplog):
    with caplog.at_level(logging.DEBUG), world.open_translation() as ws:
        world.upstream().emit(
            {"type": "error", "error": {"code": "invalid_api_key", "message": f"Incorrect API key: {OPENAI_KEY}"}}
        )
        error, closed = read_failure(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert closed.reason == "upstream_error"
    assert "authentication failed" in error["message"]
    assert any(record.levelno == logging.ERROR and "401" in record.getMessage() for record in caplog.records)
    assert OPENAI_KEY not in caplog.text + str(error) + str(closed)
