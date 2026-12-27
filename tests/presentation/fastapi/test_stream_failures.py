"""A chat or Responses stream that fails says so (VC-711).

VS Code Copilot shows no text for some failed streams, so it still gets the reason as a reply.
Every test enters at the HTTP entrance of the whole router. Only the upstream HTTP is faked.
"""

import json
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from presentation.fastapi.test_vcr_auto_walk import _BytesStream, _chat_chunk, _Harness, _model, _text_shelf
from src.domain.errors import UpstreamBusyError
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID
from src.infrastructure.config import ProviderSettings
from src.infrastructure.gateways.anthropic_gateway import AnthropicGateway

REASON = "invalid image data: unexpected EOF"
REFUSAL = json.dumps({"error": {"message": REASON}}).encode()
COPILOT = {"User-Agent": "GitHubCopilotChat/0.62.0"}
OTHER_PROGRAM = {"User-Agent": "OpenAI/Python 2.44.0"}
CHAT = ("/v1/chat/completions", {"messages": [{"role": "user", "content": "這是什麼？"}]}, _chat_chunk("m"))
RESPONSES = (
    "/v1/responses",
    {"input": "這是什麼？"},
    b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"hi"}\n\n',
)
both_calls = pytest.mark.parametrize("call", [CHAT, RESPONSES], ids=["chat", "responses"])


@pytest.fixture
def harness(tmp_path):
    harness = _Harness(tmp_path)
    harness.set_models(_text_shelf())
    return harness


def _send(harness: _Harness, call: tuple, upstream: _BytesStream, program: dict[str, str]) -> httpx.Response:
    path, body, _first_text = call
    harness.ollama._client.stream = MagicMock(return_value=upstream)
    client = TestClient(harness.app, raise_server_exceptions=False)
    return client.post(
        path, headers={**harness.headers, **program}, json={**body, "model": VCR_AUTO_MODEL_ID, "stream": True}
    )


def _events(response: httpx.Response) -> list[dict]:
    lines = [line[5:].strip() for line in response.text.splitlines() if line.startswith("data:")]
    return [json.loads(line) for line in lines if line != "[DONE]"]


@both_calls
def test_a_refusal_before_any_text_has_a_real_error_status(harness, call):
    response = _send(harness, call, _BytesStream([REFUSAL], status_code=400), OTHER_PROGRAM)

    assert response.status_code == 400
    assert response.json()["error"]["message"] == REASON
    assert response.json()["error"]["type"] == "invalid_request_error"


@both_calls
def test_copilot_still_reads_the_reason_as_a_reply(harness, call):
    response = _send(harness, call, _BytesStream([REFUSAL], status_code=400), COPILOT)

    assert response.status_code == 200
    assert REASON in response.text
    assert all(event.get("error") is None and event.get("type") != "error" for event in _events(response))


@both_calls
def test_a_failure_after_some_text_ends_the_stream_with_an_error(harness, call):
    broken = _BytesStream([call[2]], error=httpx.ReadError("connection lost"))

    response = _send(harness, call, broken, OTHER_PROGRAM)

    assert response.status_code == 200
    first, *_rest, last = _events(response)
    assert "hi" in json.dumps(first)
    assert "connection lost" in last["error"]["message"]
    assert '"finish_reason": "stop"' not in response.text
    assert "response.completed" not in response.text


@both_calls
def test_copilot_reads_a_failure_after_some_text_as_a_reply(harness, call):
    broken = _BytesStream([call[2]], error=httpx.ReadError("connection lost"))

    response = _send(harness, call, broken, COPILOT)

    assert response.status_code == 200
    assert "hi" in response.text
    assert "connection lost" in response.text
    assert all(event.get("error") is None and event.get("type") != "error" for event in _events(response))


@pytest.mark.parametrize(("code", "status"), [(400, 400), (None, 502), ("invalid_image", 400), ("image_service_down", 502), ({"id": 1}, 502)])
def test_a_chat_error_inside_a_started_upstream_stream_is_an_error_too(harness, code, status):
    """Some providers send HTTP 200 first, and the refusal as the first event of the stream."""
    inline = f"data: {json.dumps({'error': {'message': REASON, 'code': code}})}\n\n".encode()

    response = _send(harness, CHAT, _BytesStream([inline]), OTHER_PROGRAM)

    assert response.status_code == status
    assert response.json()["error"]["message"] == REASON


def test_copilot_reads_a_chat_error_inside_a_started_upstream_stream(harness):
    inline = f"data: {json.dumps({'error': REASON})}\n\n".encode()

    response = _send(harness, CHAT, _BytesStream([inline]), COPILOT)

    assert response.status_code == 200
    assert _events(response)[1]["choices"][0]["delta"]["content"] == REASON


@both_calls
@pytest.mark.parametrize("program", [COPILOT, OTHER_PROGRAM], ids=["copilot", "other"])
def test_a_stream_that_works_reaches_every_program(harness, call, program):
    response = _send(harness, call, _BytesStream([call[2], b"data: [DONE]\n\n"]), program)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "hi" in response.text
    assert response.text.endswith("data: [DONE]\n\n")


@pytest.mark.parametrize(
    "event",
    [
        {"type": "response.failed", "response": {"error": {"code": "invalid_image", "message": REASON}}},
        {"type": "error", "code": "invalid_image", "message": REASON, "param": None},
        {"type": "error", "error": {"type": "invalid_request_error", "message": REASON}},
        {"error": {"code": 400, "message": REASON}},
    ],
    ids=["failed", "flat", "nested", "bare"],
)
@pytest.mark.parametrize("after_text", [False, True])
def test_a_responses_failure_event_of_the_provider_is_an_error(harness, event, after_text):
    """The LangChain client does not raise for each of these events, so the router gives the error itself."""
    chunks = [RESPONSES[2]] * after_text + [f"data: {json.dumps(event)}\n\n".encode()]

    response = _send(harness, RESPONSES, _BytesStream(chunks), OTHER_PROGRAM)

    error = _events(response)[-1]["error"] if after_text else response.json()["error"]
    assert response.status_code == (200 if after_text else 400)
    assert error["message"] == REASON
    assert harness.logs() == []


