"""A student's program starts a Voice Conversation at /v1/realtime (ADR 0118)."""

from __future__ import annotations

import asyncio
import logging
import re

import pytest
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosedError, InvalidStatus
from websockets.frames import Close
from websockets.http11 import Response

from fakes import FakeRequestLogger
from src.application.use_cases.api_use_case import ApiUseCase
from src.domain.log_resource_type import endpoints_of_resource_type
from voice_conversation_fakes import (
    CAPTIONS,
    OPENAI_KEY,
    REALTIME,
    REALTIME_MINI,
    REALTIME_OPENROUTER,
    VoiceWorld,
    read_failure,
    wait_for,
)

CONVERSATION_URL = "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1"
CAPTIONS_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
CHINESE = re.compile(r"[\u4e00-\u9fff]")


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        yield world


# The table of the spec: does the address give a conversation or captions?


@pytest.mark.parametrize(
    ("model", "intent", "realtime", "url"),
    [
        (REALTIME, None, (REALTIME,), CONVERSATION_URL),
        (CAPTIONS, None, (REALTIME,), CAPTIONS_URL),
        (CAPTIONS, "transcription", (REALTIME,), CAPTIONS_URL),
        ("vcr-auto", None, (REALTIME,), CONVERSATION_URL),
        ("vcr-auto", "transcription", (REALTIME,), CAPTIONS_URL),
        ("vcr-auto", "transcription", (), CAPTIONS_URL),
    ],
)
def test_the_address_decides_between_a_conversation_and_captions(world, model, intent, realtime, url):
    world.check(realtime=realtime, captions=(CAPTIONS,), choice="automatic" if model == "vcr-auto" else "picked")
    with world.open(model, intent=intent):
        assert world.upstream().url == url


def test_vcr_auto_without_intent_never_gives_captions(world):
    world.check(realtime=(), captions=(CAPTIONS,), choice="automatic")
    message = _refused(world, "vcr-auto", "voice_conversation_disabled")
    # The program learns how to get what it had before.
    assert "intent=transcription" in message


def test_a_personal_key_gets_no_captions_from_vcr_auto_without_intent(world):
    key = world.personal_key(captions=(CAPTIONS,))
    _refused(world, "vcr-auto", "voice_conversation_disabled", key=key)
    with world.open("vcr-auto", intent="transcription", key=key):
        assert world.upstream().url == CAPTIONS_URL


def test_a_conversation_model_does_not_give_captions(world):
    world.check(realtime=(REALTIME,), captions=(CAPTIONS,), choice="picked")
    with world.open(REALTIME, intent="transcription") as ws:
        error, closed = read_failure(ws)
    assert (closed.code, closed.reason) == (1008, "voice_conversation_no_captions")
    assert CHINESE.search(error["message"])
    assert world.openai.connects == 0


# Who cannot start one.


def _refused(world, model: str, code: str, *, key: str | None = None) -> str:
    """The message of a refusal. The router did not connect to OpenAI and kept no slot."""
    with world.open(model, key=key) as ws:
        error, closed = read_failure(ws)
    assert (closed.code, closed.reason, error["code"]) == (1008, code, code)
    assert CHINESE.search(error["message"])
    assert world.openai.connects == 0
    assert world.slots_in_use() == 0
    return error["message"]


@pytest.mark.parametrize(("model", "choice"), [(REALTIME_OPENROUTER, "picked"), ("vcr-auto", "automatic")])
def test_only_an_openai_model_can_hold_a_conversation(world, model, choice):
    world.check(realtime=(REALTIME_OPENROUTER,), choice=choice)
    assert "OpenAI" in _refused(world, model, "voice_conversation_not_supported")


def test_a_model_that_the_teacher_did_not_check_is_refused(world):
    world.check(realtime=(REALTIME,), captions=(CAPTIONS,), choice="picked")
    _refused(world, REALTIME_MINI, "model_not_allowed")


def test_a_sitting_with_automatic_models_refuses_a_named_model(world):
    world.check(realtime=(REALTIME,), captions=(CAPTIONS,), choice="automatic")
    _refused(world, REALTIME, "model_not_allowed")


