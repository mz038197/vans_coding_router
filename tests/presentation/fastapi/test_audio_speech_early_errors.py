"""A Speech call that fails before its first sound has a real error status (VC-517).

Every test enters at the HTTP entrance of the whole router. Only the upstream HTTP is faked.
"""

import asyncio
import json
import logging

import httpx
import pytest

from presentation.fastapi.test_vcr_auto_walk import EXTRA_USAGE, _Harness, _model, _provider
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID

NAMED = "openai@gpt-4o-mini-tts"
LATER = "openrouter@vendor/tts"
SOUND = [b"\x00\x01", b"\x00\x02"]


class _Sound(httpx.AsyncByteStream):
    """An upstream body: its chunks, then an error, a wait that never ends, or a normal end."""

    def __init__(self, chunks: list[bytes], *, error: Exception | None = None, hangs: bool = False):
        self._chunks = chunks
        self._error = error
        self._hangs = hangs

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk
        if self._error is not None:
            raise self._error
        if self._hangs:
            await asyncio.Event().wait()


class _Upstream:
    """Fakes one provider's HTTP: each request takes the next reply, and the last one repeats."""

    def __init__(self, gateway):
        self.models: list[str] = []
        self.called = asyncio.Event()
        self.replies = [lambda: httpx.Response(200, stream=_Sound(SOUND))]
        gateway._client = httpx.AsyncClient(transport=httpx.MockTransport(self._handle))

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/audio/speech"
        self.models.append(json.loads(request.content)["model"])
        self.called.set()
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        result = reply()
        return await result if asyncio.iscoroutine(result) else result


class _Speech:
    def __init__(self, tmp_path, *, cap: int = 1):
        self.harness = _Harness(tmp_path, cap=cap, timeout=0.05)
        self.openai = _provider("openai", cap=cap, timeout=0.05)
        self.harness.gateway.gateways["openai"] = self.openai
        self.first = _Upstream(self.openai)
        self.later = _Upstream(self.harness.openrouter)
        self.harness.set_models([_model(NAMED, speechShelf=True), _model(LATER, speechShelf=True)])
        # NULL 的課堂模型選擇同時接受直接指定的模型和 vcr-auto。
        with self.harness.repo._connect() as conn:
            conn.execute(
                self.harness.repo._sql("UPDATE class_sessions SET classroom_model_choice = NULL WHERE id = ?"),
                (self.harness.session["id"],),
            )

    async def post(self, model: str) -> httpx.Response:
        # raise_app_exceptions=False：未預期的例外也要看學生收到什麼。
        transport = httpx.ASGITransport(app=self.harness.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            return await http.post("/v1/audio/speech", headers=self.harness.headers, json=_body(model))

    def logged_models(self) -> list[str]:
        return [log["model"] for log in self.harness.logs()]


def _body(model: str) -> dict:
    return {"model": model, "input": "你好", "voice": "nova", "response_format": "mp3"}


@pytest.fixture
def speech(tmp_path):
    return _Speech(tmp_path)


both_models = pytest.mark.parametrize("model", [NAMED, VCR_AUTO_MODEL_ID])


@pytest.mark.asyncio
@both_models
async def test_an_upstream_400_before_the_sound_is_a_400(speech: _Speech, model: str):
    speech.first.replies = [lambda: httpx.Response(400, json={"error": {"message": "Unknown voice nova"}})]
    response = await speech.post(model)
    assert response.status_code == 400
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "error": {
            "message": "Unknown voice nova",
            "type": "invalid_request_error",
            "param": None,
            "code": None,
        }
    }
    assert speech.later.models == []
    assert speech.logged_models() == []


async def _start_then_disconnect(
    speech: _Speech, model: str, ready, *, spec_version: str = "2.3", send_blocks_after_sound: bool = False
) -> list[dict]:
    """Drive the ASGI app itself: the client sends its request, and leaves once ``ready()`` returns."""
    sent: list[dict] = []
    requested = False
    left = asyncio.Event()

    async def receive() -> dict:
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": json.dumps(_body(model)).encode(), "more_body": False}
        await ready(sent)
        left.set()
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)
        if send_blocks_after_sound and message.get("body"):
            # Like uvicorn: a full socket blocks the send, and a closed one drops it.
            await left.wait()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/audio/speech",
        "raw_path": b"/v1/audio/speech",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"test"),
            (b"content-type", b"application/json"),
            (b"authorization", speech.harness.headers["Authorization"].encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }
    await asyncio.wait_for(speech.harness.app(scope, receive, send), timeout=5)
    return sent


