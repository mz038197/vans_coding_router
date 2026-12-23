"""A Speech call with no response_format gets playable sound and its Content-Type (VC-518).

Every test enters at the HTTP entrance of the whole router. Only the upstream HTTP is faked,
also for the two public OpenRouter lists that fill the Audio Capability List.
"""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

import app as router_app
from presentation.fastapi.test_vcr_auto_walk import _Harness, _model, _provider
from src.application.audio_capability_list import AUDIO_LIST_REFRESH_INTERVAL_SEC, AudioCapabilityList
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID
from src.infrastructure.jobs.audio_capability_list_job import run_audio_capability_list_refresh

OPENAI = "openai@gpt-4o-mini-tts"
MP3 = "openrouter@inworld/inworld-tts-2"
WAV = "openrouter@google/gemini-2.5-flash-tts"
PCM = "openrouter@heygen/heygen-voice-1"
UNLISTED = "openrouter@vendor/new-tts"
SPEECH_PATH = "/v1/audio/speech"
SPEECH_LIST = "/v1/audio/speech/models"
TRANSCRIPTION_LIST = "/v1/audio/transcriptions/models"
SOUND = b"\x00\x01"


def _listed(model: str, formats) -> dict:
    """One entry in the shape that OpenRouter publishes; its one endpoint supports less."""
    parameters = {
        "voice": {"type": "unknown", "references": "excluded"},
        "response_format": formats,
        "speed": {"type": "range", "min": 0.5, "max": 2},
        "instructions": {"type": "unknown"},
    }
    fewer = {**parameters, "response_format": {"type": "enum", "values": ["pcm"]}}
    return {
        "id": model.partition("@")[2],
        "output_modalities": [{"type": "speech", "supported_parameters": parameters}],
        "endpoints": [{"output_modalities": [{"type": "speech", "supported_parameters": fewer}]}],
    }


def _enum(*values: str) -> dict:
    return {"type": "enum", "values": list(values)}


def _speech_list() -> list[dict]:
    return [
        _listed(MP3, _enum("pcm", "wav", "mp3")),
        _listed(WAV, _enum("pcm", "wav")),
        _listed(PCM, _enum("pcm")),
    ]


def _transcription_list() -> list[dict]:
    return [
        {
            "id": "openai/whisper-1",
            "output_modalities": [
                {
                    "type": "transcription",
                    "supported_parameters": {
                        "response_format": _enum("json"),
                        "keyterms": {"type": "array", "max_items": 100},
                    },
                }
            ],
        }
    ]


class _Upstream:
    """Fakes the HTTP of one provider. `lists` maps a list path to its reply."""

    def __init__(self, gateway):
        self.bodies: list[dict] = []
        self.list_calls: list[str] = []
        self.lists = {
            SPEECH_LIST: lambda: httpx.Response(200, json={"data": _speech_list()}),
            TRANSCRIPTION_LIST: lambda: httpx.Response(200, json={"data": _transcription_list()}),
        }
        gateway._client = httpx.AsyncClient(transport=httpx.MockTransport(self._handle))

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in self.lists:
            self.list_calls.append(path)
            reply = self.lists[path]()
            return await reply if asyncio.iscoroutine(reply) else reply
        assert path == SPEECH_PATH
        self.bodies.append(json.loads(request.content))
        return httpx.Response(200, content=SOUND)


class _Router:
    def __init__(self, tmp_path):
        self.harness = _Harness(tmp_path, cap=1, timeout=0.05)
        self.openai = _provider("openai", cap=1, timeout=0.05)
        self.harness.gateway.gateways = {"openai": self.openai, "openrouter": self.harness.openrouter}
        self.openai_upstream = _Upstream(self.openai)
        self.openrouter_upstream = _Upstream(self.harness.openrouter)
        self.capabilities = AudioCapabilityList(self.harness.openrouter, retry_delays_sec=())
        self.harness.api.audio_capabilities = self.capabilities
        self.shelve(OPENAI, MP3, WAV, PCM, UNLISTED)

    def shelve(self, *models: str) -> None:
        self.harness.set_models([_model(model, speechShelf=True) for model in models])
        # NULL 的課堂模型選擇同時接受直接指定的模型和 vcr-auto。
        with self.harness.repo._connect() as conn:
            conn.execute(
                self.harness.repo._sql("UPDATE class_sessions SET classroom_model_choice = NULL WHERE id = ?"),
                (self.harness.session["id"],),
            )

    @asynccontextmanager
    async def started(self):
        container = SimpleNamespace(
            archive_repo=None,
            llm_gateway=self.harness.gateway,
            portal_use_case=None,
            audio_capabilities=self.capabilities,
        )
        async with router_app.application_lifespan(container):
            yield self

    async def post(self, model: str, **fields) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.harness.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            return await http.post(
                SPEECH_PATH,
                headers=self.harness.headers,
                json={"model": model, "input": "你好", "voice": "nova", **fields},
            )

    async def sent_and_received(self, model: str, **fields) -> tuple[str | None, str]:
        """The response_format that went upstream, and the Content-Type that came back."""
        response = await self.post(model, **fields)
        assert response.status_code == 200
        assert response.content == SOUND
        upstream = self.openai_upstream if model.startswith("openai@") else self.openrouter_upstream
        return upstream.bodies[-1].get("response_format"), response.headers["content-type"]