def test_a_personal_key_uses_the_models_of_its_holder(world):
    key = world.personal_key(realtime=(REALTIME,), captions=(CAPTIONS,))
    _refused(world, REALTIME_MINI, "model_not_allowed", key=key)
    with world.open(REALTIME, key=key):
        assert world.upstream().url == CONVERSATION_URL


def test_a_key_with_no_user_gets_captions_and_no_conversation(world, fake_repo):
    world.client = world.client_for(ApiUseCase(world.gateway, fake_repo, FakeRequestLogger()))
    with world.client:
        for model in (REALTIME, "vcr-auto"):
            _refused(world, model, "voice_conversation_user_required", key="valid-key")
        for model in (CAPTIONS, "openai@gpt-realtime-whisper"):
            with world.open(model, key="valid-key"):
                assert world.upstream().url == CAPTIONS_URL


# The conversation itself.


def test_the_router_sends_its_limits_before_the_events_of_the_program(world):
    world.check(realtime=(REALTIME,), choice="picked")
    append = '{"type":"input_audio_buffer.append","audio":"AA=="}'
    delta = {"type": "response.output_audio.delta", "delta": "AAAA"}
    with world.open(REALTIME) as ws:
        ws.send_text(append)
        upstream = world.upstream()
        wait_for(lambda: len(upstream.sent) == 2)
        upstream.emit(delta)
        assert ws.receive_json() == delta
    assert upstream.events()[0] == {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "max_output_tokens": 2048,
            "truncation": {
                "type": "retention_ratio",
                "retention_ratio": 0.8,
                "token_limits": {"post_instructions": 8000},
            },
            "audio": {"input": {"transcription": None}},
        },
    }
    assert upstream.sent[1] == append
    assert upstream.headers == {"Authorization": f"Bearer {OPENAI_KEY}"}


def test_a_conversation_is_not_stored_as_a_transcription_or_a_caption(world):
    world.check(realtime=(REALTIME,), choice="picked")
    with world.open(REALTIME) as ws:
        world.upstream()
        ws.close()
        wait_for(lambda: world.slots_in_use() == 0)
    others = endpoints_of_resource_type("transcript") + endpoints_of_resource_type("caption")
    assert world.repo.list_prompt_logs(world.teacher["id"], world.klass["id"], api_endpoints=others) == []


def test_vcr_auto_takes_the_first_openai_model_of_the_shelf(world):
    world.check(realtime=(REALTIME_OPENROUTER, REALTIME_MINI, REALTIME), choice="automatic")
    with world.open("vcr-auto"):
        assert world.upstream().url.endswith("?model=gpt-realtime-2.1-mini")


# The slot of the key pool.


@pytest.mark.parametrize(("model", "choice"), [(REALTIME, "picked"), ("vcr-auto", "automatic")])
def test_a_conversation_holds_one_slot_until_the_program_leaves(world, model, choice):
    world.check(realtime=(REALTIME,), choice=choice)
    with world.open(model) as ws:
        upstream = world.upstream()
        assert world.slots_in_use() == 1
        ws.close()
        wait_for(lambda: world.slots_in_use() == 0)
        assert upstream.closed


def test_a_cancelled_conversation_gives_its_slot_back(world):
    world.check(realtime=(REALTIME,), choice="picked")
    with world.open(REALTIME):
        upstream = world.upstream()
    # The test client cancels the request when the block ends.
    wait_for(lambda: world.slots_in_use() == 0)
    assert upstream.closed


def test_a_program_that_leaves_during_the_connect_gives_its_slot_back(world):
    world.check(realtime=(REALTIME,), choice="picked")
    world.openai.connect_gate = asyncio.Event()
    with world.open(REALTIME):
        wait_for(lambda: world.openai.connects == 1)
        assert world.slots_in_use() == 1
    wait_for(lambda: world.slots_in_use() == 0)


