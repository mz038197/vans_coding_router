"""The length of the sound, the estimated cost and the end of a Realtime Translation (ADR 0120)."""

from __future__ import annotations

import asyncio
import logging
import runpy
import threading
from datetime import datetime
from pathlib import Path

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from src.domain.realtime_translation_usage import RealtimeTranslation
from src.infrastructure.jobs.relayed_session_job import end_interrupted_sessions
from voice_conversation_fakes import (
    OPENAI_KEY,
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
CLOSE = {"type": "session.close"}
TEXT = {"type": "session.output_transcript.delta", "delta": "Good morning"}
# 24 kHz, one channel, 16 bits.
ONE_SECOND = 48_000


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(translation=(TRANSLATE, TRANSLATE_NEXT), choice="picked")
        yield world


def _begun(world):
    """The connection to OpenAI, after the first write of the row."""
    upstream = world.upstream()
    wait_for(lambda: len(world.rows(TABLE)) == 1)
    wait_for_timer(world, 15)
    return upstream


def _ended_row(world) -> dict:
    return world.ended_rows(table=TABLE)[-1]


# The row, its length and its cost.


def test_the_row_follows_the_sound_every_15_seconds_and_at_the_end(world):
    with world.open_translation() as ws:
        upstream = _begun(world)
        row = world.rows(TABLE)[0]
        assert (row["user_id"], row["class_id"], row["session_id"]) == (
            world.student["id"], world.klass["id"], world.session["id"],
        )
        assert (row["model"], row["sound_seconds"], row["cost_usd"], row["ended_at"]) == (TRANSLATE, 0, 0, None)
        assert datetime.fromisoformat(row["started_at"]) == world.clock.now

        send_events(ws, upstream, translation_sound(ONE_SECOND), translation_sound(ONE_SECOND // 2))
        world.clock.advance(14)
        assert world.rows(TABLE)[0]["sound_seconds"] == 0
        world.clock.advance(1)
        wait_for(lambda: world.rows(TABLE)[0]["sound_seconds"] == 1.5)
        assert world.rows(TABLE)[0]["cost_usd"] == pytest.approx(0.00085)

        wait_for_timer(world, 15)
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        world.clock.advance(15)
        wait_for(lambda: world.rows(TABLE)[0]["sound_seconds"] == 2.5)

        wait_for_timer(world, 15)
        send_events(ws, upstream, translation_sound(ONE_SECOND // 2))
        world.clock.advance(5)
        ws.close()
        row = _ended_row(world)
    assert (row["sound_seconds"], row["cost_usd"]) == (3.0, pytest.approx(0.0017))
    assert row["end_reason"] == "client_close"
    assert (datetime.fromisoformat(row["ended_at"]) - datetime.fromisoformat(row["started_at"])).seconds == 35


def test_silence_costs_as_much_as_speech(world):
    with world.open_translation() as ws:
        send_events(ws, _begun(world), translation_sound(ONE_SECOND, b"\x00"))
        ws.close()
        assert _ended_row(world)["sound_seconds"] == 1


def test_sound_before_the_greeting_of_openai_counts_too(world):
    world.openai.greets = False
    with world.open_translation() as ws:
        upstream = world.upstream()
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        assert world.rows(TABLE) == []
        upstream.emit({"type": "session.created", "session": {"id": "s1"}})
        wait_for(lambda: [row["sound_seconds"] for row in world.rows(TABLE)] == [1])


def test_refused_sound_does_not_count(world):
    with world.open_translation() as ws:
        upstream = _begun(world)
        ws.send_json({**translation_sound(ONE_SECOND), "extra": 1})
        ws.send_json({"type": "session.input_audio_buffer.append", "audio": "not base64"})
        assert [ws.receive_json()["type"], ws.receive_json()["type"]] == ["error", "error"]
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        ws.close()
        assert _ended_row(world)["sound_seconds"] == 1


def test_sound_that_openai_did_not_get_does_not_count(world):
    closed = ConnectionClosedError(Close(4000, "session_expired"), None)
    with world.open_translation() as ws:
        upstream = _begun(world)
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        upstream.send_error = closed
        ws.send_json(translation_sound(ONE_SECOND))
        upstream.emit(closed)
        read_failure(ws)
        row = _ended_row(world)
    assert (row["sound_seconds"], row["end_reason"]) == (1, "upstream_error")


@pytest.mark.parametrize("write_is_slow", [False, True])
def test_sound_in_a_send_that_the_end_stops_counts(world, monkeypatch, write_is_slow):
    gate = threading.Event()
    writes = []
    save = world.repo.save_realtime_translation

    def slow_save(row):
        writes.append(row.sound_seconds)
        if write_is_slow and len(writes) == 2:
            gate.wait(5)
        save(row)

    monkeypatch.setattr(world.repo, "save_realtime_translation", slow_save)
    try:
        with world.open_translation() as ws:
            upstream = _begun(world)
            send_events(ws, upstream, translation_sound(ONE_SECOND))
            world.clock.advance(15)
            wait_for(lambda: writes == [0, 1])
            upstream.send_hangs = True
            send_events(ws, upstream, translation_sound(ONE_SECOND // 2))
            # With a slow write, the router still stores 1 second when the translation ends.
            world.clock.advance(165)
            assert read_failure(ws)[0]["code"] == "realtime_translation_idle"
            wait_for_timer(world, 5)
            world.clock.advance(5)
            wait_for(lambda: world.slots_in_use() == 0)
            gate.set()
            row = _ended_row(world)
    finally:
        gate.set()
    assert (row["sound_seconds"], row["end_reason"]) == (1.5, "realtime_translation_idle")
    assert row["cost_usd"] == pytest.approx(0.00085)


def test_a_model_without_a_price_has_an_unknown_cost_and_not_0(world):
    with world.open_translation(TRANSLATE_NEXT) as ws:
        send_events(ws, _begun(world), translation_sound(ONE_SECOND))
        ws.close()
        row = _ended_row(world)
    assert (row["model"], row["sound_seconds"], row["cost_usd"]) == (TRANSLATE_NEXT, 1, None)


def test_vcr_auto_records_the_model_that_translated(world):
    world.check(translation=(TRANSLATE_NEXT,), choice="automatic")
    with world.open_translation("vcr-auto") as ws:
        _begun(world)
        ws.close()
        assert _ended_row(world)["model"] == TRANSLATE_NEXT


# The original words cost extra: US$0.017 for one minute of the sound that goes to OpenAI while they are on.


def _original_words(transcription) -> dict:
    return {"type": "session.update", "session": {"audio": {"input": {"transcription": transcription}}}}


def test_the_original_words_add_their_price_to_the_cost(world):
    with world.open_translation() as ws:
        send_events(ws, _begun(world), _original_words({}), translation_sound(60 * ONE_SECOND))
        ws.close()
        row = _ended_row(world)
    assert (row["sound_seconds"], row["cost_usd"]) == (60, pytest.approx(0.051))


def _updated(transcription) -> dict:
    return {"type": "session.updated", "session": {"audio": {"input": {"transcription": transcription}}}}


WHISPER = {"model": "gpt-realtime-whisper"}
LANGUAGE = {"type": "session.update", "session": {"audio": {"output": {"language": "ja"}}}}
REFUSED = {"type": "error", "error": {"type": "invalid_request_error", "code": "invalid_value", "message": "Bad"}}


def _hears(ws, upstream, answer: dict) -> None:
    upstream.emit(answer)
    assert ws.receive_json() == answer


def test_only_the_sound_while_the_original_words_are_on_costs_more(world):
    minute = translation_sound(60 * ONE_SECOND)
    with world.open_translation() as ws:
        upstream = _begun(world)
        send_events(ws, upstream, minute, _original_words({}))
        _hears(ws, upstream, _updated(WHISPER))
        # Another setting does not turn them off.
        send_events(ws, upstream, minute, LANGUAGE)
        _hears(ws, upstream, _updated(WHISPER))
        send_events(ws, upstream, minute, _original_words(None))
        _hears(ws, upstream, _updated(None))
        send_events(ws, upstream, minute)
        ws.close()
        row = _ended_row(world)
    assert (row["sound_seconds"], row["cost_usd"]) == (240, pytest.approx(0.17))


@pytest.mark.parametrize(
    ("before", "asked", "cost"), [(None, {}, 0.034), (WHISPER, None, 0.051)], ids=["turn on", "turn off"]
)
def test_when_openai_refuses_the_setting_the_original_words_stay_as_they_were(world, before, asked, cost):
    with world.open_translation() as ws:
        upstream = _begun(world)
        _hears(ws, upstream, _updated(before))
        send_events(ws, upstream, _original_words(asked))
        _hears(ws, upstream, REFUSED)
        send_events(ws, upstream, translation_sound(60 * ONE_SECOND))
        ws.close()
        assert _ended_row(world)["cost_usd"] == pytest.approx(cost)


@pytest.mark.parametrize(
    ("before", "updates", "answer", "cost"),
    [
        ((), (_original_words({}),), _updated(None), 0.051),
        ((_updated(None),), (LANGUAGE, _original_words({})), REFUSED, 0.051),
        ((_updated(None),), (LANGUAGE, _original_words({})), _updated(None), 0.051),
        ((_updated(WHISPER),), (LANGUAGE, _original_words(None)), _updated(WHISPER), 0.034),
        ((_updated(None),), (_original_words({}), LANGUAGE), _updated(WHISPER), 0.051),
    ],
    ids=[
        "on, and the answer to the opening",
        "on, and a refused language",
        "on, and an accepted language",
        "off, and an accepted language",
        "on, and a language that waits",
    ],
)
def test_the_answer_to_an_earlier_event_does_not_change_the_later_setting(world, before, updates, answer, cost):
    with world.open_translation() as ws:
        upstream = _begun(world)
        for earlier in before:
            _hears(ws, upstream, earlier)
        send_events(ws, upstream, *updates)
        _hears(ws, upstream, answer)
        send_events(ws, upstream, translation_sound(60 * ONE_SECOND))
        ws.close()
        assert _ended_row(world)["cost_usd"] == pytest.approx(cost)


@pytest.mark.parametrize(("transcription", "cost"), [({}, None), (None, 0.034)], ids=["on", "off"])
def test_original_words_without_a_price_make_the_cost_unknown_only_when_they_are_on(world, transcription, cost):
    world.client.__exit__(None, None, None)
    world.client = world.client_for(world.api, translation_prices={TRANSLATE: 0.034})
    world.client.__enter__()
    with world.open_translation() as ws:
        send_events(ws, _begun(world), _original_words(transcription), translation_sound(60 * ONE_SECOND))
        ws.close()
        row = _ended_row(world)
    assert (row["sound_seconds"], row["cost_usd"]) == (60, None if cost is None else pytest.approx(cost))


# The end.


def test_a_session_close_is_a_normal_end(world):
    with world.open_translation() as ws:
        send_events(ws, _begun(world), translation_sound(ONE_SECOND), CLOSE)
        assert ws.receive_json() == SESSION_CLOSED
        row = _ended_row(world)
    assert (row["end_reason"], row["sound_seconds"]) == ("client_close", 1)


@pytest.mark.parametrize(
    ("end", "reason"),
    [
        (ConnectionClosedError(Close(4000, "session_expired"), None), "upstream_error"),
        (ConnectionClosedError(None, None), "upstream_unavailable"),
        (SESSION_CLOSED, "upstream_unavailable"),
    ],
)
def test_the_row_has_the_reason_when_openai_leaves(world, end, reason):
    with world.open_translation() as ws:
        _begun(world).emit(end)
        read_failure(ws)
        assert _ended_row(world)["end_reason"] == reason


def test_a_cancelled_request_still_stores_the_end(world):
    with world.open_translation() as ws:
        send_events(ws, _begun(world), translation_sound(ONE_SECOND))
    # The test client cancels the request when the block ends.
    row = _ended_row(world)
    assert (row["end_reason"], row["sound_seconds"]) == ("client_close", 1)
    assert world.slots_in_use() == 0


def test_no_key_and_no_words_are_in_the_row(world):
    with world.open_translation() as ws:
        _begun(world).emit(
            {**TEXT, "delta": "秘密的話"},
            {"type": "error", "error": {"code": "invalid_api_key", "message": f"Incorrect API key: {OPENAI_KEY}"}},
        )
        ws.receive_json()
        read_failure(ws)
        row = _ended_row(world)
    assert row["end_reason"] == "upstream_error"
    assert "秘密" not in str(row)
    assert OPENAI_KEY not in str(row)


# Token Usage.


@pytest.mark.parametrize("logging_on", [True, False])
def test_a_translation_is_one_request_with_0_tokens(world, logging_on):
    world.repo.update_class_session(world.klass["id"], world.session["id"], prompt_logging_enabled=logging_on)
    with world.open_translation() as ws:
        send_events(ws, _begun(world), translation_sound(ONE_SECOND))
        ws.close()
        assert _ended_row(world)["sound_seconds"] == 1
    (record,) = world.rows("token_usage")
    assert (record["user_id"], record["class_id"], record["session_id"]) == (
        world.student["id"], world.klass["id"], world.session["id"],
    )
    assert (record["model"], record["api_endpoint"]) == (TRANSLATE, "/v1/realtime/translations")
    assert (record["prompt_tokens"], record["completion_tokens"], record["total_tokens"]) == (0, 0, 0)


@pytest.mark.parametrize("last", [ConnectionClosedError(Close(4000, "refused"), None), SESSION_CLOSED])
def test_a_translation_that_openai_refuses_after_the_connect_never_was(world, last):
    world.openai.greets = False
    with world.open_translation() as ws:
        upstream = world.upstream()
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        upstream.emit({"type": "error", "error": {"code": "credit_balance_exhausted", "message": "No"}}, last)
        assert ws.receive_json()["error"]["code"] == "credit_balance_exhausted"
        read_failure(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert world.rows(TABLE) == world.rows("token_usage") == []


def test_a_translation_that_cannot_connect_never_was(world):
    world.openai.connect_error = OSError("connection refused")
    with world.open_translation() as ws:
        read_failure(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert world.rows(TABLE) == world.rows("token_usage") == []


# The database is slow or away.


def test_a_slow_database_does_not_hold_the_translation_up(world, monkeypatch):
    gate = threading.Event()
    save = world.repo.save_realtime_translation
    monkeypatch.setattr(world.repo, "save_realtime_translation", lambda row: (gate.wait(5), save(row)))
    try:
        with world.open_translation() as ws:
            upstream = world.upstream()
            send_events(ws, upstream, translation_sound(ONE_SECOND))
            upstream.emit(TEXT)
            assert ws.receive_json() == TEXT
            assert world.rows(TABLE) == []
            ws.close()
            # The slot does not wait for the database.
            wait_for(lambda: world.slots_in_use() == 0)
            gate.set()
            assert _ended_row(world)["sound_seconds"] == 1
    finally:
        gate.set()


def test_a_failed_write_loses_no_usage_and_does_not_end_the_translation(world, monkeypatch, caplog):
    failures = {"save": 0, "finish": 0}
    finish = world.repo.finish_realtime_translation

    def save_fails(_row):
        failures["save"] += 1
        raise RuntimeError("no database")

    def finish_fails_once(row):
        failures["finish"] += 1
        if failures["finish"] == 1:
            raise RuntimeError("no database")
        finish(row)

    monkeypatch.setattr(world.repo, "save_realtime_translation", save_fails)
    monkeypatch.setattr(world.repo, "finish_realtime_translation", finish_fails_once)
    with caplog.at_level(logging.ERROR), world.open_translation() as ws:
        upstream = world.upstream()
        wait_for(lambda: failures["save"] == 1)
        wait_for_timer(world, 15)
        send_events(ws, upstream, translation_sound(ONE_SECOND))
        world.clock.advance(15)
        wait_for(lambda: failures["save"] == 2)
        upstream.emit(TEXT)
        assert ws.receive_json() == TEXT
        ws.close()
        wait_for_timer(world, 1)
        assert world.slots_in_use() == 0
        world.clock.advance(1)
        row = _ended_row(world)
    assert (row["sound_seconds"], row["end_reason"]) == (1, "client_close")
    assert len(world.rows("token_usage")) == 1
    assert "Realtime Translation" in caplog.text
    assert OPENAI_KEY not in caplog.text


# The start of the router. `test_voice_conversation_usage.py` tests that the start of the app calls the job.


def test_the_start_ends_the_rows_that_a_stop_left_open(world, monkeypatch):
    world.repo.save_realtime_translation(
        RealtimeTranslation(
            translation_id="open",
            user_id=world.student["id"],
            class_id=world.klass["id"],
            session_id=world.session["id"],
            model=TRANSLATE,
            started_at=world.clock.now,
            sound_seconds=60.0,
            cost_usd=0.034,
        )
    )

    def away(_at):
        raise RuntimeError("no database")

    # A failure with the rows of the other feature must not keep these open.
    monkeypatch.setattr(world.repo, "end_interrupted_voice_conversations", away)
    asyncio.run(end_interrupted_sessions(world.repo))
    row = _ended_row(world)
    assert (row["end_reason"], row["sound_seconds"], row["cost_usd"]) == ("router_restarted", 60.0, 0.034)
    assert len(world.rows("token_usage")) == 1

    monkeypatch.setattr(world.repo, "end_interrupted_realtime_translations", away)
    asyncio.run(end_interrupted_sessions(world.repo))


def test_the_app_gives_the_prices_of_its_config_to_the_translations(tmp_path, monkeypatch):
    config = tmp_path / "router.yaml"
    config.write_text(
        f"""
database:
  path: "{(tmp_path / "app.db").as_posix()}"
realtime:
  translation_prices:
    "openai@gpt-realtime-translate": 0.5
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("VCR_CONFIG", str(config))
    from src.presentation.fastapi.routers import api_router

    given = {}
    build = api_router.create_api_router
    monkeypatch.setattr(
        api_router, "create_api_router", lambda *args, **kwargs: (given.update(kwargs), build(*args, **kwargs))[1]
    )
    runpy.run_path(str(Path(__file__).resolve().parents[3] / "app.py"))
    assert given["realtime_translation_prices"] == {TRANSLATE: 0.5}
