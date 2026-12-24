"""One Voice Conversation is one Prompt Log: the text of both sides, and no sound (ADR 0118)."""

from __future__ import annotations

import base64
import json
import logging

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from src.domain.log_resource_type import endpoints_of_resource_type
from voice_conversation_fakes import CAPTIONS, OPENAI_KEY, REALTIME, REALTIME_OPENROUTER, VoiceWorld, wait_for

SPOKEN = "（語音，沒有開字幕）"
SOUND = base64.b64encode(b"the sound of a person" * 20).decode()


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(realtime=(REALTIME,), captions=(CAPTIONS,), choice="picked")
        yield world


# Events of OpenAI.


def committed(item_id: str, previous: str | None) -> dict:
    return {"type": "input_audio_buffer.committed", "item_id": item_id, "previous_item_id": previous}


def added(item: dict, previous: str | None, *, event: str = "added") -> dict:
    return {"type": f"conversation.item.{event}", "item": item, "previous_item_id": previous}


def message(item_id: str, role: str, *content: dict) -> dict:
    return {"id": item_id, "type": "message", "role": role, "content": list(content)}


def answer_begins(item_id: str, previous: str | None) -> dict:
    return added(message(item_id, "assistant"), previous)


def says(item_id: str, delta: str, *, kind: str = "output_audio_transcript") -> dict:
    return {"type": f"response.{kind}.delta", "item_id": item_id, "content_index": 0, "delta": delta}


def said(item_id: str, transcript: str) -> dict:
    return {
        "type": "response.output_audio_transcript.done",
        "item_id": item_id,
        "content_index": 0,
        "transcript": transcript,
    }


def hold(world, *events: dict, sent: tuple[dict, ...] = (), model: str = REALTIME, key: str | None = None) -> None:
    """One conversation with these events, which the program then closes."""
    with world.open(model, key=key) as ws:
        upstream = world.upstream()
        for event in sent:
            ws.send_text(json.dumps(event))
        wait_for(lambda: len(upstream.sent) == 1 + len(sent))
        upstream.emit(*events)
        for event in events:
            assert ws.receive_json() == event
        ws.close()
        wait_for(lambda: world.slots_in_use() == 0)


def logs(world, resource_type: str = "voice") -> list[dict]:
    return world.repo.list_prompt_logs(
        world.teacher["id"], world.klass["id"], api_endpoints=endpoints_of_resource_type(resource_type)
    )


def turns(world) -> list[tuple[str, str]]:
    """Who said what in the only Prompt Log, in its order."""
    [log] = logs(world)
    detail = world.repo.get_prompt_log(world.teacher["id"], world.klass["id"], log["id"])
    return [(turn["role"], turn["content"]) for turn in detail["messages"]]


# What the log holds.


def test_a_conversation_is_one_log_with_both_sides_in_their_order(world):
    hold(
        world,
        committed("u1", None),
        added(message("u1", "user", {"type": "input_audio", "transcript": None}), None),
        answer_begins("a1", "u1"),
        says("a1", "你"),
        says("a1", "好"),
        said("a1", "你好！"),
        committed("u2", "a1"),
        answer_begins("a2", "u2"),
        says("a2", "再見", kind="output_text"),
    )
    assert turns(world) == [("user", SPOKEN), ("assistant", "你好！"), ("user", SPOKEN), ("assistant", "再見")]
    [log] = logs(world)
    assert (log["model"], log["status"], log["user_id"]) == (REALTIME, "ok", world.student["id"])
    assert (log["message_preview"], log["response_preview"]) == (SPOKEN, "再見")
    assert logs(world, "transcript") == []


def test_the_order_is_that_of_the_conversation_and_not_of_the_arrival(world):
    hold(
        world,
        # The answer arrives before the turn that it answers.
        {"type": "response.output_item.added", "item": message("a1", "assistant")},
        says("a1", "第一個回答"),
        committed("u1", None),
        answer_begins("a1", "u1"),
        committed("u2", "a1"),
        # The program puts a text between two items that exist.
        added(message("t1", "user", {"type": "input_text", "text": "插在中間"}), "u1"),
    )
    assert turns(world) == [("user", SPOKEN), ("user", "插在中間"), ("assistant", "第一個回答"), ("user", SPOKEN)]