@pytest.fixture
def router(tmp_path):
    return _Router(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (OPENAI, ("mp3", "audio/mpeg")),
        (MP3, ("mp3", "audio/mpeg")),
        (WAV, ("wav", "audio/wav")),
        (PCM, ("pcm", "audio/pcm")),
        (UNLISTED, ("mp3", "audio/mpeg")),
    ],
)
async def test_a_missing_format_becomes_the_first_one_that_the_model_supports(router: _Router, model, expected):
    async with router.started():
        assert await router.sent_and_received(model) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [OPENAI, UNLISTED])
@pytest.mark.parametrize(
    ("named", "content_type"),
    [("mp3", "audio/mpeg"), ("wav", "audio/wav"), ("opus", "audio/opus"), ("odd", "application/octet-stream")],
)
async def test_a_named_format_is_sent_as_before(router: _Router, model, named, content_type):
    # test_audio_speech_unused_parameters.py has the models whose formats the list names.
    async with router.started():
        assert await router.sent_and_received(model, response_format=named) == (named, content_type)


@pytest.mark.asyncio
async def test_the_other_fields_do_not_change(router: _Router):
    async with router.started():
        await router.post(WAV, speed=1.5, instructions="開心")
    assert router.openrouter_upstream.bodies == [
        {
            "model": "google/gemini-2.5-flash-tts",
            "input": "你好",
            "voice": "nova",
            "speed": 1.5,
            "instructions": "開心",
            "response_format": "wav",
        }
    ]


@pytest.mark.asyncio
async def test_vcr_auto_answers_with_the_format_of_the_model_that_answered(router: _Router):
    router.shelve(OPENAI, WAV)
    async with router.started():
        first = await router.post(VCR_AUTO_MODEL_ID)
        assert first.headers["content-type"] == "audio/mpeg"
        await router.openai._pool.acquire()
        second = await router.post(VCR_AUTO_MODEL_ID)
    assert second.headers["content-type"] == "audio/wav"
    assert [body["response_format"] for body in router.openai_upstream.bodies] == ["mp3"]
    assert [body["response_format"] for body in router.openrouter_upstream.bodies] == ["wav"]


@pytest.mark.asyncio
async def test_vcr_auto_that_waits_for_the_first_model_answers_with_its_format(router: _Router):
    router.shelve(WAV, OPENAI)
    router.harness.openrouter._pool._queue_timeout_sec = 5
    async with router.started():
        held = await router.harness.openrouter._pool.acquire()
        await router.openai._pool.acquire()
        call = asyncio.create_task(router.post(VCR_AUTO_MODEL_ID))
        await asyncio.sleep(0.05)
        await router.harness.openrouter._pool.release(held)
        response = await call
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"


@pytest.mark.asyncio
async def test_startup_fetches_each_list_once_and_a_call_fetches_none(router: _Router):
    async with router.started():
        await router.post(WAV)
        await router.post(MP3)
    assert sorted(router.openrouter_upstream.list_calls) == [SPEECH_LIST, TRANSCRIPTION_LIST]
    assert router.openai_upstream.list_calls == []


@pytest.mark.asyncio
async def test_a_first_fetch_that_fails_is_tried_again(router: _Router):
    replies = [httpx.Response(503), httpx.Response(200, json={"data": _speech_list()})]
    router.openrouter_upstream.lists[SPEECH_LIST] = lambda: replies.pop(0)
    router.capabilities._retry_delays_sec = (0,)
    async with router.started():
        assert await router.sent_and_received(WAV) == ("wav", "audio/wav")


async def _hang() -> httpx.Response:
    await asyncio.Event().wait()
    raise AssertionError("unreachable")


def _connection_error() -> httpx.Response:
    raise httpx.ConnectError("no route")


