"""A program that takes its data slowly keeps its Voice Conversation (ADR 0118)."""

from __future__ import annotations

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from src.infrastructure.gateways import program_outbox
from voice_conversation_fakes import REALTIME, VoiceWorld, read_failure, response_created, response_done, wait_for

REFUSED = {"type": "session.update", "session": {"prompt": {"id": "p1"}}}
SOUND = {"type": "response.output_audio.delta", "delta": "A" * 1000}


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(realtime=(REALTIME,), choice="picked")
        yield world


def _stop_reading(world, upstream) -> None:
    """The program takes no more data, and the router waits in a send."""
    world.program.hangs = True
    upstream.emit({"type": "session.updated"})
    wait_for(lambda: world.program.waiting_sends == 1)


def test_the_router_sends_one_event_at_a_time_to_the_program(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        ws.send_json(REFUSED)
        ws.send_json({"type": "input_audio_buffer.clear"})
        # The router still passes on what the program sends.
        wait_for(lambda: upstream.events()[-1] == {"type": "input_audio_buffer.clear"})
        upstream.emit(SOUND)
        world.program.hangs = False
        assert ws.receive_json() == {"type": "session.updated"}
        assert ws.receive_json()["error"]["code"] == "voice_conversation_setting_refused"
        assert ws.receive_json() == SOUND
    assert world.program.most_waiting_sends == 1


def test_the_router_reads_openai_also_when_the_program_reads_nothing(world):
    """OpenAI sends an answer faster than real time. The router must still see its usage and answer its pings."""
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(response_created(), SOUND, response_done())
        wait_for(lambda: [row["output_audio_tokens"] for row in world.rows()] == [91])
        world.program.hangs = False
        kinds = [ws.receive_json()["type"] for _ in range(4)]
    assert kinds == ["session.updated", "response.created", "response.output_audio.delta", "response.done"]


def test_a_slow_program_gets_the_last_events_before_the_reason_of_the_end(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        closed = ConnectionClosedError(Close(4000, "session_expired"), None)
        upstream.emit(SOUND, SOUND, closed)
        # The program still speaks, and the router cannot pass that on any more.
        upstream.send_error = closed
        ws.send_json({"type": "input_audio_buffer.clear"})
        world.program.hangs = False
        assert ws.receive_json() == {"type": "session.updated"}
        assert ws.receive_json() == ws.receive_json() == SOUND
        assert read_failure(ws)[0]["code"] == "upstream_error"


@pytest.mark.parametrize("full", ["one program", "all programs"])
def test_a_program_that_is_too_far_behind_loses_its_conversation_and_no_usage(world, monkeypatch, full):
    if full == "one program":
        monkeypatch.setattr(program_outbox, "MOST_FOR_ONE_PROGRAM", 5000)
    else:
        monkeypatch.setattr(program_outbox, "MOST_FOR_ALL_PROGRAMS", 5000)
        monkeypatch.setattr(program_outbox, "ALWAYS_FOR_ONE_PROGRAM", 1000)
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(response_created(), *[SOUND] * 10)
        wait_for(lambda: any(event["type"] == "response.cancel" for event in upstream.events()))
        world.program.hangs = False
        upstream.emit(response_done(status="cancelled"))
        assert read_failure(ws)[0]["code"] == "voice_conversation_too_slow"
        row = world.ended_rows()[0]
    assert (row["end_reason"], row["output_audio_tokens"], row["incomplete"]) == ("voice_conversation_too_slow", 91, 0)
    assert program_outbox.ProgramOutbox.waiting_for_all == 0


def test_one_large_event_is_not_too_much(world, monkeypatch):
    monkeypatch.setattr(program_outbox, "MOST_FOR_ONE_PROGRAM", 500)
    with world.open(REALTIME) as ws:
        world.upstream().emit(SOUND)
        assert ws.receive_json() == SOUND