def test_a_deleted_item_stays_in_its_place(world):
    hold(
        world,
        committed("u1", None),
        answer_begins("a1", "u1"),
        said("a1", "一"),
        {"type": "conversation.item.deleted", "item_id": "a1"},
        {"type": "conversation.item.deleted", "item_id": "u1"},
        added(message("t1", "user", {"type": "input_text", "text": "二"}), None),
    )
    assert turns(world) == [("user", SPOKEN), ("assistant", "一"), ("user", "二")]


def test_an_interrupted_answer_keeps_the_text_that_came(world):
    hold(
        world,
        committed("u1", None),
        answer_begins("a1", "u1"),
        says("a1", "從前從前，有一"),
        said("a1", "從前"),
        added(message("a1", "assistant", {"type": "output_audio", "transcript": None}), "u1", event="done"),
        {"type": "conversation.item.truncated", "item_id": "a1", "content_index": 0, "audio_end_ms": 100},
    )
    assert turns(world) == [("user", SPOKEN), ("assistant", "從前從前，有一")]


def test_text_that_the_program_sends_is_on_the_side_of_the_person(world):
    in_response = {
        "type": "response.create",
        "response": {
            "conversation": "none",
            "input": [
                message("x", "user", {"type": "input_text", "text": "只問這一次"}, {"type": "input_audio", "audio": SOUND}),
                {"type": "item_reference", "id": "t1"},
            ],
        },
    }
    hold(
        world,
        added(message("t1", "user", {"type": "input_text", "text": "用打字的問題"}), None),
        says("a1", "回答"),
        # OpenAI refused another item, so it never becomes a part of the conversation.
        {"type": "error", "error": {"code": "invalid_value"}},
        sent=(
            in_response,
            {
                "type": "conversation.item.create",
                "item": message("bad", "user", {"type": "input_text", "text": "被拒絕"}),
            },
        ),
    )
    assert sorted(turns(world)) == sorted(
        [("user", f"只問這一次\n{SPOKEN}"), ("user", "用打字的問題"), ("assistant", "回答")]
    )


def test_a_function_call_and_its_result_are_one_short_line_each(world):
    call = {"id": "f1", "type": "function_call", "name": "get_weather", "call_id": "c1", "arguments": ""}
    output = {"id": "f2", "type": "function_call_output", "call_id": "c1", "output": "晴" * 5000}
    hold(
        world,
        committed("u1", None),
        added(call, "u1"),
        added({**call, "arguments": '{"city":"台北"}'}, "u1", event="done"),
        added(output, "f1"),
    )
    spoken, called, result = turns(world)
    assert spoken == ("user", SPOKEN)
    assert called == ("assistant", '[呼叫工具 get_weather] {"city":"台北"}')
    assert result[0] == "tool" and result[1].startswith("[工具結果] 晴晴") and len(result[1]) < 250


def test_the_model_of_the_log_is_the_one_that_answered(world):
    world.check(realtime=(REALTIME_OPENROUTER, REALTIME), choice="automatic")
    hold(world, committed("u1", None), model="vcr-auto")
    assert [log["model"] for log in logs(world)] == [REALTIME]


# Who gets a log.


def test_a_sitting_with_prompt_logging_off_stores_nothing(world):
    world.repo.update_class_session(world.klass["id"], world.session["id"], prompt_logging_enabled=False)
    hold(world, committed("u1", None), answer_begins("a1", "u1"), said("a1", "秘密的話"))
    assert logs(world) == []
    assert "秘密的話" not in str(world.api.logger.entries)


def test_a_personal_key_always_gets_a_log_that_only_its_holder_reads(world):
    key = world.personal_key(realtime=(REALTIME,))
    hold(world, committed("u1", None), answer_begins("a1", "u1"), said("a1", "你好"), key=key)
    [log] = world.repo.list_personal_prompt_logs(
        world.teacher["id"], api_endpoints=endpoints_of_resource_type("voice")
    )
    assert (log["model"], log["response_preview"]) == (REALTIME, "你好")
    assert logs(world) == []
    assert world.repo.get_personal_prompt_log(world.student["id"], log["id"]) is None


