"""A program that takes its data slowly, or not at all (ADR 0118). The rows are those of the table in VC-513.

`test_voice_conversation_server.py` has the rows that need a real web server.
"""

from __future__ import annotations

import logging

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from src.domain.voice_conversation_words import VoiceConversationWords
from src.infrastructure.gateways import program_outbox
from src.infrastructure.gateways.program_outbox import ProgramOutbox
from voice_conversation_fakes import (
    CAPTIONS,
    GREETING,
    REALTIME,
    VoiceWorld,
    read_failure,
    response_created,
    response_done,
    wait_for,
)

REFUSED = {"type": "session.update", "session": {"prompt": {"id": "p1"}}}
FIRST = {"type": "session.updated"}
SOUND = {"type": "response.output_audio.delta", "delta": "A" * 1000}
TEXT = {"type": "response.output_audio_transcript.delta", "delta": "你好"}
OPENAI_CLOSES = ConnectionClosedError(Close(4000, "session_expired"), None)


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(realtime=(REALTIME,), captions=(CAPTIONS,), choice="picked")
        yield world
    assert ProgramOutbox.waiting_for_all == 0


def _stop_reading(world, upstream) -> None:
    """The program takes no more data, and the router waits in a send."""
    world.program.hangs = True
    upstream.emit(FIRST)
    wait_for(lambda: world.program.waiting_sends == 1)


def _wait_for_timer(world, *seconds: float) -> None:
    wait_for(lambda: set(seconds) <= set(world.clock.waits()))


def _assert_ended_without_the_program(world, reason: str) -> None:
    """The program still takes nothing, and the slot and the row do not wait for it."""
    assert world.ended_rows()[0]["end_reason"] == reason
    wait_for(lambda: world.slots_in_use() == 0)
    assert world.program.hangs


def _assert_gets_the_text_and_the_reason(world, ws, code: str) -> None:
    """The sound that the router still had is gone. The rest comes in order, and the reason is the last."""
    _wait_for_timer(world, 1, 120)
    world.clock.advance(1)
    wait_for(lambda: ProgramOutbox.waiting_for_all < len(SOUND["delta"]))
    world.program.hangs = False
    assert ws.receive_json() == FIRST
    assert ws.receive_json() == TEXT
    assert read_failure(ws)[0]["code"] == code


# During the conversation.


