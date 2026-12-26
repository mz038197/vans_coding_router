"""When the router ends a Realtime Translation by itself (ADR 0120).

The timers and the checks are those of a Voice Conversation: `test_voice_conversation_end.py` has all their cases.
`test_realtime_translation_slow_program.py` tests the end of a program that is too slow.
"""

from __future__ import annotations

import asyncio
import base64
import re
import threading

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from voice_conversation_fakes import (
    OPENAI_KEY,
    REALTIME,
    SESSION_CLOSED,
    TRANSLATE,
    TRANSLATE_NEXT,
    VoiceWorld,
    read_failure,
    send_events,
    translation_sound,
    wait_for,
    wait_for_timer,
)

TABLE = "realtime_translations"
CHINESE = re.compile(r"[\u4e00-\u9fff]")
APPEND = {"type": "session.input_audio_buffer.append", "audio": "AAAA"}
CLOSE = {"type": "session.close"}
FRENCH = {"type": "session.update", "session": {"audio": {"output": {"language": "fr"}}}}
SOUND = {"type": "session.output_audio.delta", "delta": "AAAA"}
TEXT = {"type": "session.output_transcript.delta", "delta": "Good morning"}
# 24 kHz, one channel, 16 bits.
ONE_SECOND = 48_000
ORIGINAL = {"type": "session.input_transcript.delta", "delta": "早安"}


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(translation=(TRANSLATE, TRANSLATE_NEXT), choice="picked")
        yield world


@pytest.fixture
def small_world(tmp_path):
    """The key pool has only one slot."""
    with VoiceWorld(tmp_path, cap=1) as world:
        world.check(translation=(TRANSLATE, TRANSLATE_NEXT), choice="picked")
        yield world


def _assert_ended(world, ws, code: str, *, sound_seconds: float = 0, slots_in_use: int = 0) -> None:
    """The program gets the code and the sentence, then the close. The row has the code and the length."""
    error, closed = read_failure(ws)
    assert (error["code"], closed.reason, closed.code) == (code, code, 1008)
    assert CHINESE.search(error["message"])
    assert OPENAI_KEY not in str(error)
    wait_for(lambda: (code, sound_seconds) in [(row["end_reason"], row["sound_seconds"]) for row in world.rows(TABLE)])
    wait_for(lambda: world.slots_in_use() == slots_in_use)


def _started(world):
    """The connection to OpenAI, when all timers run: the first write of the row and the check have 15 seconds."""
    upstream = world.upstream()
    wait_for(lambda: world.clock.waits() == [15, 15, 180, 900])
    return upstream


def _goes_on(ws, upstream) -> bool:
    upstream.emit(SOUND)
    return ws.receive_json() == SOUND


# 3 minutes without new translated text.


def test_a_forgotten_translation_ends_after_3_minutes(world):
    with world.open_translation() as ws:
        upstream = _started(world)
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        world.clock.advance(179)
        assert _goes_on(ws, upstream)
        world.clock.advance(1)
        _assert_ended(world, ws, "realtime_translation_idle", sound_seconds=1)
        assert upstream.events()[-1] == CLOSE
        assert upstream.closed
        wait_for(lambda: world.clock.waits() == [])


def test_new_translated_text_starts_the_3_minutes_again(world):
    with world.open_translation() as ws:
        upstream = _started(world)
        world.clock.advance(100)
        wait_for_timer(world, 80)
        upstream.emit(TEXT)
        wait_for_timer(world, 180)
        assert 80 not in world.clock.waits()
        assert ws.receive_json() == TEXT


@pytest.mark.parametrize(
    ("side", "event"),
    [
        ("program", APPEND),
        ("program", FRENCH),
        ("openai", {**TEXT, "delta": " \n"}),
        ("openai", {**TEXT, "delta": ""}),
        ("openai", {**TEXT, "delta": None}),
        ("openai", SOUND),
        ("openai", ORIGINAL),
    ],
    ids=["sound", "language", "white space", "empty text", "no text", "translated sound", "original words"],
)
def test_nothing_else_starts_the_3_minutes_again(world, side, event):
    with world.open_translation() as ws:
        upstream = _started(world)
        world.clock.advance(100)
        if side == "openai":
            upstream.emit(event)
            assert ws.receive_json() == event
        else:
            ws.send_json(event)
            wait_for(lambda: upstream.events()[-1] == event)
        assert _goes_on(ws, upstream)
        assert 80 in world.clock.waits()
        world.clock.advance(80)
        assert read_failure(ws)[0]["code"] == "realtime_translation_idle"


# 15 minutes on the clock.