def test_copilot_gets_a_responses_failure_event_as_the_provider_sent_it(harness):
    event = {"type": "response.failed", "response": {"error": {"code": "server_error", "message": REASON}}}

    response = _send(harness, RESPONSES, _BytesStream([f"data: {json.dumps(event)}\n\n".encode()]), COPILOT)

    assert response.status_code == 200
    assert _events(response) == [event]


CLAUDE = "anthropic@claude-test"
CLAUDE_STARTS = {"type": "message_start", "message": {"id": "msg_1", "model": "claude-test", "usage": {"input_tokens": 1}}}
CLAUDE_FAILS = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}


@both_calls
@pytest.mark.parametrize("program", [COPILOT, OTHER_PROGRAM], ids=["copilot", "other"])
def test_a_claude_reply_that_fails_midway_is_a_reply_only_for_copilot(harness, call, program):
    claude = AnthropicGateway(
        ProviderSettings(name="anthropic", base_url="https://anthropic.test/v1", api_key="key", max_concurrent_per_key=1)
    )
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in (CLAUDE_STARTS, CLAUDE_FAILS))
    claude._client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: httpx.Response(200, text=body)))
    harness.gateway.gateways["anthropic"] = claude
    harness.set_models([_model(CLAUDE)])

    response = _send(harness, call, _BytesStream([]), program)

    assert response.status_code == (200 if program is COPILOT else 529)
    assert "Overloaded" in response.text
    ends_as_a_reply = "response.completed" in response.text or '"finish_reason": "stop"' in response.text
    assert ends_as_a_reply == (program is COPILOT)
    assert claude._pool.in_flight_snapshot() == [0]


ROLE = {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]}
INLINE_CHAT = {"error": {"code": "invalid_image", "message": REASON}}
INLINE_RESPONSES = {"type": "response.failed", "response": {"error": {"code": "invalid_image", "message": REASON}}}
COMMENT = b": PROCESSING\n\n"


def _event(payload: dict) -> bytes:
    return f"data: {json.dumps(payload)}\n\n".encode()


@pytest.mark.parametrize(
    ("call", "chunks"),
    [
        pytest.param(CHAT, [COMMENT, COMMENT, _event(INLINE_CHAT)], id="chat-comments"),
        pytest.param(CHAT, [_event(ROLE), _event(INLINE_CHAT)], id="chat-role"),
        pytest.param(RESPONSES, [COMMENT, _event(INLINE_RESPONSES)], id="responses-comment"),
        pytest.param(
            RESPONSES,
            [_event({"type": "response.created"}), _event({"type": "response.in_progress"}), _event(INLINE_RESPONSES)],
            id="responses-created",
        ),
        pytest.param(
            RESPONSES,
            [
                _event({"type": "response.created"}),
                _event({"type": "response.output_item.added", "item": {"type": "reasoning", "id": "rs_1", "summary": []}}),
                _event({"type": "response.reasoning_summary_part.added", "part": {"type": "summary_text", "text": ""}}),
                _event(INLINE_RESPONSES),
            ],
            id="responses-empty-reasoning",
        ),
    ],
)
def test_a_refusal_after_events_without_output_has_a_real_error_status(harness, call, chunks):
    response = _send(harness, call, _BytesStream(chunks), OTHER_PROGRAM)

    assert response.status_code == 400
    assert response.json()["error"]["message"] == REASON


def test_events_without_output_do_not_wait_too_long(harness, monkeypatch):
    monkeypatch.setattr("src.presentation.fastapi.streaming._MAX_HOLD_SECONDS", 0)

    response = _send(harness, CHAT, _BytesStream([COMMENT, _event(INLINE_CHAT)]), OTHER_PROGRAM)

    assert response.status_code == 200
    assert response.text.startswith(COMMENT.decode())
    assert _events(response)[-1]["error"]["message"] == REASON


@pytest.mark.parametrize(
    ("call", "chunks"),
    [
        (CHAT, [COMMENT, _event(ROLE), CHAT[2], b"data: [DONE]\n\n"]),
        (RESPONSES, [COMMENT, _event({"type": "response.created"}), RESPONSES[2], _event({"type": "response.completed"})]),
        (RESPONSES, [_event({"type": "response.created"})]),
    ],
    ids=["chat", "responses", "no-output"],
)
def test_every_program_gets_the_same_events_in_the_same_order(harness, call, chunks):
    copilot, other = (_send(harness, call, _BytesStream(chunks), program) for program in (COPILOT, OTHER_PROGRAM))

    assert other.status_code == 200
    assert other.content == copilot.content
    assert COMMENT not in chunks or COMMENT in other.content


@both_calls
@pytest.mark.parametrize(
    ("failure", "status"),
    [(httpx.ConnectError("no route"), 503), (RuntimeError("boom"), 500), (UpstreamBusyError(), 503)],
    ids=["transport", "unexpected", "busy"],
)
def test_a_failure_with_no_upstream_answer_has_the_status_of_a_call_without_a_stream(harness, call, failure, status):
    response = _send(harness, call, _BytesStream([], error=failure), OTHER_PROGRAM)

    assert response.status_code == status
    assert response.json()["error"]["message"]
    assert "boom" not in response.text
