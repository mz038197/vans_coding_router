"""What a student's program may set in a Voice Conversation, and what the router refuses (ADR 0118)."""

from __future__ import annotations

import json
import re

import pytest

from voice_conversation_fakes import CAPTIONS, REALTIME, VoiceWorld, read_failure, response_done, wait_for

CHINESE = re.compile(r"[\u4e00-\u9fff]")
CLEAR = {"type": "input_audio_buffer.clear"}
IMAGE = "data:image/png;base64,AAAA"
ROUTER_TRUNCATION = {
    "type": "retention_ratio",
    "retention_ratio": 0.8,
    "token_limits": {"post_instructions": 8000},
}


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        world.check(realtime=(REALTIME,), choice="picked")
        yield world


def _session(**settings) -> dict:
    return {"type": "session.update", "session": {"type": "realtime", **settings}}


def _response(**settings) -> dict:
    return {"type": "response.create", "response": settings}


def _item(**item) -> dict:
    return {"type": "conversation.item.create", "item": item}


def _user(*parts: dict) -> dict:
    return _item(type="message", role="user", content=list(parts))


def _speech_detection(**settings) -> dict:
    return _session(audio={"input": {"turn_detection": {"type": "server_vad", **settings}}})


def _finish_the_answer(ws, upstream) -> None:
    """At the end, the router waits for the usage of an answer that the program asked for."""
    upstream.emit(response_done())
    ws.receive_json()


def _sent_after(world, message: dict | str | bytes, model: str = REALTIME) -> tuple[list[dict], list[dict]]:
    """Send one message, then a harmless one. What OpenAI got, and what the program got."""
    answers = []
    with world.open(model) as ws:
        upstream = world.upstream()
        if isinstance(message, bytes):
            ws.send_bytes(message)
        else:
            ws.send_text(message if isinstance(message, str) else json.dumps(message))
        ws.send_text(json.dumps(CLEAR))
        wait_for(lambda: upstream.events()[-1] == CLEAR)
        upstream.emit({"type": "input_audio_buffer.cleared"})
        while (answer := ws.receive_json())["type"] != "input_audio_buffer.cleared":
            answers.append(answer)
        _finish_the_answer(ws, upstream)
    # Without the router's own settings at the start and the harmless event at the end.
    sent = upstream.events()[1:-1]
    for event in sent:
        # The router gives each request for an answer an id of its own.
        if event["type"] == "response.create":
            assert event.pop("event_id").startswith("vcr_")
    return sent, answers


def _assert_refused(world, message: dict | str | bytes, param: str | None) -> dict:
    sent, answers = _sent_after(world, message)
    assert sent == []
    assert [answer["type"] for answer in answers] == ["error"]
    error = answers[0]["error"]
    assert error["type"] == "invalid_request_error"
    assert error["param"] == param
    assert CHINESE.search(error["message"])
    assert param is None or param in error["message"]
    return error


# Each refused setting, and a similar one that goes to OpenAI as it is.

FUNCTION = {
    "type": "function",
    "name": "turn_on_light",
    "description": "開燈",
    "parameters": {"type": "object", "properties": {"room": {"type": "string"}}},
}
MCP = {"type": "mcp", "server_label": "files", "server_url": "https://example.com/mcp"}
CAPTIONS_ON = {"model": "gpt-transcribe", "languages": ["zh"]}