async def _never() -> httpx.Response:
    await asyncio.Event().wait()
    raise AssertionError("unreachable")


@pytest.mark.asyncio
@both_models
@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
@pytest.mark.parametrize(
    "silent_reply",
    [_never, lambda: httpx.Response(200, stream=_Sound([], hangs=True))],
    ids=["no reply yet", "reply without sound yet"],
)
async def test_a_client_that_leaves_before_the_sound_frees_the_slot(
    speech: _Speech, model: str, silent_reply, spec_version: str, caplog
):
    speech.first.replies = [silent_reply, lambda: httpx.Response(200, stream=_Sound(SOUND))]

    async def upstream_called(_sent: list[dict]) -> None:
        await speech.first.called.wait()

    with caplog.at_level(logging.ERROR):
        sent = await _start_then_disconnect(speech, model, upstream_called, spec_version=spec_version)

    assert [message["status"] for message in sent if message["type"] == "http.response.start"] != [200]
    assert caplog.records == []
    assert speech.logged_models() == []
    # The pool has one slot: the next call gets it only when the first call gave it back.
    after = await speech.post(NAMED)
    assert after.status_code == 200
    assert after.content == b"".join(SOUND)


@pytest.mark.asyncio
@both_models
async def test_a_client_that_leaves_during_the_sound_frees_the_slot(speech: _Speech, model: str, caplog):
    speech.first.replies = [
        lambda: httpx.Response(200, stream=_Sound(SOUND, hangs=True)),
        lambda: httpx.Response(200, stream=_Sound(SOUND)),
    ]

    async def sound_arrived(sent: list[dict]) -> None:
        while not any(message.get("body") for message in sent):
            await asyncio.sleep(0)

    with caplog.at_level(logging.ERROR):
        sent = await _start_then_disconnect(speech, model, sound_arrived)

    assert sent[0]["status"] == 200
    assert caplog.records == []
    after = await speech.post(NAMED)
    assert after.status_code == 200
    assert after.content == b"".join(SOUND)


@pytest.mark.asyncio
@both_models
async def test_a_client_that_leaves_while_the_router_sends_sound_frees_the_slot(speech: _Speech, model: str, caplog):
    """The router is inside ``send``, so nothing awaits the upstream when the client leaves."""
    speech.first.replies = [
        lambda: httpx.Response(200, stream=_Sound(SOUND * 100)),
        lambda: httpx.Response(200, stream=_Sound(SOUND)),
    ]

    async def sound_arrived(sent: list[dict]) -> None:
        while not any(message.get("body") for message in sent):
            await asyncio.sleep(0)

    with caplog.at_level(logging.ERROR):
        sent = await _start_then_disconnect(speech, model, sound_arrived, send_blocks_after_sound=True)

    assert sent[0]["status"] == 200
    assert caplog.records == []
    after = await speech.post(NAMED)
    assert after.status_code == 200
    assert after.content == b"".join(SOUND)
    assert caplog.records == []


@pytest.mark.asyncio
@both_models
@pytest.mark.parametrize("status", [401, 403])
async def test_an_upstream_auth_failure_is_a_502(speech: _Speech, model: str, status: int, caplog):
    speech.first.replies = [lambda: httpx.Response(status, json={"error": {"message": "Incorrect API key"}})]
    with caplog.at_level(logging.ERROR):
        response = await speech.post(model)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_authentication_error"
    assert "Incorrect API key" not in response.text
    # 一次失敗只通知操作者一次。
    assert len(caplog.records) == 1


@pytest.mark.asyncio
async def test_a_named_model_with_no_free_slot_is_a_503(speech: _Speech):
    await speech.openai._pool.acquire()
    response = await speech.post(NAMED)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_busy"
    assert speech.first.models == []