def test_a_translation_ends_after_15_minutes_also_while_it_is_in_use(world):
    with world.open_translation() as ws:
        upstream = _started(world)
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        for _ in range(8):
            world.clock.advance(100)
            upstream.emit(TEXT)
            assert ws.receive_json() == TEXT
            # The check of this time is over too.
            wait_for_timer(world, 15, 180)
        world.clock.advance(99)
        assert _goes_on(ws, upstream)
        world.clock.advance(1)
        _assert_ended(world, ws, "realtime_translation_time_limit", sound_seconds=1)
        # A new one can start at once.
        with world.open_translation() as again:
            wait_for(lambda: len(world.openai.sockets) == 2)
            assert _goes_on(again, world.upstream())


# 15 minutes of sound.


def _sound_at_openai(upstream) -> int:
    """In bytes."""
    return sum(len(base64.b64decode(event["audio"])) for event in upstream.events() if event["type"] == APPEND["type"])


@pytest.mark.parametrize("value", [b"\x01", b"\x00"], ids=["speech", "silence"])
def test_sound_that_reaches_exactly_15_minutes_is_sent_and_then_ends_the_translation(world, value):
    with world.open_translation() as ws:
        upstream = world.upstream()
        three_parts = [translation_sound(300 * ONE_SECOND, value)] * 2 + [translation_sound(300 * ONE_SECOND - 1, value)]
        send_events(ws, upstream, *three_parts)
        assert _goes_on(ws, upstream)
        ws.send_json(translation_sound(1, value))
        # No time passed on the clock.
        _assert_ended(world, ws, "realtime_translation_sound_limit", sound_seconds=900)
        assert _sound_at_openai(upstream) == 43_200_000
        assert upstream.events()[-1] == CLOSE


def test_the_sound_that_goes_over_15_minutes_is_not_sent_and_not_counted(world):
    with world.open_translation() as ws:
        upstream = world.upstream()
        send_events(ws, upstream, *[translation_sound(299 * ONE_SECOND)] * 3)
        ws.send_json(translation_sound(3 * ONE_SECOND + 1))
        _assert_ended(world, ws, "realtime_translation_sound_limit", sound_seconds=897)
        assert _sound_at_openai(upstream) == 897 * ONE_SECOND
        assert world.rows(TABLE)[0]["cost_usd"] == pytest.approx(0.5083)


def test_a_stopped_send_that_reaches_15_minutes_is_the_last_sound(world):
    with world.open_translation() as ws:
        upstream = _started(world)
        send_events(ws, upstream, *[translation_sound(300 * ONE_SECOND)] * 2)
        upstream.send_hangs = True
        send_events(ws, upstream, translation_sound(300 * ONE_SECOND))
        ws.send_json(translation_sound(ONE_SECOND))
        world.clock.advance(180)
        wait_for(lambda: upstream.events()[-1] == CLOSE)
        wait_for_timer(world, 5)
        world.clock.advance(5)
        _assert_ended(world, ws, "realtime_translation_idle", sound_seconds=900)
        assert _sound_at_openai(upstream) == 43_200_000


def test_refused_sound_does_not_count_for_the_limit(world):
    with world.open_translation() as ws:
        upstream = world.upstream()
        for _ in range(4):
            ws.send_json({**translation_sound(300 * ONE_SECOND), "extra": 1})
            assert ws.receive_json()["type"] == "error"
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        assert _goes_on(ws, upstream)


# The last translation at the router's own end.


def _until_the_router_closes(world):
    """The router ends the translation, and OpenAI did not answer its `session.close` yet."""
    upstream = _started(world)
    upstream.answers_session_close = False
    world.clock.advance(180)
    wait_for(lambda: upstream.events()[-1] == CLOSE)
    wait_for_timer(world, 5)
    return upstream


def test_the_last_text_is_in_the_log_and_the_program_does_not_wait_for_it(world):
    with world.open_translation() as ws:
        upstream = _until_the_router_closes(world)
        # OpenAI still translates, and the program has the reason already.
        assert read_failure(ws)[0]["code"] == "realtime_translation_idle"
        assert not upstream.closed
        upstream.emit({**TEXT, "delta": "The last words"}, SESSION_CLOSED)
        wait_for(lambda: upstream.closed and world.slots_in_use() == 0)
    assert ("assistant", "The last words") in world.logged_turns("translation")


def test_openai_gets_5_seconds_for_the_last_translation(world):
    with world.open_translation() as ws:
        upstream = _until_the_router_closes(world)
        world.clock.advance(4)
        assert (upstream.closed, world.slots_in_use()) == (False, 1)
        world.clock.advance(1)
        _assert_ended(world, ws, "realtime_translation_idle")
        wait_for(lambda: upstream.closed)
        assert upstream.events().count(CLOSE) == 1


# The check every 15 seconds.