PAIRS = {
    "session type": (
        {"type": "session.update", "session": {"type": "transcription"}},
        "session.type",
        _session(),
    ),
    "session tools": (_session(tools=[FUNCTION, MCP]), "session.tools[1].type", _session(tools=[FUNCTION])),
    "response tools": (_response(tools=[MCP]), "response.tools[0].type", _response(tools=[FUNCTION])),
    "tool with a server": (
        _session(tools=[{**FUNCTION, "server_url": "https://example.com"}]),
        "session.tools[0].server_url",
        _session(tools=[]),
    ),
    "session tool_choice": (
        _session(tool_choice={"type": "mcp", "server_label": "files"}),
        "session.tool_choice.type",
        _session(tool_choice={"type": "function", "name": "turn_on_light"}),
    ),
    "response tool_choice": (
        _response(tool_choice={"type": "mcp", "server_label": "files"}),
        "response.tool_choice.type",
        _response(tool_choice="required"),
    ),
    "session prompt": (_session(prompt={"id": "pmpt_1"}), "session.prompt", _session(instructions="你是導遊")),
    "response prompt": (
        _response(prompt={"id": "pmpt_1", "variables": {"photo": {"type": "input_image", "image_url": IMAGE}}}),
        "response.prompt",
        _response(prompt=None, instructions="用一句話回答"),
    ),
    "session tracing": (_session(tracing="auto"), "session.tracing", _session(tracing=None)),
    "response tracing": (_response(tracing="auto"), "response.tracing", _response(metadata={"topic": "math"})),
    "idle_timeout_ms": (
        _speech_detection(idle_timeout_ms=5000),
        "session.audio.input.turn_detection.idle_timeout_ms",
        _speech_detection(idle_timeout_ms=None, silence_duration_ms=5000, threshold=0.7, prefix_padding_ms=300),
    ),
    "response idle_timeout_ms": (
        _response(audio={"input": {"turn_detection": {"type": "server_vad", "idle_timeout_ms": 5000}}}),
        "response.audio.input",
        _response(audio={"output": {"voice": "marin", "format": {"type": "audio/pcmu"}}}),
    ),
    "captions": (
        _session(audio={"input": {"transcription": {**CAPTIONS_ON, "speakers": 2}}}),
        "session.audio.input.transcription.speakers",
        _session(audio={"input": {"transcription": CAPTIONS_ON}}),
    ),
    "session reasoning": (
        _session(reasoning={"effort": "high"}),
        "session.reasoning.effort",
        _session(reasoning={"effort": "low"}),
    ),
    "response reasoning": (
        _response(reasoning={"effort": "xhigh"}),
        "response.reasoning.effort",
        _response(reasoning={"effort": "minimal"}),
    ),
    "image": (
        _user({"type": "input_text", "text": "這是什麼？"}, {"type": "input_image", "image_url": IMAGE}),
        "item.content[1].type",
        _user({"type": "input_text", "text": "這是什麼？"}, {"type": "input_audio", "audio": "AAAA"}),
    ),
    "image in a part with no type": (
        _user({"image_url": IMAGE}),
        "item.content[0].type",
        _item(type="message", role="assistant", content=[{"type": "output_text", "text": "你好"}]),
    ),
    "image in a text part": (
        _user({"type": "input_text", "text": "看", "image_url": IMAGE}),
        "item.content[0].image_url",
        _user({"type": "input_text", "text": "image_url"}),
    ),
    "image in the result of a function": (
        _item(type="function_call_output", call_id="c1", output=[{"type": "input_image", "image_url": IMAGE}]),
        "item.output",
        _item(type="function_call_output", call_id="c1", output='{"ok":true}'),
    ),
    "item of a remote tool": (
        _item(type="mcp_approval_response", id="i1", approval_request_id="a1", approve=True),
        "item.type",
        _item(type="function_call", call_id="c1", name="turn_on_light", arguments="{}"),
    ),
    "input of one response": (
        _response(conversation="none", input=[{"type": "item_reference", "id": "item_1"}]),
        "response.input",
        _response(conversation="none", input=[], instructions="說早安"),
    ),
    "image in the input of one response": (
        _response(input=[_user({"type": "input_image", "image_url": IMAGE})["item"]]),
        "response.input",
        _response(output_modalities=["text"]),
    ),
    "truncation of one response": (_response(truncation="disabled"), "response.truncation", {"type": "response.create"}),
    "unknown session setting": (_session(temperature=0.8), "session.temperature", _session(parallel_tool_calls=True)),
    "unknown nested setting": (
        _session(audio={"output": {"voice": "marin", "quality": "hd"}}),
        "session.audio.output.quality",
        _session(audio={"output": {"voice": {"id": "voice_1"}, "speed": 1.2}}),
    ),
    "unknown field beside the settings": (
        {**_session(), "model": "gpt-realtime-2.1"},
        "model",
        {**_session(), "event_id": "mine"},
    ),
    "unknown event": (
        {"type": "session.close"},
        "type",
        {"type": "conversation.item.truncate", "item_id": "i1", "content_index": 0, "audio_end_ms": 1500},
    ),
    "event type that is not a text": ({"type": ["session.update"]}, "type", {"type": "response.cancel"}),
    "settings that are not an object": (
        {"type": "session.update", "session": [{"tracing": "auto"}]},
        "session",
        _session(audio={"input": {"noise_reduction": {"type": "near_field"}, "turn_detection": None}}),
    ),
    "limit that is not a number": (
        _session(max_output_tokens="many"),
        "session.max_output_tokens",
        _session(max_output_tokens=2048),
    ),
    "limit below zero": (_response(max_output_tokens=-1), "response.max_output_tokens", _response(max_output_tokens=1)),
    "truncation below zero": (
        _session(truncation={**ROUTER_TRUNCATION, "token_limits": {"post_instructions": -1}}),
        "session.truncation.token_limits.post_instructions",
        _session(truncation={**ROUTER_TRUNCATION, "token_limits": {"post_instructions": 4000}}),
    ),
}


