"""Captions of the person's words in a Voice Conversation (ADR 0118)."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest

from src.domain.log_resource_type import endpoints_of_resource_type
from voice_conversation_fakes import REALTIME, VoiceWorld, response_created, response_done, wait_for

SPOKEN = "（語音，沒有開字幕）"


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        # No Speech Transcription Model is checked.
        world.check(realtime=(REALTIME,), choice="picked")
        yield world


def captions(setting: object) -> dict:
    """The program sets the captions."""
    return {"type": "session.update", "session": {"type": "realtime", "audio": {"input": {"transcription": setting}}}}


def _upstream_setting(world, setting: object) -> object:
    """What OpenAI gets for the captions, after the opening settings of the router."""
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        ws.send_text(json.dumps(captions(setting)))
        wait_for(lambda: len(upstream.sent) == 2)
    return upstream.events()[1]["session"]["audio"]["input"]["transcription"]


# The setting.


def test_captions_are_off_until_the_program_turns_them_on(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        ws.send_text(json.dumps({"type": "input_audio_buffer.commit"}))
        wait_for(lambda: len(upstream.sent) == 2)
    assert upstream.events()[0]["session"]["audio"]["input"]["transcription"] is None


@pytest.mark.parametrize(
    "written",
    ["gpt-transcribe", "gpt-live-transcribe", "whisper-1", "openai@gpt-4o-transcribe", "", None, 5, {"id": "x"}],
)
def test_openai_always_gets_the_captions_model_of_the_router(world, written):
    assert _upstream_setting(world, {"model": written}) == {"model": "gpt-transcribe"}


def test_captions_without_a_model_also_get_the_one_of_the_router(world):
    assert _upstream_setting(world, {}) == {"model": "gpt-transcribe"}


def test_null_turns_the_captions_off(world):
    assert _upstream_setting(world, None) is None


@pytest.mark.parametrize(
    ("written", "sent"),
    [
        # What gpt-transcribe takes stays.
        (
            {"languages": ["zh", "en"], "keywords": ["VCRouter"], "prompt": "課堂對話"},
            {"languages": ["zh", "en"], "keywords": ["VCRouter"], "prompt": "課堂對話"},
        ),
        # The examples for other models: gpt-transcribe has another name for the language, and no delay.
        ({"model": "whisper-1", "language": "zh"}, {"languages": ["zh"]}),
        ({"language": "zh", "languages": ["en"]}, {"languages": ["en"]}),
        ({"model": "gpt-realtime-whisper", "delay": "low"}, {}),
        ({"language": None, "languages": None, "keywords": None, "prompt": None, "delay": None}, {}),
        ({"language": "", "languages": []}, {}),
    ],
)
def test_the_other_fields_fit_the_captions_model_of_the_router(world, written, sent):
    assert _upstream_setting(world, written) == {"model": "gpt-transcribe", **sent}


# Events of OpenAI.


def settings_in_use(*, on: bool) -> dict:
    setting = {"model": "gpt-transcribe"} if on else None
    return {"type": "session.updated", "session": {"audio": {"input": {"transcription": setting}}}}


def committed(item_id: str, previous: str | None = None) -> dict:
    return {"type": "input_audio_buffer.committed", "item_id": item_id, "previous_item_id": previous}


def caption(item_id: str, transcript: str, seconds: float = 3) -> dict:
    return {
        "type": "conversation.item.input_audio_transcription.completed",
        "item_id": item_id,
        "content_index": 0,
        "transcript": transcript,
        "usage": {"type": "duration", "seconds": seconds},
    }


def caption_failed(item_id: str) -> dict:
    return {
        "type": "conversation.item.input_audio_transcription.failed",
        "item_id": item_id,
        "content_index": 0,
        "error": {"type": "transcription_error", "code": "audio_unintelligible", "message": "x", "param": None},
    }


def answer(item_id: str, previous: str, transcript: str) -> tuple[dict, dict]:
    item = {"id": item_id, "type": "message", "role": "assistant", "content": []}
    return (
        {"type": "conversation.item.added", "item": item, "previous_item_id": previous},
        {
            "type": "response.output_audio_transcript.done",
            "item_id": item_id,
            "content_index": 0,
            "transcript": transcript,
        },
    )


def tell(world, ws, *events: dict) -> None:
    """OpenAI sends these events, and the program gets each one as it is."""
    world.upstream().emit(*events)
    for event in events:
        assert ws.receive_json() == event


def hold(world, *events: dict) -> dict:
    """The row of one conversation with these events, which the program then closes."""
    with world.open(REALTIME) as ws:
        tell(world, ws, *events)
        ws.close()
        return world.ended_rows()[0]


def turns(world) -> list[tuple[str, str]]:
    """Who said what in the only Prompt Log, in its order."""
    [log] = world.repo.list_prompt_logs(
        world.teacher["id"], world.klass["id"], api_endpoints=endpoints_of_resource_type("voice")
    )
    detail = world.repo.get_prompt_log(world.teacher["id"], world.klass["id"], log["id"])
    return [(turn["role"], turn["content"]) for turn in detail["messages"]]


# The usage and the cost. One minute costs US$0.0045.


def test_captions_have_their_own_usage_and_cost_in_the_row(world):
    row = hold(
        world,
        settings_in_use(on=True),
        committed("u1"),
        response_created(),
        response_done(),
        caption("u1", "你好", 90),
        committed("u2", "u1"),
        caption("u2", "再見", 30.5),
        # A repeated report counts once.
        caption("u2", "再見", 30.5),
    )
    assert row["caption_seconds"] == pytest.approx(120.5)
    assert row["caption_cost_usd"] == pytest.approx(0.0090375)
    assert (row["conversation_cost_usd"], row["incomplete"]) == (pytest.approx(0.0072056), 0)
    assert world.usage().json()["estimated_cost_usd"] == pytest.approx(0.0162431, abs=1e-6)
    assert [record["total_tokens"] for record in world.rows("token_usage")] == [253]


def test_the_row_gets_the_captions_while_the_conversation_goes_on(world):
    with world.open(REALTIME) as ws:
        tell(world, ws, settings_in_use(on=True), committed("u1"), caption("u1", "你好", 60))
        wait_for(lambda: [row["caption_cost_usd"] for row in world.rows()] == [pytest.approx(0.0045)])
        assert world.rows()[0]["ended_at"] is None


def test_captions_without_a_price_have_an_unknown_cost_and_not_0(world):
    world.client.__exit__(None, None, None)
    world.client = world.client_for(world.api, caption_prices={})
    world.client.__enter__()
    row = hold(world, settings_in_use(on=True), committed("u1"), caption("u1", "你好", 60))
    assert (row["caption_seconds"], row["caption_cost_usd"]) == (60, None)
    assert world.usage().json()["has_unknown_cost"] is True


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {"type": "tokens", "input_tokens": 5, "output_tokens": 5, "total_tokens": 10},
        {"type": "duration"},
        {"type": "duration", "seconds": -1},
        {"type": "duration", "seconds": True},
        {"type": "duration", "seconds": float("nan")},
    ],
)
def test_a_caption_without_its_seconds_makes_the_row_incomplete(world, usage):
    with world.open(REALTIME) as ws:
        world.upstream().emit(settings_in_use(on=True), committed("u1"), {**caption("u1", "你好"), "usage": usage})
        for _ in range(3):
            ws.receive_json()
        ws.close()
        row = world.ended_rows()[0]
    assert (row["caption_seconds"], row["caption_cost_usd"], row["incomplete"]) == (0, 0, 1)
    assert turns(world) == [("user", "你好")]


def test_a_failed_caption_does_not_end_the_conversation(world):
    row = hold(
        world,
        settings_in_use(on=True),
        committed("u1"),
        caption_failed("u1"),
        *answer("a1", "u1", "你好！"),
        committed("u2", "a1"),
        caption("u2", "再見"),
    )
    assert turns(world) == [("user", SPOKEN), ("assistant", "你好！"), ("user", "再見")]
    # OpenAI does not say what a failed caption costs.
    assert (row["caption_seconds"], row["incomplete"], row["end_reason"]) == (3, 1, "client_close")


def test_the_app_gives_the_caption_prices_of_its_config_to_the_conversations(tmp_path, monkeypatch):
    config = tmp_path / "router.yaml"
    config.write_text(
        f"""