BAD_REPLIES = {
    "error status": lambda: httpx.Response(500, json={"error": {"message": "down"}}),
    "no connection": _connection_error,
    "cut JSON": lambda: httpx.Response(200, content=b'{"data": [{"id": "goo'),
    "not JSON": lambda: httpx.Response(200, text="<html>busy</html>"),
    "a JSON list": lambda: httpx.Response(200, json=["x"]),
    "null data": lambda: httpx.Response(200, json={"data": None}),
    "empty data": lambda: httpx.Response(200, json={"data": []}),
    "no usable entry": lambda: httpx.Response(200, json={"data": [None, {"id": 3}, {"id": "a/b"}]}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", BAD_REPLIES.values(), ids=BAD_REPLIES.keys())
async def test_a_bad_list_stops_neither_the_start_nor_a_call_and_keeps_the_last_copy(router: _Router, bad):
    good = router.openrouter_upstream.lists[SPEECH_LIST]
    router.openrouter_upstream.lists[SPEECH_LIST] = bad
    async with router.started():
        assert await router.sent_and_received(WAV) == ("mp3", "audio/mpeg")
        router.openrouter_upstream.lists[SPEECH_LIST] = good
        await router.capabilities.fill()
        assert await router.sent_and_received(WAV) == ("wav", "audio/wav")
        router.openrouter_upstream.lists[SPEECH_LIST] = bad
        await router.capabilities.fill()
        assert await router.sent_and_received(WAV) == ("wav", "audio/wav")


@pytest.mark.asyncio
async def test_a_bad_transcription_list_does_not_stop_the_speech_list(router: _Router):
    router.openrouter_upstream.lists[TRANSCRIPTION_LIST] = BAD_REPLIES["error status"]
    async with router.started():
        assert await router.sent_and_received(WAV) == ("wav", "audio/wav")


@pytest.mark.asyncio
async def test_a_list_that_never_answers_does_not_stop_the_start(router: _Router, monkeypatch):
    monkeypatch.setattr(router_app, "AUDIO_LIST_STARTUP_WAIT_SEC", 0.05)
    router.openrouter_upstream.lists[SPEECH_LIST] = _hang
    started = time.monotonic()
    async with router.started():
        assert await router.sent_and_received(WAV) == ("mp3", "audio/mpeg")
    assert time.monotonic() - started < 10


@pytest.mark.asyncio
async def test_an_unreadable_entry_keeps_the_last_copy_of_that_model_only(router: _Router):
    async with router.started():
        router.openrouter_upstream.lists[SPEECH_LIST] = lambda: httpx.Response(
            200,
            json={
                "data": [
                    {"id": WAV.partition("@")[2], "output_modalities": "broken"},
                    _listed(PCM, _enum("mp3", "pcm")),
                ]
            },
        )
        await router.capabilities.fill()
        assert await router.sent_and_received(WAV) == ("wav", "audio/wav")
        assert await router.sent_and_received(PCM) == ("mp3", "audio/mpeg")
        # MP3 has left the list, so it has no entry.
        assert await router.sent_and_received(MP3) == ("mp3", "audio/mpeg")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "formats",
    [{"type": "unknown"}, {"type": "new kind"}, {"type": "enum", "values": None}, _enum("opus"), None],
)
async def test_a_format_list_that_names_no_known_format_gives_mp3(router: _Router, formats):
    router.openrouter_upstream.lists[SPEECH_LIST] = lambda: httpx.Response(
        200, json={"data": [_listed(WAV, formats)]}
    )
    async with router.started():
        assert await router.sent_and_received(WAV) == ("mp3", "audio/mpeg")


@pytest.mark.asyncio
async def test_the_refresh_runs_again_after_each_interval(router: _Router):
    assert AUDIO_LIST_REFRESH_INTERVAL_SEC == 30 * 60
    upstream = router.openrouter_upstream
    upstream.lists[SPEECH_LIST] = BAD_REPLIES["error status"]
    refresh = asyncio.create_task(run_audio_capability_list_refresh(router.capabilities, interval_sec=0.01))
    try:
        async with asyncio.timeout(5):
            while upstream.list_calls.count(SPEECH_LIST) < 2:
                await asyncio.sleep(0.01)
            upstream.lists[SPEECH_LIST] = lambda: httpx.Response(200, json={"data": _speech_list()})
            while await router.sent_and_received(WAV) != ("wav", "audio/wav"):
                await asyncio.sleep(0.01)
    finally:
        refresh.cancel()


def _config(tmp_path) -> str:
    config = tmp_path / "router.yaml"
    config.write_text(
        "\n".join(
            [
                "database:",
                f'  path: "{(tmp_path / "router.db").as_posix()}"',
                f'  archive_dir: "{(tmp_path / "archive").as_posix()}"',
                "providers:",
                "  openrouter:",
                "    type: openai_compatible",
                '    base_url: "https://openrouter.test/v1"',
                "    enabled: true",
            ]
        ),
        encoding="utf-8",
    )
    return str(config)


@pytest.mark.asyncio
async def test_the_container_gives_its_calls_the_list_that_startup_fetched(tmp_path):
    container = router_app.build_container(request_timeout=1.0, config_path=_config(tmp_path))
    upstream = _Upstream(container.llm_gateway.gateways["openrouter"])
    async with router_app.application_lifespan(container):
        chunks = [
            chunk
            async for chunk in container.api_use_case.audio_speech_stream(
                {"model": WAV, "input": "你好", "voice": "Kore"}, None
            )
        ]
    assert chunks == [SOUND]
    assert upstream.bodies[0]["response_format"] == "wav"
