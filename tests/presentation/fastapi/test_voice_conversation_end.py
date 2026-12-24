"""When the router ends a Voice Conversation by itself (ADR 0118)."""

from __future__ import annotations

import asyncio
import re
import threading

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from voice_conversation_fakes import (
    CAPTIONS,
    OPENAI_KEY,
    REALTIME,
    REALTIME_MINI,
    VoiceWorld,
    read_failure,
    response_created,
    response_done,
    wait_for,
)

CHINESE = re.compile(r"[\u4e00-\u9fff]")
CLEAR = {"type": "input_audio_buffer.clear"}
SPEECH_STARTED = {"type": "input_audio_buffer.speech_started", "item_id": "i1"}
SPEECH_STOPPED = {"type": "input_audio_buffer.speech_stopped", "item_id": "i1"}
WORDS = {
    "type": "conversation.item.create",
    "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "你好"}]},
}


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(realtime=(REALTIME, REALTIME_MINI), choice="picked")
        yield world


@pytest.fixture
def small_world(tmp_path):
    """The key pool has only one slot."""
    with VoiceWorld(tmp_path, cap=1) as world:
        world.check(realtime=(REALTIME, REALTIME_MINI), choice="picked")
        yield world


def _wait_for_timer(world, *seconds: float) -> None:
    wait_for(lambda: set(seconds) <= set(world.clock.waits()))


def _assert_ended(world, ws, code: str) -> None:
    """The program gets the code and the sentence, then the close. The row has the code."""
    error, closed = read_failure(ws)
    assert (error["code"], closed.reason, closed.code) == (code, code, 1008)
    assert CHINESE.search(error["message"])
    assert OPENAI_KEY not in str(error)
    wait_for(lambda: code in [row["end_reason"] for row in world.rows()])


def _goes_on(ws, upstream) -> bool:
    upstream.emit({"type": "rate_limits.updated"})
    return ws.receive_json() == {"type": "rate_limits.updated"}


def _cancels(upstream) -> list[str]:
    return [event["response_id"] for event in upstream.events() if event["type"] == "response.cancel"]


# 3 minutes without activity.