@pytest.mark.parametrize(("event", "param"), [pair[:2] for pair in PAIRS.values()], ids=PAIRS)
def test_a_refused_setting_gives_an_error_and_the_conversation_goes_on(world, event, param):
    _assert_refused(world, event, param)


@pytest.mark.parametrize("event", [pair[2] for pair in PAIRS.values()], ids=PAIRS)
def test_a_similar_allowed_setting_goes_to_openai(world, event):
    assert _sent_after(world, event) == ([event], [])


def test_an_official_example_goes_to_openai(world):
    event = _session(
        instructions="你是友善的英文老師",
        output_modalities=["audio"],
        tools=[FUNCTION],
        tool_choice="auto",
        audio={
            "input": {
                "format": {"type": "audio/pcm", "rate": 24000},
                "turn_detection": {
                    "type": "semantic_vad",
                    "eagerness": "low",
                    "create_response": True,
                    "interrupt_response": True,
                },
            },
            "output": {"format": {"type": "audio/pcm", "rate": 24000}, "voice": "marin", "speed": 1.0},
        },
    )
    assert _sent_after(world, event) == ([event], [])


def test_the_error_names_the_event_of_the_program(world):
    error = _assert_refused(world, {**_session(tracing="auto"), "event_id": "mine"}, "session.tracing")
    assert error["event_id"] == "mine"


# The model stays the same.


@pytest.mark.parametrize("make", [_session, _response])
def test_another_model_is_refused(world, make):
    param = "session.model" if make is _session else "response.model"
    _assert_refused(world, make(model="gpt-realtime-2.1-mini", instructions="hi"), param)


@pytest.mark.parametrize("make", [_session, _response])
@pytest.mark.parametrize("name", ["gpt-realtime-2.1", REALTIME])
def test_the_model_in_use_is_not_another_model(world, make, name):
    assert _sent_after(world, make(model=name, instructions="hi")) == ([make(instructions="hi")], [])


def test_vcr_auto_is_the_model_in_use_when_the_address_names_it(world):
    world.check(realtime=(REALTIME,), choice="automatic")
    sent, answers = _sent_after(world, _session(model="vcr-auto"), model="vcr-auto")
    assert (sent, answers) == ([_session()], [])


# The limits of the router.


@pytest.mark.parametrize("make", [_session, _response])
@pytest.mark.parametrize(("asked", "sent"), [(500, 500), (2049, 2048), (4096, 2048), ("inf", 2048), (None, 2048)])
def test_a_response_has_at_most_2048_tokens(world, make, asked, sent):
    assert _sent_after(world, make(max_output_tokens=asked)) == ([make(max_output_tokens=sent)], [])