@pytest.mark.asyncio
async def test_vcr_auto_with_no_free_slot_on_any_model_is_a_503(speech: _Speech):
    await speech.openai._pool.acquire()
    await speech.harness.openrouter._pool.acquire()
    response = await speech.post(VCR_AUTO_MODEL_ID)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_busy"
    assert speech.first.models == speech.later.models == []


@pytest.mark.asyncio
@both_models
@pytest.mark.parametrize(
    ("error", "status"),
    [(httpx.ReadError("connection reset"), 503), (RuntimeError("private detail"), 500)],
)
async def test_a_reply_that_breaks_before_its_first_sound_is_an_error_status(
    speech: _Speech, model: str, error: Exception, status: int, caplog
):
    # 空的 chunk 不是聲音。
    speech.first.replies = [lambda: httpx.Response(200, stream=_Sound([b""], error=error))]
    with caplog.at_level(logging.ERROR, logger="src"):
        response = await speech.post(model)
    assert response.status_code == status
    assert response.json()["error"]["type"] == "server_error"
    assert "private detail" not in response.text
    assert len([record for record in caplog.records if record.name.startswith("src")]) == 1
    assert speech.logged_models() == []


@pytest.mark.asyncio
@both_models
async def test_a_failure_after_the_sound_started_stays_in_the_body(speech: _Speech, model: str):
    speech.first.replies = [
        lambda: httpx.Response(200, stream=_Sound(SOUND, error=RuntimeError("private detail")))
    ]
    response = await speech.post(model)
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    sound, _, event = response.content.partition(b"data: ")
    assert sound == b"".join(SOUND)
    assert json.loads(event)["error"]["message"] == "Internal server error"
    assert speech.later.models == []
    assert speech.logged_models() == []


@pytest.mark.asyncio
@both_models
async def test_a_successful_call_keeps_its_sound_and_its_prompt_log(speech: _Speech, model: str):
    response = await speech.post(model)
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.content == b"".join(SOUND)
    assert speech.logged_models() == [NAMED]


@pytest.mark.asyncio
async def test_vcr_auto_still_moves_on_when_the_first_model_is_full(speech: _Speech):
    await speech.openai._pool.acquire()
    response = await speech.post(VCR_AUTO_MODEL_ID)
    assert response.status_code == 200
    assert response.content == b"".join(SOUND)
    assert speech.later.models == ["vendor/tts"]
    assert speech.logged_models() == [LATER]


@pytest.mark.asyncio
async def test_vcr_auto_still_moves_on_after_exhaustion(speech: _Speech):
    speech.first.replies = [lambda: httpx.Response(402, text=EXTRA_USAGE)]
    response = await speech.post(VCR_AUTO_MODEL_ID)
    assert response.status_code == 200
    assert response.content == b"".join(SOUND)
    assert speech.logged_models() == [LATER]


@pytest.mark.asyncio
@both_models
async def test_a_reply_with_no_sound_at_all_is_still_an_empty_200(speech: _Speech, model: str):
    speech.first.replies = [lambda: httpx.Response(200, stream=_Sound([]))]
    response = await speech.post(model)
    assert response.status_code == 200
    assert response.content == b""
    assert speech.logged_models() == [NAMED]


@pytest.mark.asyncio
async def test_the_status_waits_for_the_first_sound(speech: _Speech):
    sound_may_start = asyncio.Event()

    class _Held(httpx.AsyncByteStream):
        async def __aiter__(self):
            await sound_may_start.wait()
            yield SOUND[0]
            await asyncio.Event().wait()

    speech.first.replies = [lambda: httpx.Response(200, stream=_Held())]

    async def observe(sent: list[dict]) -> None:
        await speech.first.called.wait()
        await asyncio.sleep(0.05)
        assert sent == []
        sound_may_start.set()
        while not any(message.get("body") for message in sent):
            await asyncio.sleep(0)

    sent = await _start_then_disconnect(speech, NAMED, observe)
    assert sent[0]["status"] == 200
    assert sent[1]["body"] == SOUND[0]
