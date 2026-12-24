"""The usage, the cost and the end of a Voice Conversation (ADR 0118)."""

from __future__ import annotations

import asyncio
import logging
import runpy
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from fakes import FakeRequestLogger
from src.application.use_cases.api_use_case import ApiUseCase
from src.domain.voice_conversation_usage import TokenPrices, VoiceConversation
from voice_conversation_fakes import (
    OPENAI_KEY,
    REALTIME,
    REALTIME_MINI,
    VoiceWorld,
    read_failure,
    response_created,
    response_done,
    wait_for,
)

COST = 0.0072056
CREATED = {"type": "session.created", "session": {"id": "s1"}}


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(realtime=(REALTIME, REALTIME_MINI), choice="picked")
        yield world


def _cancels(upstream) -> list[str]:
    return [event["response_id"] for event in upstream.events() if event["type"] == "response.cancel"]


def _tokens(row: dict) -> list[int]:
    kinds = ("input_audio", "input_text", "cached_audio", "cached_text", "output_audio", "output_text")
    return [row[f"{kind}_tokens"] for kind in kinds]


# The row and its cost.


def test_each_report_updates_the_row_while_the_conversation_goes_on(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        wait_for(lambda: len(world.rows()) == 1)
        upstream.emit(CREATED, response_created("r1"), response_done("r1"))
        wait_for(lambda: [row["output_audio_tokens"] for row in world.rows()] == [91])
        row = world.rows()[0]
        assert (row["user_id"], row["class_id"], row["session_id"]) == (
            world.student["id"], world.klass["id"], world.session["id"],
        )
        assert (row["model"], row["ended_at"]) == (REALTIME, None)
        assert datetime.fromisoformat(row["started_at"]) == world.clock.now
        assert _tokens(row) == [13, 119, 0, 64, 91, 30]
        assert row["conversation_cost_usd"] == pytest.approx(COST)

        # An interrupted answer reports its usage too.
        upstream.emit(response_created("r2"), response_done("r2", status="cancelled"))
        wait_for(lambda: [row["output_audio_tokens"] for row in world.rows()] == [182])
        world.clock.advance(60)
        ws.close()
        row = world.ended_rows()[0]
    assert (datetime.fromisoformat(row["ended_at"]) - datetime.fromisoformat(row["started_at"])).seconds == 60
    assert (row["end_reason"], row["incomplete"]) == ("client_close", 0)
    assert row["conversation_cost_usd"] == pytest.approx(2 * COST)
    assert (row["caption_seconds"], row["caption_cost_usd"]) == (0, 0)
    assert _cancels(upstream) == []


def test_vcr_auto_records_the_model_that_answered(world):
    world.check(realtime=(REALTIME_MINI,), choice="automatic")
    with world.open("vcr-auto") as ws:
        world.upstream()
        ws.close()
        assert world.ended_rows()[0]["model"] == REALTIME_MINI


def test_a_model_without_a_price_has_an_unknown_cost_and_not_0(world):
    with world.open(REALTIME_MINI) as ws:
        world.upstream().emit(response_done())
        ws.receive_json()
        ws.close()
        row = world.ended_rows()[0]
    assert _tokens(row) == [13, 119, 0, 64, 91, 30]
    assert row["conversation_cost_usd"] is None


def test_an_answer_without_a_usage_makes_the_row_incomplete(world):
    with world.open(REALTIME) as ws:
        world.upstream().emit(response_created(), response_done(status="failed", usage=None))
        ws.receive_json()
        ws.receive_json()
        ws.close()
        row = world.ended_rows()[0]
    assert (row["incomplete"], row["conversation_cost_usd"]) == (1, 0)


# The end.


def test_a_program_that_leaves_during_an_answer_still_gets_its_usage_recorded(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        # The second answer is outside the conversation. A cancel without an id would not stop it.
        upstream.emit(response_created("r1"), response_created("r2"))
        ws.receive_json()
        ws.receive_json()
        ws.close()
        wait_for(lambda: _cancels(upstream) == ["r1", "r2"])
        assert not upstream.closed
        upstream.emit(response_done("r1", status="cancelled"))
        wait_for(lambda: [row["output_audio_tokens"] for row in world.rows()] == [91])
        assert not upstream.closed
        assert world.clock.waits() == [5]
        upstream.emit(response_done("r2", status="cancelled"))
        row = world.ended_rows()[0]
        assert upstream.closed
        assert world.slots_in_use() == 0
        assert world.clock.waits() == []
    assert (row["output_audio_tokens"], row["incomplete"], row["end_reason"]) == (182, 0, "client_close")


def test_an_answer_that_starts_during_the_wait_is_cancelled_too(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        upstream.emit(response_created("r1"))
        ws.receive_json()
        ws.close()
        wait_for(lambda: _cancels(upstream) == ["r1"])
        upstream.emit(response_created("r2"), response_done("r1", status="cancelled"))
        wait_for(lambda: _cancels(upstream) == ["r1", "r2"])
        upstream.emit(response_done("r2", status="cancelled"))
        assert world.ended_rows()[0]["incomplete"] == 0


def test_the_router_waits_5_seconds_at_most_and_marks_the_row(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        upstream.emit(response_done("r1"), response_created("r2"))
        ws.receive_json()
        ws.receive_json()
        ws.close()
        wait_for(lambda: world.clock.waits() == [5])
        world.clock.advance(4.9)
        assert not upstream.closed
        assert world.slots_in_use() == 1
        world.clock.advance(0.1)
        row = world.ended_rows()[0]
    assert upstream.closed
    assert world.slots_in_use() == 0
    assert (row["output_audio_tokens"], row["incomplete"]) == (91, 1)


def test_a_cancelled_request_also_waits_for_the_last_usage(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        upstream.emit(response_created())
        ws.receive_json()
        # The end of the block cancels the request, and waits for it. So the answer must come from here.
        answer = threading.Thread(
            target=lambda: (
                wait_for(lambda: _cancels(upstream) == ["r1"]),
                upstream.emit(response_done(status="cancelled")),
            )
        )
        answer.start()
    answer.join()
    row = world.ended_rows()[0]
    assert (row["output_audio_tokens"], row["incomplete"], row["end_reason"]) == (91, 0, "client_close")
    assert world.slots_in_use() == 0


@pytest.mark.parametrize(
    ("end", "reason"),
    [
        (ConnectionClosedError(Close(4000, "session_expired"), None), "upstream_error"),
        (ConnectionClosedError(None, None), "upstream_unavailable"),
        (None, "upstream_unavailable"),
    ],
)
def test_the_router_does_not_wait_when_openai_has_left(world, end, reason):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        upstream.emit(CREATED, response_created(), end)
        ws.receive_json()
        ws.receive_json()
        read_failure(ws)
        row = world.ended_rows()[0]
    assert (row["end_reason"], row["incomplete"]) == (reason, 1)
    assert _cancels(upstream) == []
    assert len(world.rows("token_usage")) == 1


def test_a_cancel_that_meets_a_closed_connection_ends_the_conversation(world):
    closed = ConnectionClosedError(Close(4000, "session_expired"), None)
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        upstream.emit(response_created())
        ws.receive_json()
        upstream.send_error = closed
        ws.close()
        wait_for(lambda: world.clock.waits() == [5])
        # The last events are still on their way.
        upstream.emit(response_done(status="cancelled"))
        row = world.ended_rows()[0]
    assert (row["output_audio_tokens"], row["incomplete"]) == (91, 0)


# Token Usage.


def test_a_conversation_is_one_request_with_all_its_tokens(world):
    with world.open(REALTIME) as ws:
        world.upstream().emit(response_done("r1"), response_done("r2"))
        ws.receive_json()
        ws.receive_json()
        ws.close()
        world.ended_rows()
    (record,) = world.rows("token_usage")
    assert (record["user_id"], record["class_id"], record["session_id"]) == (
        world.student["id"], world.klass["id"], world.session["id"],
    )
    assert (record["model"], record["api_endpoint"]) == (REALTIME, "/v1/realtime/conversation")
    assert (record["prompt_tokens"], record["completion_tokens"], record["total_tokens"]) == (264, 242, 506)
    (student,) = world.repo.class_usage(world.teacher["id"], world.klass["id"])
    assert (student["request_count"], student["total_tokens"]) == (1, 506)


def test_a_conversation_without_an_answer_is_one_request_with_0_tokens(world):
    with world.open(REALTIME) as ws:
        world.upstream()
        ws.close()
        world.ended_rows()
    assert [record["total_tokens"] for record in world.rows("token_usage")] == [0]


def test_a_refused_conversation_is_not_a_request(world):
    with world.open("openai@gpt-realtime-other") as ws:
        read_failure(ws)
    world.openai.connect_error = OSError("connection refused")
    with world.open(REALTIME) as ws:
        read_failure(ws)
        wait_for(lambda: world.slots_in_use() == 0)
    assert world.rows() == []
    assert world.rows("token_usage") == []


@pytest.mark.parametrize("code", ["invalid_api_key", "credit_balance_exhausted", None])
def test_a_conversation_that_openai_refuses_after_the_connect_never_was(world, code):
    """Its model has no price, so a row would show the student an unknown cost."""
    world.openai.greets = False
    with world.open(REALTIME_MINI) as ws:
        upstream = world.upstream()
        # The program already asked for an answer.
        ws.send_json({"type": "response.create"})
        wait_for(lambda: len(upstream.sent) == 2)
        if code is not None:
            upstream.emit({"type": "error", "error": {"code": code, "message": "No"}})
        if code == "credit_balance_exhausted":
            assert ws.receive_json()["error"]["code"] == code
        upstream.emit(ConnectionClosedError(Close(4000, code or "refused"), None))
        assert read_failure(ws)[0]["code"] == "upstream_error"
        wait_for(lambda: world.slots_in_use() == 0)
    assert world.rows() == world.rows("token_usage") == []
    assert world.usage().json()["has_unknown_cost"] is False


# The database is slow or away.


def test_a_slow_database_does_not_hold_the_conversation_up(world, monkeypatch):
    gate = threading.Event()
    save = world.repo.save_voice_conversation
    monkeypatch.setattr(world.repo, "save_voice_conversation", lambda row: (gate.wait(5), save(row)))
    try:
        with world.open(REALTIME) as ws:
            upstream = world.upstream()
            upstream.emit(response_done("r1"), response_done("r2"), {"type": "session.updated"})
            assert [ws.receive_json()["type"] for _ in range(3)][-1] == "session.updated"
            assert world.rows() == []
            ws.close()
            # The slot does not wait for the database.
            wait_for(lambda: world.slots_in_use() == 0)
            gate.set()
            assert world.ended_rows()[0]["output_audio_tokens"] == 182
    finally:
        gate.set()


def test_a_failed_write_loses_no_usage_and_does_not_end_the_conversation(world, monkeypatch, caplog):
    failures = {"save": 0, "finish": 0}

    def failing(name: str, times: int, write):
        def attempt(*args, **kwargs):
            if failures[name] < times:
                failures[name] += 1
                raise RuntimeError("no database")
            return write(*args, **kwargs)

        return attempt

    monkeypatch.setattr(world.repo, "save_voice_conversation", failing("save", 99, world.repo.save_voice_conversation))
    monkeypatch.setattr(
        world.repo, "finish_voice_conversation", failing("finish", 1, world.repo.finish_voice_conversation)
    )
    with caplog.at_level(logging.ERROR), world.open(REALTIME) as ws:
        upstream = world.upstream()
        upstream.emit(response_done("r1"))
        assert ws.receive_json()["type"] == "response.done"
        wait_for(lambda: failures["save"] >= 1)
        upstream.emit({"type": "session.updated"})
        assert ws.receive_json()["type"] == "session.updated"
        ws.close()
        wait_for(lambda: world.clock.waits() == [1])
        assert world.slots_in_use() == 0
        world.clock.advance(10)
        row = world.ended_rows()[0]
    assert row["output_audio_tokens"] == 91
    assert len(world.rows("token_usage")) == 1
    assert "Voice Conversation" in caplog.text
    assert OPENAI_KEY not in caplog.text


# GET /v1/realtime/usage.


def _talk(world, model: str = REALTIME, *, key: str | None = None, answers: int = 1, done: dict | None = None) -> None:
    ended = sum(row["ended_at"] is not None for row in world.rows())
    with world.open(model, key=key) as ws:
        upstream = world.upstream()
        for number in range(answers):
            upstream.emit(done or response_done(f"r{number}"))
            ws.receive_json()
        ws.close()
        world.ended_rows(ended + 1)


def test_the_holder_reads_the_cost_of_the_month_over_all_keys(world):
    assert world.usage().json() == {
        "month": "2026-12", "estimated_cost_usd": 0, "has_unknown_cost": False, "has_incomplete_usage": False,
    }
    # The last moment of December in Taiwan. The conversation ends in January.
    world.clock.now = datetime(2026, 12, 31, 15, 59, 59, tzinfo=UTC)
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        world.clock.advance(2)
        upstream.emit(response_done())
        ws.receive_json()
        ws.close()
        world.ended_rows()
    assert world.usage().json()["month"] == "2027-01"
    assert world.usage().json()["estimated_cost_usd"] == 0

    world.clock.now = datetime(2026, 12, 24, 4, tzinfo=UTC)
    teacher_key = world.personal_key(realtime=(REALTIME,))
    _talk(world, key=teacher_key, answers=3)
    assert world.usage().json()["estimated_cost_usd"] == pytest.approx(COST, abs=1e-6)
    assert world.usage(teacher_key).json()["estimated_cost_usd"] == pytest.approx(3 * COST, abs=1e-6)

    invite = world.repo.create_class_session(world.klass["id"], world.teacher["id"], "第二堂")["invite_code"]
    other_sitting = world.repo.redeem_invite(invite, world.teacher["id"])["api_key"]
    assert world.usage(other_sitting).json() == world.usage(teacher_key).json()


def test_an_unknown_cost_is_not_0_in_the_month(world):
    _talk(world, REALTIME_MINI)
    answer = world.usage().json()
    assert (answer["estimated_cost_usd"], answer["has_unknown_cost"]) == (None, True)
    _talk(world, REALTIME)
    answer = world.usage().json()
    assert answer["estimated_cost_usd"] == pytest.approx(COST, abs=1e-6)
    assert (answer["has_unknown_cost"], answer["has_incomplete_usage"]) == (True, False)


def test_the_month_tells_that_a_usage_is_missing(world):
    _talk(world, done=response_done(usage=None))
    answer = world.usage().json()
    assert (answer["estimated_cost_usd"], answer["has_incomplete_usage"]) == (0, True)


def test_the_usage_needs_a_key_with_a_holder(world, fake_repo):
    assert world.usage("vcr_sk_wrong").status_code == 401
    world.client = world.client_for(ApiUseCase(world.gateway, fake_repo, FakeRequestLogger()))
    with world.client:
        refused = world.usage("valid-key")
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "voice_conversation_user_required"


def test_no_key_and_no_words_are_in_the_row(world):
    with world.open(REALTIME) as ws:
        world.upstream().emit(
            {"type": "response.output_audio_transcript.done", "transcript": "秘密的話"},
            {"type": "error", "error": {"code": "invalid_api_key", "message": f"Incorrect API key: {OPENAI_KEY}"}},
        )
        ws.receive_json()
        read_failure(ws)
        row = world.ended_rows()[0]
    assert row["end_reason"] == "upstream_error"
    assert "秘密" not in str(row)
    assert OPENAI_KEY not in str(row)


# The start of the router.


def _start_and_stop(repo) -> None:
    import app

    async def nothing():
        return None

    container = SimpleNamespace(
        archive_repo=None,
        portal_use_case=None,
        api_key_repo=repo,
        llm_gateway=SimpleNamespace(startup=nothing, shutdown=nothing),
    )

    async def scenario():
        async with app.application_lifespan(container):
            pass

    asyncio.run(scenario())


def test_the_start_ends_the_rows_that_a_stop_left_open(world, tmp_path, monkeypatch):
    # The import of `app` opens the database of its config. It must not be the one of this machine.
    config = tmp_path / "app.yaml"
    config.write_text(f'database:\n  path: "{(tmp_path / "app.db").as_posix()}"\n', encoding="utf-8")
    monkeypatch.setenv("VCR_CONFIG", str(config))
    world.repo.save_voice_conversation(
        VoiceConversation(
            conversation_id="open",
            user_id=world.student["id"],
            class_id=world.klass["id"],
            session_id=world.session["id"],
            model=REALTIME,
            started_at=world.clock.now,
            conversation_cost_usd=0.5,
        )
    )
    _start_and_stop(world.repo)
    row = world.ended_rows()[0]
    assert (row["end_reason"], row["incomplete"], row["conversation_cost_usd"]) == ("router_restarted", 1, 0.5)
    assert len(world.rows("token_usage")) == 1
    answer = world.usage().json()
    assert (answer["estimated_cost_usd"], answer["has_incomplete_usage"]) == (0.5, True)

    def away(_at):
        raise RuntimeError("no database")

    monkeypatch.setattr(world.repo, "end_interrupted_voice_conversations", away)
    _start_and_stop(world.repo)


def test_the_app_gives_the_prices_of_its_config_to_the_conversations(tmp_path, monkeypatch):
    config = tmp_path / "router.yaml"
    config.write_text(
        f"""
database:
  path: "{(tmp_path / "app.db").as_posix()}"
realtime:
  prices:
    "openai@gpt-realtime-2.1":
      {{audio_input: 1, audio_input_cached: 2, audio_output: 3, text_input: 4, text_input_cached: 5, text_output: 6}}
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
    assert given["realtime_prices"] == {REALTIME: TokenPrices(1, 2, 3, 4, 5, 6)}