def test_row_1_a_program_that_is_behind_loses_nothing(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        events = [{**SOUND, "event_id": str(number)} for number in range(20)]
        upstream.emit(*events[:10], TEXT, *events[10:])
        world.program.hangs = False
        assert [ws.receive_json() for _ in range(22)] == [FIRST, *events[:10], TEXT, *events[10:]]
        upstream.emit(TEXT)
        assert ws.receive_json() == TEXT


def test_row_2_a_refused_setting_waits_for_its_turn(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        ws.send_json(REFUSED)
        ws.send_json({"type": "input_audio_buffer.clear"})
        # The router still passes on what the program sends.
        wait_for(lambda: upstream.events()[-1] == {"type": "input_audio_buffer.clear"})
        upstream.emit(SOUND)
        world.program.hangs = False
        assert ws.receive_json() == FIRST
        assert ws.receive_json()["error"]["code"] == "voice_conversation_setting_refused"
        assert ws.receive_json() == SOUND
    assert world.program.most_waiting_sends == 1


def test_row_4_the_usage_does_not_wait_for_the_program(world):
    """OpenAI sends an answer faster than real time. The router must still see its usage and answer its pings."""
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(response_created(), SOUND, response_done())
        wait_for(lambda: [row["output_audio_tokens"] for row in world.rows()] == [91])
        world.program.hangs = False
        kinds = [ws.receive_json()["type"] for _ in range(4)]
    assert kinds == ["session.updated", "response.created", "response.output_audio.delta", "response.done"]


@pytest.mark.parametrize("full", ["row 5: one program", "row 6: all programs"])
def test_a_program_that_is_too_far_behind_loses_its_conversation(world, monkeypatch, full):
    if full == "row 5: one program":
        monkeypatch.setattr(program_outbox, "MOST_FOR_ONE_PROGRAM", 5000)
    else:
        monkeypatch.setattr(program_outbox, "MOST_FOR_ALL_PROGRAMS", 5000)
        monkeypatch.setattr(program_outbox, "ALWAYS_FOR_ONE_PROGRAM", 1000)
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(TEXT, *[SOUND] * 10)
        _assert_ended_without_the_program(world, "voice_conversation_too_slow")
        _assert_gets_the_text_and_the_reason(world, ws, "voice_conversation_too_slow")


def test_row_6_a_program_that_keeps_up_does_not_pay_for_the_slow_ones(world, monkeypatch):
    monkeypatch.setattr(program_outbox, "MOST_FOR_ALL_PROGRAMS", 0)
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(*[SOUND] * 3)
        world.program.hangs = False
        assert [ws.receive_json() for _ in range(4)] == [FIRST, SOUND, SOUND, SOUND]


def test_row_7_one_large_event_is_not_too_much(world, monkeypatch):
    monkeypatch.setattr(program_outbox, "MOST_FOR_ONE_PROGRAM", 500)
    with world.open(REALTIME) as ws:
        world.upstream().emit(SOUND)
        assert ws.receive_json() == SOUND


def test_row_8_nobody_speaks_and_the_program_reads_nothing(world):
    with world.open(REALTIME):
        _stop_reading(world, world.upstream())
        _wait_for_timer(world, 180)
        world.clock.advance(180)
        _assert_ended_without_the_program(world, "voice_conversation_idle")


# At the end.


@pytest.mark.parametrize("ended_by", ["router", "openai"])
def test_row_10_a_program_that_keeps_up_gets_all_events_and_the_reason_at_once(world, ended_by):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _wait_for_timer(world, 900)
        if ended_by == "openai":
            # In one go: the end arrives while the last sound is still in the router.
            upstream.emit(*[SOUND] * 20, TEXT, OPENAI_CLOSES)
            assert [ws.receive_json() for _ in range(21)] == [*[SOUND] * 20, TEXT]
            assert read_failure(ws)[0]["code"] == "upstream_error"
        else:
            upstream.emit(SOUND)
            assert ws.receive_json() == SOUND
            world.clock.advance(900)
            assert read_failure(ws)[0]["code"] == "voice_conversation_time_limit"
        wait_for(lambda: world.clock.waits() == [])


@pytest.mark.parametrize(
    ("seconds", "code"),
    [
        (180, "voice_conversation_idle"),
        (900, "voice_conversation_time_limit"),
        (15, "voice_conversation_class_ended"),
        (0, "voice_conversation_replaced"),
    ],
)
def test_row_11_the_router_ends_the_conversation_of_a_slow_program(world, seconds, code):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _wait_for_timer(world, 180, 900, 15)
        if code == "voice_conversation_time_limit":
            # An open answer keeps the rule of 3 minutes away.
            upstream.emit(response_created())
            ws.receive_json()
            wait_for(lambda: 180 not in world.clock.waits())
        _stop_reading(world, upstream)
        upstream.emit(SOUND, TEXT, SOUND)
        wait_for(lambda: ProgramOutbox.waiting_for_all > 2 * len(SOUND["delta"]))
        if code == "voice_conversation_class_ended":
            world.repo.update_class_session(world.klass["id"], world.session["id"], status="ended")
        if code == "voice_conversation_replaced":
            world.program.only_the_first_hangs = True
            with world.open(REALTIME):
                wait_for(lambda: world.ended_rows()[0]["end_reason"] == code)
                _assert_gets_the_text_and_the_reason(world, ws, code)
            return
        world.clock.advance(seconds)
        if code == "voice_conversation_time_limit":
            wait_for(lambda: upstream.events()[-1]["type"] == "response.cancel")
            upstream.emit(response_done(status="cancelled"))
        _assert_ended_without_the_program(world, code)
        _assert_gets_the_text_and_the_reason(world, ws, code)


def test_row_12_openai_ends_the_conversation_of_a_slow_program(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(SOUND, TEXT, SOUND, OPENAI_CLOSES)
        # The program still speaks, and the router cannot pass that on any more.
        upstream.send_error = OPENAI_CLOSES
        ws.send_json({"type": "input_audio_buffer.clear"})
        _assert_ended_without_the_program(world, "upstream_error")
        _assert_gets_the_text_and_the_reason(world, ws, "upstream_error")


@pytest.mark.parametrize("failure", ["the key of the router", "an error in the router"])
def test_row_13_a_failure_ends_the_conversation_of_a_slow_program(world, monkeypatch, failure):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(SOUND, TEXT, SOUND)
        wait_for(lambda: ProgramOutbox.waiting_for_all > 2 * len(SOUND["delta"]))
        if failure == "the key of the router":
            code = reason = "upstream_error"
            upstream.emit({"type": "error", "error": {"code": "invalid_api_key", "message": "No"}})
        else:
            code, reason = "realtime_proxy_error", "router_error"

            def broken(self, event):
                raise ValueError("a bug")

            monkeypatch.setattr(VoiceConversationWords, "hear", broken)
            upstream.emit(TEXT)
        _assert_ended_without_the_program(world, reason)
        _assert_gets_the_text_and_the_reason(world, ws, code)


def test_row_14_the_last_usage_does_not_wait_for_the_program(world):
    with world.open(REALTIME):
        upstream = world.upstream()
        _wait_for_timer(world, 900)
        _stop_reading(world, upstream)
        upstream.emit(response_created(), SOUND)
        wait_for(lambda: 180 not in world.clock.waits())
        world.clock.advance(900)
        wait_for(lambda: upstream.events()[-1] == {"type": "response.cancel", "response_id": "r1"})
        upstream.emit(response_done(status="cancelled"))
        _assert_ended_without_the_program(world, "voice_conversation_time_limit")
        row = world.rows()[0]
        assert (row["output_audio_tokens"], row["incomplete"]) == (91, 0)


@pytest.mark.parametrize("ended_by", ["row 15: router", "row 16: openai"])
def test_the_router_gives_up_the_reason_after_2_minutes(world, ended_by):
    with world.open(REALTIME):
        upstream = world.upstream()
        _wait_for_timer(world, 180)
        _stop_reading(world, upstream)
        upstream.emit(SOUND, TEXT)
        if ended_by == "row 15: router":
            wait_for(lambda: ProgramOutbox.waiting_for_all > len(SOUND["delta"]))
            world.clock.advance(180)
            _assert_ended_without_the_program(world, "voice_conversation_idle")
        else:
            upstream.emit(OPENAI_CLOSES)
            _assert_ended_without_the_program(world, "upstream_error")
        _wait_for_timer(world, 1, 120)
        world.clock.advance(119)
        _wait_for_timer(world, 1)
        assert world.program.waiting_sends == 1
        world.clock.advance(1)
        # The last send tells the web server to drop the connection. This one does not take it either.
        wait_for(lambda: world.program.waiting == [{"type": "websocket.close", "code": 1011, "close_timeout": 0}])
        _wait_for_timer(world, 5)
        world.clock.advance(5)
        wait_for(lambda: ProgramOutbox.waiting_for_all == 0 and world.clock.waits() == [])


def test_row_17_a_slow_program_leaves_by_itself(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(response_created(), SOUND)
        wait_for(lambda: ProgramOutbox.waiting_for_all > len(SOUND["delta"]))
        ws.close()
        wait_for(lambda: upstream.events()[-1] == {"type": "response.cancel", "response_id": "r1"})
        upstream.emit(response_done(status="cancelled"))
        _assert_ended_without_the_program(world, "client_close")
        row = world.rows()[0]
        assert (row["output_audio_tokens"], row["incomplete"]) == (91, 0)
        assert 120 not in world.clock.waits()


def test_row_18_a_new_conversation_starts_while_the_old_program_still_waits_for_its_reason(world):
    with world.open(REALTIME) as old:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(SOUND, TEXT, OPENAI_CLOSES)
        _assert_ended_without_the_program(world, "upstream_error")
        world.program.only_the_first_hangs = True
        with world.open(REALTIME) as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            world.upstream().emit(TEXT)
            assert new.receive_json() == TEXT
            assert world.slots_in_use() == 1
            _assert_gets_the_text_and_the_reason(world, old, "upstream_error")


# The log of the operator.


def _logged_failures(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith("WS /v1/realtime")]


@pytest.mark.parametrize("program", ["reads", "reads nothing", "leaves"])
@pytest.mark.parametrize(
    ("end", "end_reason", "logged"),
    [
        ({"type": "error", "error": {"code": "invalid_api_key", "message": "No"}}, "upstream_error", 1),
        (ConnectionClosedError(None, None), "upstream_unavailable", 1),
        (ValueError("a bug"), "router_error", 1),
        (OPENAI_CLOSES, "upstream_error", 0),
    ],
)
def test_the_operator_sees_each_failure_one_time(world, caplog, program, end, end_reason, logged):
    with caplog.at_level(logging.ERROR), world.open(REALTIME) as ws:
        upstream = world.upstream()
        if program != "reads":
            _stop_reading(world, upstream)
        upstream.emit(TEXT, end)
        assert world.ended_rows()[0]["end_reason"] == end_reason
        if program == "reads":
            assert ws.receive_json() == TEXT
            read_failure(ws)
        else:
            _wait_for_timer(world, 1, 120)
            # The end is in the log now, and not only after the wait for the program.
            assert len(_logged_failures(caplog)) == logged
            if program == "leaves":
                ws.close()
            else:
                world.clock.advance(120)
                _wait_for_timer(world, 5)
                world.clock.advance(5)
        wait_for(lambda: world.clock.waits() == [])
    assert len(_logged_failures(caplog)) == logged


# Captions use the same 2 minutes.


def test_captions_give_up_the_reason_after_2_minutes_too(world):
    with world.open(CAPTIONS, intent="transcription"):
        upstream = world.upstream()
        world.program.hangs = True
        upstream.emit(OPENAI_CLOSES)
        _wait_for_timer(world, 120)
        assert [message["type"] for message in world.program.waiting] == ["websocket.send"]
        world.clock.advance(120)
        wait_for(lambda: world.program.waiting == [{"type": "websocket.close", "code": 1011, "close_timeout": 0}])


def _caption(number: int) -> dict:
    return {
        "type": "conversation.item.input_audio_transcription.completed",
        "item_id": f"i{number}",
        "transcript": f"第 {number} 句",
    }


def _captions_wait_and_openai_closes(world, upstream) -> None:
    """The program stops first, so the router is in the send of a caption when OpenAI closes."""
    world.program.hangs = True
    upstream.emit(_caption(1))
    wait_for(lambda: world.program.waiting_sends == 1)
    upstream.emit(_caption(2), _caption(3), OPENAI_CLOSES)
    _wait_for_timer(world, 120)


def _assert_captions_ended(world, upstream) -> None:
    """The slot is back, the connection to OpenAI is closed, and the Prompt Log has all the captions."""
    wait_for(lambda: len(world.rows("prompt_logs")) == 1)
    log = str(world.rows("prompt_logs"))
    assert [f"第 {number} 句" in log for number in (1, 2, 3)] == [True] * 3
    assert world.slots_in_use() == 0
    assert upstream.closed


def test_captions_that_wait_do_not_hold_up_the_2_minutes(world):
    with world.open(CAPTIONS, intent="transcription"):
        upstream = world.upstream()
        _captions_wait_and_openai_closes(world, upstream)
        world.clock.advance(120)
        wait_for(lambda: world.program.waiting == [{"type": "websocket.close", "code": 1011, "close_timeout": 0}])
        _wait_for_timer(world, 5)
        world.clock.advance(5)
        _assert_captions_ended(world, upstream)


@pytest.mark.parametrize("then", ["reads", "leaves", "is cancelled", "does nothing"])
def test_the_log_and_the_slot_of_captions_do_not_wait_for_the_program(world, then):
    """One time each, whatever the program does during the wait for the reason."""
    world.check(captions=(CAPTIONS,), choice="automatic")
    with world.open("vcr-auto", intent="transcription") as ws:
        upstream = world.upstream()
        assert world.slots_in_use() == 1
        _captions_wait_and_openai_closes(world, upstream)
        _assert_captions_ended(world, upstream)
        assert world.program.hangs
        if then == "reads":
            world.program.hangs = False
            assert [ws.receive_json() for _ in range(3)] == [_caption(1), _caption(2), _caption(3)]
            assert read_failure(ws)[0]["code"] == "upstream_error"
        elif then == "leaves":
            ws.close()
        elif then == "does nothing":
            world.clock.advance(120)
            _wait_for_timer(world, 5)
            world.clock.advance(5)
        if then != "is cancelled":
            wait_for(lambda: world.clock.waits() == [])
    wait_for(lambda: world.clock.waits() == [])
    _assert_captions_ended(world, upstream)


def test_captions_that_a_cancelled_request_ends_are_logged_and_give_their_slot_back(world):
    world.check(captions=(CAPTIONS,), choice="automatic")
    with world.open("vcr-auto", intent="transcription") as ws:
        world.upstream().emit(_caption(1))
        assert ws.receive_json() == _caption(1)
    # The test client cancels the request when the block ends.
    wait_for(lambda: len(world.rows("prompt_logs")) == 1 and world.slots_in_use() == 0)
    assert "第 1 句" in str(world.rows("prompt_logs"))


def test_the_program_learns_the_reason_when_the_log_of_captions_fails(world, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("the disk is full")

    world.check(captions=(CAPTIONS,), choice="automatic")
    monkeypatch.setattr(world.api.logger, "log_validation_result", fail)
    with world.open("vcr-auto", intent="transcription") as ws:
        world.upstream().emit(OPENAI_CLOSES)
        assert read_failure(ws)[0]["code"] == "upstream_error"
        wait_for(lambda: world.slots_in_use() == 0)


def test_captions_that_wait_come_before_the_reason(world):
    with world.open(CAPTIONS, intent="transcription") as ws:
        upstream = world.upstream()
        _captions_wait_and_openai_closes(world, upstream)
        world.clock.advance(119)
        world.program.hangs = False
        assert [ws.receive_json() for _ in range(3)] == [_caption(1), _caption(2), _caption(3)]
        assert read_failure(ws)[0]["code"] == "upstream_error"
        _assert_captions_ended(world, upstream)
    assert world.program.most_waiting_sends == 1


def test_a_program_that_leaves_gets_no_more_captions(world):
    with world.open(CAPTIONS, intent="transcription") as ws:
        upstream = world.upstream()
        world.program.hangs = True
        upstream.emit(_caption(1), _caption(2))
        wait_for(lambda: world.program.waiting_sends == 1)
        ws.close()
        wait_for(lambda: [message["type"] for message in world.program.waiting] == ["websocket.close"])
        assert 120 not in world.clock.waits()


def test_a_program_that_leaves_ends_the_wait_for_the_reason(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _stop_reading(world, upstream)
        upstream.emit(OPENAI_CLOSES)
        _wait_for_timer(world, 120)
        ws.send_json({"type": "input_audio_buffer.append", "audio": "AAAA"})
        ws.close()
        wait_for(lambda: world.clock.waits() == [])
        assert GREETING not in str(world.program.waiting)