def test_a_forgotten_conversation_ends_after_3_minutes(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _wait_for_timer(world, 180, 900, 15)
        world.clock.advance(179)
        assert _goes_on(ws, upstream)
        world.clock.advance(1)
        _assert_ended(world, ws, "voice_conversation_idle")
        assert upstream.closed
        assert world.slots_in_use() == 0
        wait_for(lambda: world.clock.waits() == [])
    assert world.ended_rows()[0]["incomplete"] == 0


@pytest.mark.parametrize(
    ("side", "event"),
    [
        ("openai", SPEECH_STARTED),
        ("openai", SPEECH_STOPPED),
        ("openai", response_done("r1")),
        ("program", {"type": "input_audio_buffer.commit"}),
        ("program", WORDS),
        ("program", {"type": "response.create"}),
    ],
    ids=lambda value: value if isinstance(value, str) else value["type"],
)
def test_an_activity_starts_the_3_minutes_again(world, side, event):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _wait_for_timer(world, 180)
        world.clock.advance(100)
        _wait_for_timer(world, 80)
        upstream.emit(event) if side == "openai" else ws.send_json(event)
        _wait_for_timer(world, 180)
        assert 80 not in world.clock.waits()
        # At the end, the router waits for an answer that this event asked for.
        upstream.emit(response_done("r2"))


@pytest.mark.parametrize(
    "event",
    [
        {"type": "input_audio_buffer.append", "audio": "AAAA"},
        {"type": "session.update", "session": {"type": "realtime", "instructions": "說中文"}},
        # The router refuses these two.
        {"type": "response.create", "response": {"prompt": {"id": "p1"}}},
        {"type": "conversation.item.create", "item": {"type": "mcp_call"}},
    ],
    ids=["silence", "settings", "refused answer", "refused item"],
)
def test_other_events_are_no_activity(world, event):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _wait_for_timer(world, 180)
        world.clock.advance(100)
        ws.send_json(event)
        ws.send_json(CLEAR)
        wait_for(lambda: upstream.events()[-1] == CLEAR)
        assert 80 in world.clock.waits()
        world.clock.advance(80)
        wait_for(lambda: len(world.rows()) == 1 and world.rows()[0]["end_reason"] == "voice_conversation_idle")


def test_the_3_minutes_start_after_the_answer(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _wait_for_timer(world, 180)
        upstream.emit(response_created())
        ws.receive_json()
        wait_for(lambda: 180 not in world.clock.waits())
        world.clock.advance(400)
        assert _goes_on(ws, upstream)
        upstream.emit(response_done())
        ws.receive_json()
        _wait_for_timer(world, 180)
        world.clock.advance(180)
        _assert_ended(world, ws, "voice_conversation_idle")


# 15 minutes.


def test_a_conversation_ends_after_15_minutes_also_during_an_answer(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _wait_for_timer(world, 900)
        upstream.emit(response_created())
        ws.receive_json()
        wait_for(lambda: 180 not in world.clock.waits())
        world.clock.advance(899)
        assert _goes_on(ws, upstream)
        world.clock.advance(1)
        error, _closed = read_failure(ws)
        assert error["code"] == "voice_conversation_time_limit"
        # The last usage is still collected.
        wait_for(lambda: _cancels(upstream) == ["r1"])
        upstream.emit(response_done(status="cancelled"))
        row = world.ended_rows()[0]
        assert (row["end_reason"], row["output_audio_tokens"], row["incomplete"]) == (
            "voice_conversation_time_limit", 91, 0,
        )
        # A new one can start at once.
        with world.open(REALTIME) as again:
            wait_for(lambda: len(world.openai.sockets) == 2)
            assert _goes_on(again, world.upstream())


def test_a_program_that_takes_no_data_does_not_hold_the_conversation(world):
    with world.open(REALTIME):
        upstream = world.upstream()
        _wait_for_timer(world, 900, 180)
        world.program.hangs = True
        # The router reads OpenAI to the end, although the program takes nothing.
        upstream.emit(response_created("r1"), response_created("r2"))
        wait_for(lambda: 180 not in world.clock.waits())
        world.clock.advance(900)
        wait_for(lambda: _cancels(upstream) == ["r1", "r2"])
        upstream.emit(response_done("r1", status="cancelled"), response_done("r2", status="cancelled"))
        wait_for(lambda: upstream.closed)
        row = world.ended_rows()[0]
        assert (row["end_reason"], row["output_audio_tokens"], row["incomplete"]) == (
            "voice_conversation_time_limit", 182, 0,
        )
        assert world.slots_in_use() == 0


def test_an_openai_that_takes_no_data_does_not_hold_the_conversation(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        _wait_for_timer(world, 900)
        upstream.send_hangs = upstream.close_hangs = True
        upstream.emit(response_created())
        ws.receive_json()
        ws.send_json(WORDS)
        world.clock.advance(900)
        error, _closed = read_failure(ws)
        assert error["code"] == "voice_conversation_time_limit"
        # First the wait for the usage, then the wait for the close.
        for _ in range(2):
            wait_for(lambda: world.clock.waits() == [5])
            world.clock.advance(5)
        row = world.ended_rows()[0]
        assert (row["end_reason"], row["incomplete"]) == ("voice_conversation_time_limit", 1)
        assert world.slots_in_use() == 0


# The check every 15 seconds.


def _end_the_sitting(world) -> None:
    world.repo.update_class_session(world.klass["id"], world.session["id"], status="ended")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (_end_the_sitting, "voice_conversation_class_ended"),
        (lambda world: world.repo.update_user(world.student["id"], status="disabled"), "voice_conversation_key_invalid"),
        (lambda world: world.check(realtime=(REALTIME_MINI,)), "voice_conversation_model_removed"),
    ],
    ids=["sitting ended", "key invalid", "model unchecked"],
)
def test_the_router_checks_again_every_15_seconds(world, change, code):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        for _ in range(2):
            _wait_for_timer(world, 15)
            world.clock.advance(15)
        _wait_for_timer(world, 15)
        change(world)
        world.clock.advance(14)
        assert _goes_on(ws, upstream)
        world.clock.advance(1)
        _assert_ended(world, ws, code)


def test_a_new_personal_key_ends_the_conversation_of_the_old_one(world):
    key = world.personal_key(realtime=(REALTIME,))
    with world.open(REALTIME, key=key) as ws:
        world.upstream()
        _wait_for_timer(world, 15)
        world.repo.issue_long_lived_key(world.teacher["id"])
        world.clock.advance(15)
        _assert_ended(world, ws, "voice_conversation_key_invalid")


def test_vcr_auto_is_checked_with_the_model_that_answers(world):
    world.check(realtime=(REALTIME_MINI, REALTIME), choice="automatic")
    with world.open("vcr-auto") as ws:
        upstream = world.upstream()
        _wait_for_timer(world, 15)
        world.check(realtime=(REALTIME, REALTIME_MINI))
        world.clock.advance(15)
        _wait_for_timer(world, 15)
        assert _goes_on(ws, upstream)
        world.check(realtime=(REALTIME,))
        world.clock.advance(15)
        _assert_ended(world, ws, "voice_conversation_model_removed")


def test_a_short_failure_of_the_database_does_not_end_the_conversation(world, monkeypatch, caplog):
    checks = []
    answers = iter([False, False, True, False, False, False])
    verify = world.repo.verify_api_key_with_reason

    def sometimes(key, **kwargs):
        if not kwargs.get("record_use", True):
            checks.append(threading.current_thread())
            if not next(answers):
                raise RuntimeError("no database")
        return verify(key, **kwargs)

    monkeypatch.setattr(world.repo, "verify_api_key_with_reason", sometimes)
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        for number in range(1, 7):
            wait_for(lambda: world.clock.waits().count(15) == 1 and len(checks) == number - 1)
            assert _goes_on(ws, upstream)
            world.clock.advance(15)
            wait_for(lambda: len(checks) == number)
        _assert_ended(world, ws, "voice_conversation_check_failed")
    assert "no database" in caplog.text
    assert world.key not in caplog.text


def test_a_check_that_hangs_holds_up_nothing(world, monkeypatch):
    gate = threading.Event()
    checks = []
    verify = world.repo.verify_api_key_with_reason

    def hang(key, **kwargs):
        if not kwargs.get("record_use", True):
            checks.append(key)
            gate.wait(5)
        return verify(key, **kwargs)

    monkeypatch.setattr(world.repo, "verify_api_key_with_reason", hang)
    try:
        with world.open(REALTIME) as ws:
            upstream = world.upstream()
            _wait_for_timer(world, 15)
            world.clock.advance(15)
            wait_for(lambda: len(checks) == 1)
            for _ in range(3):
                _wait_for_timer(world, 10)
                assert _goes_on(ws, upstream)
                world.clock.advance(10)
            _assert_ended(world, ws, "voice_conversation_check_failed")
            assert len(checks) == 1
    finally:
        gate.set()


# One conversation for each person.


def test_a_new_conversation_ends_the_old_one_of_the_same_person(world):
    # The teacher has a key for the sitting and a Personal API Key.
    personal = world.personal_key(realtime=(REALTIME,))
    with world.open(REALTIME) as student, world.open(REALTIME, key=world.redeem(world.teacher["id"])) as old:
        wait_for(lambda: len(world.openai.sockets) == 2)
        with world.open(REALTIME, key=personal) as new:
            wait_for(lambda: len(world.openai.sockets) == 3)
            _assert_ended(world, old, "voice_conversation_replaced")
            assert _goes_on(new, world.upstream(2))
            assert _goes_on(student, world.upstream(0))


@pytest.mark.parametrize("refusal", ["not on the shelf", "openai refuses"])
def test_a_refused_conversation_does_not_end_the_old_one(small_world, refusal):
    world = small_world
    with world.open(REALTIME) as old:
        upstream = world.upstream()
        if refusal == "openai refuses":
            world.openai.connect_error = OSError("connection refused")
        with world.open(REALTIME if world.openai.connect_error else "openai@gpt-realtime-other") as new:
            read_failure(new)
        assert _goes_on(old, upstream)
        assert world.slots_in_use() == 1


@pytest.mark.parametrize("code", ["invalid_api_key", "model_not_found", None])
def test_a_conversation_that_openai_refuses_after_the_connect_does_not_end_the_old_one(small_world, code):
    world = small_world
    with world.open(REALTIME) as old:
        upstream = world.upstream()
        assert _goes_on(old, upstream)
        world.openai.greets = False
        with world.open(REALTIME) as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            refusing = world.upstream()
            if code is not None:
                refusing.emit({"type": "error", "error": {"code": code, "message": "No"}})
            if code == "model_not_found":
                assert new.receive_json()["error"]["code"] == code
            refusing.emit(ConnectionClosedError(Close(4000, "refused"), None))
            read_failure(new)
            wait_for(lambda: refusing.closed)
        assert _goes_on(old, upstream)
        assert world.slots_in_use() == 1
        assert [row["ended_at"] for row in world.rows()] == [None]


def test_a_new_conversation_that_is_over_when_openai_takes_it_does_not_end_the_old_one(world):
    with world.open(REALTIME) as old:
        first = world.upstream()
        assert _goes_on(old, first)
        world.openai.greets = False
        with world.open(REALTIME_MINI) as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            second = world.upstream()
            # The end waits for the usage of this answer.
            new.send_json({"type": "response.create"})
            wait_for(lambda: len(second.sent) == 2)
            new.close()
            _wait_for_timer(world, 5)
            second.emit({"type": "session.created", "session": {"id": "s2"}}, response_created())
            second.emit(response_done(status="cancelled"))
            wait_for(lambda: second.closed)
            assert _goes_on(old, first)
            rows = world.ended_rows()
            assert {row["model"]: row["end_reason"] for row in rows} == {REALTIME: None, REALTIME_MINI: "client_close"}


def test_a_new_conversation_that_never_hears_anything_ends_without_the_old_one(world):
    with world.open(REALTIME) as old:
        upstream = world.upstream()
        _wait_for_timer(world, 180)
        world.openai.greets = False
        with world.open(REALTIME) as silent:
            wait_for(lambda: world.clock.waits().count(180) == 2)
            world.clock.advance(100)
            old.send_json({"type": "input_audio_buffer.commit"})
            _wait_for_timer(world, 80, 180)
            world.clock.advance(80)
            assert read_failure(silent)[0]["code"] == "voice_conversation_idle"
        assert _goes_on(old, upstream)
        assert len(world.rows()) == 1


def test_a_silent_conversation_does_not_stay_next_to_a_newer_one(world):
    world.openai.greets = False
    with world.open(REALTIME) as silent:
        first = world.upstream()
        world.openai.greets = True
        with world.open(REALTIME) as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            assert read_failure(silent)[0]["code"] == "voice_conversation_replaced"
            wait_for(lambda: first.closed)
            assert _goes_on(new, world.upstream())


def test_a_new_conversation_takes_over_the_only_slot(small_world):
    world = small_world
    with world.open(REALTIME) as old:
        first = world.upstream()
        first.emit(response_created())
        old.receive_json()
        with world.open(REALTIME_MINI) as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            error, _closed = read_failure(old)
            assert error["code"] == "voice_conversation_replaced"
            # The old one still waits for its last usage.
            _wait_for_timer(world, 5)
            assert world.upstream().url.endswith("?model=gpt-realtime-2.1-mini")
            assert world.upstream().headers == first.headers
            assert _goes_on(new, world.upstream())
            first.emit(response_done(status="cancelled"))
            world.ended_rows()
            assert world.slots_in_use() == 1
            new.close()
            wait_for(lambda: world.slots_in_use() == 0)
    assert [row["incomplete"] for row in world.ended_rows(2)] == [0, 0]


def test_a_program_that_starts_again_does_not_wait_for_the_last_usage(small_world):
    world = small_world
    with world.open(REALTIME) as old:
        world.upstream().emit(response_created())
        old.receive_json()
        old.close()
        wait_for(lambda: world.clock.waits() == [5])
        with world.open(REALTIME) as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            assert _goes_on(new, world.upstream())
            world.clock.advance(5)
            assert world.ended_rows()[0]["end_reason"] == "client_close"
            assert world.slots_in_use() == 1


def test_of_two_starts_at_the_same_moment_the_later_one_stays(small_world):
    world = small_world
    gate = world.openai.connect_gate = asyncio.Event()
    with world.open(REALTIME) as earlier:
        wait_for(lambda: world.openai.connects == 1)
        world.openai.connect_gate = None
        with world.open(REALTIME) as later:
            upstream = world.upstream()
            # OpenAI answers the earlier one last.
            upstream._loop.call_soon_threadsafe(gate.set)
            _assert_ended(world, earlier, "voice_conversation_replaced")
            assert _goes_on(later, upstream)
            assert world.slots_in_use() == 1


# An answer that OpenAI did not announce yet.


@pytest.mark.parametrize("asked_by", ["program", "speech"])
def test_the_usage_of_an_answer_that_is_not_announced_yet_is_collected(world, asked_by):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        if asked_by == "program":
            ws.send_json({"type": "response.create"})
        else:
            upstream.emit(SPEECH_STOPPED)
            ws.receive_json()
        ws.close()
        wait_for(lambda: world.clock.waits() == [5])
        assert _cancels(upstream) == []
        upstream.emit(response_created())
        wait_for(lambda: _cancels(upstream) == ["r1"])
        upstream.emit(response_done(status="cancelled"))
        row = world.ended_rows()[0]
    assert (row["output_audio_tokens"], row["incomplete"]) == (91, 0)


def test_an_answer_that_is_never_announced_makes_the_row_incomplete(world):
    with world.open(REALTIME) as ws:
        world.upstream()
        ws.send_json({"type": "response.create"})
        ws.close()
        wait_for(lambda: world.clock.waits() == [5])
        world.clock.advance(5)
        assert world.ended_rows()[0]["incomplete"] == 1


@pytest.mark.parametrize("event_id", [None, "mine"])
def test_a_request_that_openai_refused_is_not_waited_for(world, event_id):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        ws.send_json({"type": "response.create", **({"event_id": event_id} if event_id else {})})
        wait_for(lambda: upstream.events()[-1]["type"] == "response.create")
        error = {"message": "不行", "event_id": upstream.events()[-1].get("event_id")}
        upstream.emit({"type": "error", "event_id": "e1", "error": error})
        # The program gets the id that it chose, and never the one of the router.
        assert ws.receive_json() == {
            "type": "error", "event_id": "e1", "error": {"message": "不行", "event_id": event_id},
        }
        ws.close()
        assert world.ended_rows()[0]["incomplete"] == 0


@pytest.mark.parametrize("event_id", [None, "the same"])
def test_an_error_about_another_event_does_not_hide_the_missing_usage(world, event_id):
    """Without an id of its own for each request, the router cannot tell what OpenAI refused."""
    chosen = {"event_id": event_id} if event_id else {}
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        ws.send_json({"type": "response.cancel", **chosen})
        ws.send_json({"type": "response.create", **chosen})
        wait_for(lambda: upstream.events()[-1]["type"] == "response.create")
        error = {"type": "error", "error": {"message": "Nothing to cancel", "event_id": event_id}}
        upstream.emit(error)
        assert ws.receive_json() == error
        ws.close()
        wait_for(lambda: world.clock.waits() == [5])
        world.clock.advance(5)
        assert world.ended_rows()[0]["incomplete"] == 1


@pytest.mark.parametrize("detection", [None, {"type": "server_vad", "create_response": False}])
def test_speech_without_an_answer_is_not_waited_for(world, detection):
    session = {"audio": {"input": {"turn_detection": detection}}}
    with world.open(REALTIME) as ws:
        world.upstream().emit({"type": "session.updated", "session": session}, SPEECH_STOPPED)
        ws.receive_json()
        ws.receive_json()
        ws.close()
        assert world.ended_rows()[0]["incomplete"] == 0


# Captions.


def test_captions_have_none_of_these_rules(world):
    world.check(captions=(CAPTIONS,))
    with world.open(CAPTIONS, intent="transcription") as first, world.open(CAPTIONS, intent="transcription") as second:
        wait_for(lambda: len(world.openai.sockets) == 2)
        assert world.clock.waits() == []
        world.clock.advance(3600)
        assert _goes_on(first, world.upstream(0))
        assert _goes_on(second, world.upstream(1))