def test_captions_still_belong_to_speech_to_text(world):
    with world.open(CAPTIONS) as ws:
        world.upstream()
        ws.close()
        wait_for(lambda: len(logs(world, "transcript")) == 1)
    assert logs(world) == []


# However the conversation ends.


@pytest.mark.parametrize(
    "end", [ConnectionClosedError(Close(4000, "session_expired"), None), ConnectionClosedError(None, None), None]
)
def test_a_conversation_that_openai_ends_keeps_its_text(world, end):
    with world.open(REALTIME) as ws:
        world.upstream().emit(committed("u1", None), answer_begins("a1", "u1"), says("a1", "說到一"), end)
        for _ in range(3):
            ws.receive_json()
        assert ws.receive_json()["type"] == "error"
        wait_for(lambda: world.slots_in_use() == 0)
    assert turns(world) == [("user", SPOKEN), ("assistant", "說到一")]


def test_a_cancelled_request_keeps_its_text(world):
    with world.open(REALTIME) as ws:
        world.upstream().emit(committed("u1", None))
        ws.receive_json()
    # The test client cancels the request when the block ends.
    wait_for(lambda: world.slots_in_use() == 0)
    assert turns(world) == [("user", SPOKEN)]


def test_a_conversation_that_never_started_has_no_log(world):
    world.openai.connect_error = OSError("connection refused")
    with world.open(REALTIME) as ws:
        ws.receive_json()
        wait_for(lambda: world.slots_in_use() == 0)
    assert logs(world) == []


def test_a_log_that_cannot_be_written_changes_nothing_for_the_student(world, monkeypatch):
    def broken(**_kwargs):
        raise RuntimeError("database is down")

    monkeypatch.setattr(world.repo, "log_prompt", broken)
    with world.open(REALTIME) as ws:
        world.upstream().emit(committed("u1", None), None)
        ws.receive_json()
        assert ws.receive_json()["error"]["code"] == "upstream_unavailable"
        wait_for(lambda: world.slots_in_use() == 0)


def test_events_of_a_strange_shape_do_not_end_the_conversation(world):
    strange = [
        {"type": "conversation.item.added", "item": "text"},
        {"type": "conversation.item.added", "item": {"id": ["x"], "type": "message", "content": 3}},
        {"type": "conversation.item.added", "item": {"id": "m", "type": "message", "role": 4, "content": [None, {}]}},
        {"type": "input_audio_buffer.committed", "item_id": {"a": 1}},
        {"type": "response.output_text.delta", "item_id": "a0", "content_index": [], "delta": 5},
        {"type": "response.output_text.delta", "item_id": "a0", "content_index": "0", "delta": "x"},
        {"type": "response.output_text.done", "item_id": "a0", "content_index": 0, "text": ["x"]},
        {"type": ["x"]},
        added(message("u1", "user", {"type": "input_text", "text": "half \ud800 emoji"}), None),
    ]
    sent = ({"type": "response.create", "response": 1}, {"type": "response.create", "response": {"input": [7]}})
    hold(world, *strange, sent=sent)
    assert turns(world) == [("user", "half ? emoji")]


# No sound and no key.


def test_no_sound_and_no_key_in_the_log(world, caplog):
    with caplog.at_level(logging.DEBUG):
        hold(
            world,
            committed("u1", None),
            added(message("u1", "user", {"type": "input_audio", "audio": SOUND}), None),
            answer_begins("a1", "u1"),
            {"type": "response.output_audio.delta", "item_id": "a1", "content_index": 0, "delta": SOUND},
            added(message("a1", "assistant", {"type": "output_audio", "audio": SOUND, "transcript": "好"}), "u1", event="done"),
            sent=({"type": "input_audio_buffer.append", "audio": SOUND},),
        )
    assert turns(world) == [("user", SPOKEN), ("assistant", "好")]
    with world.repo._connect() as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM prompt_logs").fetchall()]
    everything = str(rows) + caplog.text + str(world.api.logger.entries)
    assert SOUND[:40] not in everything
    assert OPENAI_KEY not in everything