def _end_the_sitting(world) -> None:
    world.repo.update_class_session(world.klass["id"], world.session["id"], status="ended")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (_end_the_sitting, "realtime_translation_class_ended"),
        (
            lambda world: world.repo.update_user(world.student["id"], status="disabled"),
            "realtime_translation_key_invalid",
        ),
        (lambda world: world.check(translation=(TRANSLATE_NEXT,)), "realtime_translation_model_removed"),
        # The shelf of the other feature does not count.
        (lambda world: world.check(realtime=(TRANSLATE,)), "realtime_translation_model_removed"),
    ],
    ids=["sitting ended", "key invalid", "model unchecked", "model on another shelf"],
)
def test_the_router_checks_again_every_15_seconds(world, change, code):
    with world.open_translation() as ws:
        upstream = _started(world)
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        world.clock.advance(15)
        # The write of the row and the check.
        wait_for(lambda: world.clock.waits().count(15) == 2)
        change(world)
        world.clock.advance(14)
        assert _goes_on(ws, upstream)
        world.clock.advance(1)
        _assert_ended(world, ws, code, sound_seconds=1)


def test_vcr_auto_is_checked_with_the_model_that_translates(world):
    world.check(translation=(TRANSLATE, TRANSLATE_NEXT), choice="automatic")
    with world.open_translation("vcr-auto") as ws:
        _started(world)
        world.check(translation=(TRANSLATE_NEXT,))
        world.clock.advance(15)
        _assert_ended(world, ws, "realtime_translation_model_removed")


def test_three_failed_checks_in_a_row_end_the_translation(world, monkeypatch):
    answers = iter([False, False, True, False, False, False])
    checks = []
    verify = world.repo.verify_api_key_with_reason

    def sometimes(key, **kwargs):
        if not kwargs.get("record_use", True):
            checks.append(key)
            if not next(answers):
                raise RuntimeError("no database")
        return verify(key, **kwargs)

    monkeypatch.setattr(world.repo, "verify_api_key_with_reason", sometimes)
    with world.open_translation() as ws:
        upstream = _started(world)
        for number in range(1, 7):
            wait_for_timer(world, 15)
            assert _goes_on(ws, upstream)
            world.clock.advance(15)
            wait_for(lambda: len(checks) == number)
        _assert_ended(world, ws, "realtime_translation_check_failed")


def test_a_check_that_hangs_counts_as_failed_every_10_seconds(world, monkeypatch):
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
        with world.open_translation() as ws:
            upstream = _started(world)
            world.clock.advance(15)
            wait_for(lambda: len(checks) == 1)
            for _ in range(3):
                wait_for_timer(world, 10)
                assert _goes_on(ws, upstream)
                world.clock.advance(10)
            _assert_ended(world, ws, "realtime_translation_check_failed")
            assert len(checks) == 1
    finally:
        gate.set()


# One translation for each person.


def test_a_new_translation_ends_the_old_one_of_the_same_person(world):
    # The teacher has a key for the sitting and a Personal API Key.
    personal = world.personal_key(translation=(TRANSLATE,))
    with world.open_translation() as student, world.open_translation(key=world.redeem(world.teacher["id"])) as old:
        wait_for(lambda: len(world.openai.sockets) == 2)
        send_events(old, world.upstream(1), translation_sound(ONE_SECOND))
        with world.open_translation(key=personal) as new:
            wait_for(lambda: len(world.openai.sockets) == 3)
            _assert_ended(world, old, "realtime_translation_replaced", sound_seconds=1, slots_in_use=2)
            assert _goes_on(new, world.upstream(2))
            assert _goes_on(student, world.upstream(0))


def test_the_old_translation_goes_on_until_openai_takes_the_new_one(small_world):
    world = small_world
    with world.open_translation() as old:
        first = world.upstream()
        world.openai.greets = False
        with world.open_translation() as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            second = world.upstream()
            assert _goes_on(old, first)
            second.emit({"type": "session.created", "session": {"id": "s2"}})
            assert new.receive_json()["type"] == "session.created"
            # The new one shares the only slot.
            _assert_ended(world, old, "realtime_translation_replaced", slots_in_use=1)
            assert _goes_on(new, second)


@pytest.mark.parametrize("refusal", ["not on the shelf", "no connection", "after the connect"])
def test_a_refused_translation_does_not_end_the_old_one(small_world, refusal):
    world = small_world
    with world.open_translation() as old:
        upstream = world.upstream()
        assert _goes_on(old, upstream)
        if refusal == "no connection":
            world.openai.connect_error = OSError("connection refused")
        world.openai.greets = False
        with world.open_translation(REALTIME if refusal == "not on the shelf" else TRANSLATE) as new:
            if refusal == "after the connect":
                wait_for(lambda: len(world.openai.sockets) == 2)
                error = {"type": "error", "error": {"code": "model_not_found", "message": "No"}}
                world.upstream().emit(error, ConnectionClosedError(Close(4000, "refused"), None))
                assert new.receive_json() == error
            read_failure(new)
        assert _goes_on(old, upstream)
        wait_for(lambda: world.slots_in_use() == 1)
        wait_for(lambda: [row["ended_at"] for row in world.rows(TABLE)] == [None])