def test_a_full_key_pool_refuses_one_more_conversation(tmp_path):
    with VoiceWorld(tmp_path, cap=1) as world:
        world.check(realtime=(REALTIME,), choice="picked")
        with world.open(REALTIME):
            world.upstream()
            # Another person: a second conversation of the same one takes the place of the first.
            with world.open(REALTIME, key=world.personal_key(realtime=(REALTIME,))) as second:
                error, closed = read_failure(second)
            assert (closed.code, error["code"]) == (1013, "upstream_busy")
            assert world.slots_in_use() == 1


# OpenAI refuses, or the connection breaks.


def _rejection(status: int, body: str) -> InvalidStatus:
    return InvalidStatus(Response(status, "Refused", Headers(), body.encode()))


@pytest.mark.parametrize(
    ("connect_error", "close", "message", "logged"),
    [
        (
            _rejection(401, f'{{"error":{{"message":"Incorrect API key: {OPENAI_KEY}"}}}}'),
            "upstream_error",
            "authentication",
            True,
        ),
        (_rejection(429, '{"error":{"message":"quota used up"}}'), "upstream_error", "quota used up", False),
        (OSError("connection refused"), "upstream_unavailable", "unavailable", True),
        (RuntimeError("boom"), "realtime_proxy_error", "Internal server error", True),
    ],
)
def test_the_program_learns_why_the_router_cannot_connect(
    world, caplog, connect_error, close, message, logged
):
    world.check(realtime=(REALTIME,), choice="picked")
    world.openai.connect_error = connect_error
    with caplog.at_level(logging.DEBUG), world.open(REALTIME) as ws:
        error, closed = read_failure(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert closed.reason == error["code"] == close
    assert message in error["message"]
    assert OPENAI_KEY not in error["message"] + caplog.text
    assert sum(record.levelno == logging.ERROR for record in caplog.records) == logged


@pytest.mark.parametrize(
    ("end", "code", "message"),
    [
        (ConnectionClosedError(Close(4000, "session_expired"), None), "upstream_error", "session_expired"),
        (ConnectionClosedError(None, None), "upstream_unavailable", "lost"),
        (None, "upstream_unavailable", "OpenAI 結束了這次對話"),
    ],
)
def test_the_program_learns_that_openai_ended_the_conversation(world, end, code, message):
    world.check(realtime=(REALTIME,), choice="picked")
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        upstream.emit({"type": "session.created"}, end)
        assert ws.receive_json() == {"type": "session.created"}
        error, closed = read_failure(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert closed.reason == error["code"] == code
    assert message in error["message"]
    assert upstream.closed


def test_events_that_arrive_before_a_failed_send_still_reach_the_program(world):
    world.check(realtime=(REALTIME,), choice="picked")
    closed_by_openai = ConnectionClosedError(Close(4000, "session_expired"), None)
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        upstream.send_error = closed_by_openai
        ws.send_text('{"type":"response.create"}')
        upstream.emit({"type": "response.done"}, closed_by_openai)
        assert ws.receive_json() == {"type": "response.done"}
        error, _closed = read_failure(ws)
    assert "session_expired" in error["message"]


def test_other_errors_of_openai_reach_the_program_and_the_conversation_goes_on(world):
    world.check(realtime=(REALTIME,), choice="picked")
    event = {"type": "error", "error": {"code": "invalid_value", "message": "Bad voice"}}
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        upstream.emit(event, {"type": "session.updated"})
        assert ws.receive_json() == event
        assert ws.receive_json() == {"type": "session.updated"}


def test_a_key_error_of_the_router_is_only_for_the_operator(world, caplog):
    world.check(realtime=(REALTIME,), choice="picked")
    with caplog.at_level(logging.DEBUG), world.open(REALTIME) as ws:
        world.upstream().emit(
            {"type": "error", "error": {"code": "invalid_api_key", "message": f"Incorrect API key: {OPENAI_KEY}"}}
        )
        error, closed = read_failure(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert closed.reason == "upstream_error"
    assert "authentication failed" in error["message"]
    assert any(record.levelno == logging.ERROR and "401" in record.getMessage() for record in caplog.records)
    assert OPENAI_KEY not in caplog.text + str(error) + str(closed)
