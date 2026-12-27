"""A chat or Responses stream that fails says so (VC-711).

VS Code Copilot shows no text for a failed stream, so it still gets the reason as a reply.
Every test enters at the HTTP entrance of the whole router. Only the upstream HTTP is faked.
"""

import json
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from presentation.fastapi.test_vcr_auto_walk import _BytesStream, _chat_chunk, _Harness, _text_shelf
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID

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


@pytest.mark.parametrize(("code", "status"), [(400, 400), (None, 502), ("bad_image", 502)])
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
def test_a_stream_that_works_reaches_every_program_unchanged(harness, call, program):
    response = _send(harness, call, _BytesStream([call[2], b"data: [DONE]\n\n"]), program)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "hi" in response.text
    assert response.text.endswith("data: [DONE]\n\n")