@pytest.mark.parametrize(
    ("ended_by", "reason"),
    [("program", "client_close"), ("router", "realtime_translation_sound_limit")],
)
def test_a_new_translation_that_is_over_when_openai_takes_it_does_not_end_the_old_one(world, ended_by, reason):
    with world.open_translation() as old:
        first = world.upstream()
        assert _goes_on(old, first)
        world.openai.greets = False
        with world.open_translation(TRANSLATE_NEXT) as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            second = world.upstream()
            second.answers_session_close = False
            if ended_by == "program":
                new.close()
            else:
                for _ in range(3):
                    new.send_json(translation_sound(300 * ONE_SECOND))
            wait_for(lambda: second.events()[-1] == CLOSE, timeout=10)
            second.emit({"type": "session.created", "session": {"id": "s2"}}, TEXT, SESSION_CLOSED)
            wait_for(lambda: second.closed)
            assert _goes_on(old, first)
            assert world.slots_in_use() == 1
            # OpenAI took the new one, so it has its records.
            rows = world.ended_rows(table=TABLE)
            assert {row["model"]: row["end_reason"] for row in rows} == {TRANSLATE: None, TRANSLATE_NEXT: reason}
            assert [record["model"] for record in world.rows("token_usage")] == [TRANSLATE_NEXT]
            assert ("assistant", "Good morning") in world.logged_turns("translation")


def test_a_new_translation_that_asked_for_its_end_still_ends_the_old_one(world):
    with world.open_translation() as old:
        assert _goes_on(old, world.upstream())
        world.openai.greets = False
        with world.open_translation(TRANSLATE_NEXT) as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            second = world.upstream()
            second.answers_session_close = False
            # The program is still there, and waits for the last translation.
            send_events(new, second, CLOSE)
            second.emit({"type": "session.created", "session": {"id": "s2"}})
            _assert_ended(world, old, "realtime_translation_replaced", slots_in_use=1)
            assert new.receive_json()["type"] == "session.created"
            assert _goes_on(new, second)
            # The last answer of OpenAI ends the new one. Without it, the router waits here for 10 real seconds.
            second.emit(SESSION_CLOSED)


def test_the_router_does_not_see_that_a_program_left_while_its_sound_waits(world):
    with world.open_translation() as old:
        assert _goes_on(old, world.upstream())
        world.openai.greets = False
        with world.open_translation(TRANSLATE_NEXT) as new:
            wait_for(lambda: len(world.openai.sockets) == 2)
            second = world.upstream()
            wait_for(lambda: len(second.sent) == 1)
            second.send_hangs = True
            send_events(new, second, translation_sound(ONE_SECOND))
            new.close()
            second.emit({"type": "session.created", "session": {"id": "s2"}})
            _assert_ended(world, old, "realtime_translation_replaced", slots_in_use=1)
            # The timer still ends the new one.
            world.clock.advance(180)
            wait_for_timer(world, 5)
            world.clock.advance(5)
            wait_for(lambda: world.slots_in_use() == 0)


def test_of_two_starts_at_the_same_moment_the_later_one_stays(small_world):
    world = small_world
    gate = world.openai.connect_gate = asyncio.Event()
    with world.open_translation() as earlier:
        wait_for(lambda: world.openai.connects == 1)
        world.openai.connect_gate = None
        with world.open_translation() as later:
            upstream = world.upstream()
            # OpenAI answers the earlier one last.
            upstream._loop.call_soon_threadsafe(gate.set)
            _assert_ended(world, earlier, "realtime_translation_replaced", slots_in_use=1)
            assert _goes_on(later, upstream)


@pytest.mark.parametrize("translation_first", [True, False])
def test_a_translation_and_a_voice_conversation_do_not_end_each_other(world, translation_first):
    world.check(translation=(TRANSLATE,), realtime=(REALTIME,))
    starts = [world.open_translation, lambda: world.open(REALTIME)]
    if not translation_first:
        starts.reverse()
    with starts[0]() as first:
        assert _goes_on(first, world.upstream(0))
        with starts[1]() as second:
            wait_for(lambda: len(world.openai.sockets) == 2)
            assert _goes_on(second, world.upstream(1))
            assert _goes_on(first, world.upstream(0))
            wait_for(lambda: len(world.rows(TABLE)) == len(world.rows()) == 1)
            assert [row["ended_at"] for row in world.rows(TABLE) + world.rows()] == [None, None]