database:
  path: "{(tmp_path / "app.db").as_posix()}"
realtime:
  caption_prices:
    "openai@gpt-transcribe": 7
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
    assert given["realtime_caption_prices"] == {"openai@gpt-transcribe": 7}


# The end of the conversation.


def test_the_router_waits_for_a_caption_that_is_on_its_way(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        tell(world, ws, settings_in_use(on=True), committed("u1"))
        ws.close()
        wait_for(lambda: world.clock.waits() == [5])
        assert not upstream.closed
        upstream.emit(caption("u1", "最後一句", 60))
        row = world.ended_rows()[0]
        assert upstream.closed
    assert (row["caption_seconds"], row["incomplete"]) == (60, 0)
    assert [event["type"] for event in upstream.events()] == ["session.update"]
    assert turns(world) == [("user", "最後一句")]


def test_the_answer_and_the_caption_share_one_wait(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        tell(world, ws, settings_in_use(on=True), committed("u1"), response_created())
        ws.close()
        wait_for(lambda: upstream.events()[-1]["type"] == "response.cancel")
        upstream.emit(response_done(status="cancelled"))
        wait_for(lambda: world.rows()[0]["output_audio_tokens"] == 91)
        assert not upstream.closed
        assert world.clock.waits() == [5]
        upstream.emit(caption("u1", "最後一句"))
        assert world.ended_rows()[0]["incomplete"] == 0


def test_a_caption_that_does_not_come_in_5_seconds_makes_the_row_incomplete(world):
    with world.open(REALTIME) as ws:
        tell(world, ws, settings_in_use(on=True), committed("u1"))
        ws.close()
        wait_for(lambda: world.clock.waits() == [5])
        world.clock.advance(5)
        row = world.ended_rows()[0]
    assert (row["caption_seconds"], row["incomplete"]) == (0, 1)
    assert turns(world) == [("user", SPOKEN)]


@pytest.mark.parametrize(
    "events",
    [
        (committed("u1"),),
        (settings_in_use(on=True), settings_in_use(on=False), committed("u1")),
        (settings_in_use(on=True), committed("u1"), caption_failed("u1")),
        # The caption can come before the event that announces the speech.
        (settings_in_use(on=True), caption("u1", "你好"), committed("u1")),
    ],
)
def test_without_a_caption_on_its_way_the_end_does_not_wait(world, events):
    hold(world, *events)
    assert world.clock.waits() == []


# The log.


def test_captions_are_in_the_log_in_the_order_of_the_conversation(world):
    hold(
        world,
        # Nobody turned the captions on yet.
        committed("u1"),
        *answer("a1", "u1", "第一個回答"),
        settings_in_use(on=True),
        committed("u2", "a1"),
        *answer("a2", "u2", "第二個回答"),
        committed("u3", "a2"),
        caption("u3", "第三句"),
        # A caption can arrive after the answer, and after a later one.
        caption("u2", "第二句"),
    )
    assert turns(world) == [
        ("user", SPOKEN),
        ("assistant", "第一個回答"),
        ("user", "第二句"),
        ("assistant", "第二個回答"),
        ("user", "第三句"),
    ]


def test_a_caption_with_no_words_keeps_the_stand_in(world):
    hold(world, settings_in_use(on=True), committed("u1"), caption("u1", " "))
    assert turns(world) == [("user", SPOKEN)]


def test_caption_events_of_a_strange_shape_do_not_end_the_conversation(world):
    completed = "conversation.item.input_audio_transcription.completed"
    hold(
        world,
        {"type": "session.updated", "session": {"audio": ["x"]}},
        settings_in_use(on=True),
        {"type": "input_audio_buffer.committed", "item_id": {"a": 1}},
        {"type": completed},
        {"type": completed, "item_id": ["x"], "content_index": {}, "transcript": 5, "usage": "many"},
        {"type": completed, "item_id": "u1", "content_index": [], "transcript": None},
        committed("u2"),
        caption("u2", "你好"),
    )
    assert turns(world)[-1] == ("user", "你好")
