"""A program that takes its translation slowly, or not at all (ADR 0120).

The rules are those of a Voice Conversation: `test_voice_conversation_slow_program.py` has the whole table.
"""

from __future__ import annotations

import pytest
from starlette.websockets import WebSocketDisconnect
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from src.infrastructure.gateways import program_outbox
from src.infrastructure.gateways.program_outbox import ProgramOutbox
from voice_conversation_fakes import (
    SESSION_CLOSED,
    TRANSLATE,
    VoiceWorld,
    read_failure,
    stop_reading,
    wait_for,
    wait_for_timer,
)

FIRST = {"type": "session.updated"}
SOUND = {"type": "session.output_audio.delta", "delta": "A" * 1000}
TEXT = {"type": "session.output_transcript.delta", "delta": "Good morning"}
CLOSE = {"type": "session.close"}
TOO_SLOW = "realtime_translation_too_slow"


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(translation=(TRANSLATE,), choice="picked")
        yield world
    assert ProgramOutbox.waiting_for_all == 0


def _fill(monkeypatch, *, all_programs: bool = False) -> None:
    """A few events of `SOUND` are now too much."""
    if all_programs:
        monkeypatch.setattr(program_outbox, "MOST_FOR_ALL_PROGRAMS", 5000)
        monkeypatch.setattr(program_outbox, "ALWAYS_FOR_ONE_PROGRAM", 1000)
    else:
        monkeypatch.setattr(program_outbox, "MOST_FOR_ONE_PROGRAM", 5000)


def _assert_gets_the_text_and_the_reason(world, ws, code: str) -> None:
    """The sound that the router still had is gone."""
    wait_for_timer(world, 1, 120)
    world.clock.advance(1)
    wait_for(lambda: ProgramOutbox.waiting_for_all < len(SOUND["delta"]))
    world.program.hangs = False
    assert ws.receive_json() == FIRST
    assert ws.receive_json() == TEXT
    assert read_failure(ws)[0]["code"] == code


def test_a_program_that_is_behind_loses_nothing(world):
    with world.open_translation() as ws:
        upstream = world.upstream()
        stop_reading(world, upstream, FIRST)
        upstream.emit(*[SOUND] * 10, TEXT, *[SOUND] * 10)
        world.program.hangs = False
        assert [ws.receive_json() for _ in range(22)] == [FIRST, *[SOUND] * 10, TEXT, *[SOUND] * 10]


@pytest.mark.parametrize("all_programs", [False, True])
def test_a_program_that_is_too_far_behind_loses_its_translation(world, monkeypatch, all_programs):
    _fill(monkeypatch, all_programs=all_programs)
    with world.open_translation() as ws:
        upstream = world.upstream()
        stop_reading(world, upstream, FIRST)
        upstream.emit(TEXT, *[SOUND] * 10)
        # The session at OpenAI and the slot do not wait for the program.
        wait_for(lambda: upstream.closed and world.slots_in_use() == 0)
        assert upstream.events()[-1] == CLOSE
        assert world.program.hangs
        assert world.ended_rows(table="realtime_translations")[0]["end_reason"] == TOO_SLOW
        _assert_gets_the_text_and_the_reason(world, ws, TOO_SLOW)


def test_openai_gets_5_seconds_for_the_end_of_a_translation_that_was_too_slow(world, monkeypatch):
    _fill(monkeypatch)
    with world.open_translation() as ws:
        upstream = world.upstream()
        upstream.answers_session_close = False
        stop_reading(world, upstream, FIRST)
        upstream.emit(TEXT, *[SOUND] * 10)
        wait_for_timer(world, 1, 5, 120)
        wait_for(lambda: upstream.events()[-1] == CLOSE)
        assert world.slots_in_use() == 1
        world.clock.advance(5)
        wait_for(lambda: upstream.closed and world.slots_in_use() == 0)
        world.program.hangs = False
        assert [ws.receive_json(), ws.receive_json()] == [FIRST, TEXT]
        assert read_failure(ws)[0]["code"] == TOO_SLOW


def test_a_slow_program_does_not_hold_up_the_translation_of_another_person(world, monkeypatch):
    _fill(monkeypatch)
    classmate = world.repo.upsert_google_user("classmate@school.edu", "Classmate")
    world.program.only_the_first_hangs = True
    with world.open_translation() as slow, world.open_translation(key=world.redeem(classmate["id"])) as other:
        wait_for(lambda: len(world.openai.sockets) == 2 and all(socket.sent for socket in world.openai.sockets))
        upstream, upstream_of_other = world.openai.sockets
        stop_reading(world, upstream, FIRST)
        upstream.emit(TEXT, SOUND)
        upstream_of_other.emit(SOUND)
        assert other.receive_json() == SOUND
        upstream.emit(*[SOUND] * 10)
        wait_for(lambda: upstream.closed)
        upstream_of_other.emit(TEXT)
        assert other.receive_json() == TEXT
        assert world.slots_in_use() == 1
        _assert_gets_the_text_and_the_reason(world, slow, TOO_SLOW)


def test_openai_leaves_a_slow_program(world):
    with world.open_translation() as ws:
        upstream = world.upstream()
        stop_reading(world, upstream, FIRST)
        upstream.emit(SOUND, TEXT, SOUND, ConnectionClosedError(Close(4000, "session_expired"), None))
        wait_for(lambda: upstream.closed and world.slots_in_use() == 0)
        _assert_gets_the_text_and_the_reason(world, ws, "upstream_error")


# The program sends `session.close` and still takes its last translation slowly.


def _close_while_the_program_is_behind(world, ws, *events: dict):
    upstream = world.upstream()
    upstream.answers_session_close = False
    stop_reading(world, upstream, FIRST)
    ws.send_json(CLOSE)
    wait_for(lambda: upstream.events()[-1] == CLOSE)
    # In one go: the end arrives while the last sound is still in the router.
    upstream.emit(*events, SESSION_CLOSED)
    wait_for(lambda: upstream.closed and world.slots_in_use() == 0)


def test_a_slow_program_gets_the_last_sound_after_its_session_close(world):
    with world.open_translation() as ws:
        _close_while_the_program_is_behind(world, ws, SOUND, TEXT, SOUND)
        wait_for_timer(world, 120)
        world.clock.advance(119)
        world.program.hangs = False
        assert [ws.receive_json() for _ in range(5)] == [FIRST, SOUND, TEXT, SOUND, SESSION_CLOSED]
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
        assert closed.value.code == 1000


def test_the_router_drops_a_program_that_never_takes_its_last_sound(world):
    with world.open_translation() as ws:
        _close_while_the_program_is_behind(world, ws, SOUND)
        wait_for_timer(world, 120)
        world.clock.advance(120)
        wait_for(lambda: world.program.waiting == [{"type": "websocket.close", "code": 1011, "close_timeout": 0}])
        wait_for_timer(world, 5)
        world.clock.advance(5)
        wait_for(lambda: ProgramOutbox.waiting_for_all == 0 and world.clock.waits() == [])


def test_a_last_translation_that_is_too_much_is_not_a_normal_end(world, monkeypatch):
    _fill(monkeypatch)
    with world.open_translation() as ws:
        _close_while_the_program_is_behind(world, ws, TEXT, *[SOUND] * 10)
        world.program.hangs = False
        assert [ws.receive_json() for _ in range(3)] == [FIRST, TEXT, SESSION_CLOSED]
        assert read_failure(ws)[0]["code"] == TOO_SLOW