@pytest.mark.parametrize(
    ("asked", "sent"),
    [
        ("auto", ROUTER_TRUNCATION),
        ("disabled", ROUTER_TRUNCATION),
        (None, ROUTER_TRUNCATION),
        (
            {"type": "retention_ratio", "retention_ratio": 0.5},
            {"type": "retention_ratio", "retention_ratio": 0.5, "token_limits": {"post_instructions": 8000}},
        ),
        ({**ROUTER_TRUNCATION, "token_limits": None}, ROUTER_TRUNCATION),
        ({**ROUTER_TRUNCATION, "token_limits": {"post_instructions": 8001}}, ROUTER_TRUNCATION),
    ],
)
def test_the_program_cannot_raise_or_remove_the_limit_of_the_conversation(world, asked, sent):
    assert _sent_after(world, _session(truncation=asked)) == ([_session(truncation=sent)], [])


# Messages that the router cannot check.


@pytest.mark.parametrize(
    "message",
    ["hello", "[]", '"session.update"', "null", '{"type":"response.create"', '{"type":NaN}',
        '{"type":"session.update","session":{"audio":{"output":{"speed":1e999}}}}',
        "[" * 200_000,
        b"\x00\x01"],
    ids=["text", "list", "string", "null", "cut off", "not a number", "too large", "deep", "binary"],
)
def test_a_message_that_is_not_a_json_object_is_refused(world, message):
    _assert_refused(world, message, None)


def test_a_binary_message_with_a_good_event_is_refused_too(world):
    _assert_refused(world, json.dumps({"type": "response.create"}).encode(), None)


def test_openai_gets_only_the_value_that_the_router_checked(world):
    twice = '{"type":"response.create","response":{"max_output_tokens":4096,"max_output_tokens":100}}'
    with world.open(REALTIME) as ws:
        ws.send_text(twice)
        upstream = world.upstream()
        wait_for(lambda: len(upstream.sent) == 2)
        _finish_the_answer(ws, upstream)
    assert upstream.sent[1].startswith('{"type":"response.create","response":{"max_output_tokens":100},"event_id":"vcr_')


def test_a_broken_character_does_not_end_the_conversation(world):
    event = '{"type":"session.update","session":{"instructions":"\\ud800"}}'
    with world.open(REALTIME) as ws:
        ws.send_text(event)
        upstream = world.upstream()
        wait_for(lambda: len(upstream.sent) == 2)
    assert upstream.sent[1].encode("utf-8") == event.encode()


def test_a_broken_character_in_a_refused_field_does_not_end_the_conversation(world):
    _assert_refused(world, '{"type":"session.update","event_id":"\\ud800","session":{"\\ud800":1}}', "session.\ud800")


# A model that the teacher did not check, by its name.


def test_a_conversation_model_in_a_sitting_without_conversations_gives_the_reason(world):
    world.check(captions=(CAPTIONS,), choice="picked")
    with world.open(REALTIME) as ws:
        error, closed = read_failure(ws)
    assert (closed.code, closed.reason) == (1008, "voice_conversation_disabled")
    assert "沒有勾選語音對話（Realtime）的模型" in error["message"]


@pytest.mark.parametrize(
    ("model", "intent"), [(REALTIME, "transcription"), ("openai@gpt-realtime-whisper", None), (CAPTIONS, None)]
)
def test_captions_in_a_sitting_without_captions_keep_their_reason(world, model, intent):
    world.check(choice="picked")
    with world.open(model, intent=intent) as ws:
        _error, closed = read_failure(ws)
    assert closed.reason == "realtime_transcription_disabled"


def test_a_model_on_the_captions_shelf_gives_captions_whatever_its_name(world):
    world.check(captions=(REALTIME,), choice="picked")
    with world.open(REALTIME):
        assert world.upstream().url.endswith("?intent=transcription")
