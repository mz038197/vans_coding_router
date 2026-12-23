"""A File Transcription parameter that the model cannot use has a clear result (VC-520).

Every test enters at the HTTP entrance of the whole router. Only the upstream HTTP is faked,
also for the public OpenRouter list that says what each model supports.
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

import httpx
import pytest

from presentation.fastapi.test_audio_speech_default_format import TRANSCRIPTION_LIST, _enum, _Router
from presentation.fastapi.test_audio_transcription_hints import CREDIT, _Upstream
from presentation.fastapi.test_vcr_auto_walk import _model
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID

UNUSED_HEADER = "X-VCR-Unused-Parameters"
PATH = "/v1/audio/transcriptions"
OPENAI = "openai@gpt-transcribe"
FULL = "openrouter@elevenlabs/scribe-v3"
NO_WORDS = "openrouter@openai/whisper-large-v3"
JSON_ONLY = "openrouter@google/chirp-3"
UNKNOWN = "openrouter@vendor/unknown-values"
UNLISTED = "openrouter@vendor/new-stt"
WORDS = ["海盜店長", "點心店", "金幣"]
FORMAT_REFUSAL = ("response_format", "模型不支援指定的 response_format，請換一種格式")
STREAM_REFUSAL = ("stream", "模型不支援 stream，請拿掉 stream")
LANGUAGE_REFUSAL = ("languages", "language 和 languages 只能擇一使用")
KEYTERMS = {"type": "array", "max_items": 1000}


def _entry(model: str, **parameters) -> dict:
    return {
        "id": model.partition("@")[2],
        "output_modalities": [{"type": "transcription", "supported_parameters": parameters}],
    }


STT_MODELS = [
    _entry(FULL, response_format=_enum("json", "verbose_json"), keyterms=KEYTERMS),
    _entry(NO_WORDS, response_format=_enum("json", "verbose_json")),
    _entry(JSON_ONLY, response_format=_enum("json")),
    _entry(UNKNOWN, response_format={"type": "unknown"}, keyterms={"type": "unknown"}),
]


class _SttUpstream(_Upstream):
    """The fake HTTP side of one provider, with OpenRouter's public lists of audio models."""

    def __init__(self) -> None:
        super().__init__()
        self.models: list[dict] | None = STT_MODELS
        self.before_reply: Callable[[], Awaitable[None]] | None = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            if request.url.path != TRANSCRIPTION_LIST or self.models is None:
                return httpx.Response(503)
            return httpx.Response(200, json={"data": self.models})
        assert request.url.path == PATH
        if self.before_reply:
            await self.before_reply()
        return super().__call__(request)


class _SttRouter(_Router):
    def __init__(self, tmp_path) -> None:
        super().__init__(tmp_path)
        self.openai_stt = self._fake(self.openai)
        self.openrouter_stt = self._fake(self.harness.openrouter)
        self.shelve(OPENAI, FULL, NO_WORDS, JSON_ONLY, UNKNOWN, UNLISTED)

    @staticmethod
    def _fake(gateway) -> _SttUpstream:
        upstream = _SttUpstream()
        gateway._client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        return upstream

    def shelve(self, *models: str) -> None:
        self.harness.set_models([_model(model, speechTranscriptionShelf=True) for model in models])
        # NULL 的課堂模型選擇同時接受直接指定的模型和 vcr-auto。
        with self.harness.repo._connect() as conn:
            conn.execute(
                self.harness.repo._sql("UPDATE class_sessions SET classroom_model_choice = NULL WHERE id = ?"),
                (self.harness.session["id"],),
            )

    async def transcribe(self, model: str, **fields: str | list[str]) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.harness.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            return await http.post(
                PATH,
                headers=self.harness.headers,
                data={"model": model, **fields},
                files={"file": ("clip.wav", b"RIFFaudio", "audio/wav")},
            )

    def assert_refused(self, response: httpx.Response, param: str, message: str) -> None:
        assert response.status_code == 400
        assert response.json() == {
            "error": {
                "message": message,
                "type": "invalid_request_error",
                "param": param,
                "code": "invalid_request_body",
            }
        }
        assert UNUSED_HEADER not in response.headers
        assert self.openai_stt.requests == self.openrouter_stt.requests == []


@pytest.fixture
def router(tmp_path) -> _SttRouter:
    return _SttRouter(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["keywords", "keywords[]"])
async def test_words_that_the_model_cannot_use_are_removed_and_named(router: _SttRouter, name: str):
    async with router.started():
        response = await router.transcribe(NO_WORDS, **{name: WORDS})

    assert response.status_code == 200
    assert response.json() == {"text": "hello"}
    assert response.headers[UNUSED_HEADER] == "keywords"
    assert router.openrouter_stt.parts() == [("model", "openai/whisper-large-v3"), ("file", "RIFFaudio")]


@pytest.mark.asyncio
async def test_removed_words_and_several_languages_are_both_named(router: _SttRouter):
    async with router.started():
        response = await router.transcribe(NO_WORDS, languages=["zh", "en"], keywords=WORDS)

    assert response.status_code == 200
    assert response.headers[UNUSED_HEADER] == "keywords, languages"
    assert router.openrouter_stt.parts() == [("model", "openai/whisper-large-v3"), ("file", "RIFFaudio")]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [FULL, UNKNOWN, UNLISTED])
async def test_words_that_are_not_known_to_be_unusable_are_sent(router: _SttRouter, model: str):
    async with router.started():
        response = await router.transcribe(model, keywords=WORDS)

    assert response.status_code == 200
    assert UNUSED_HEADER not in response.headers
    assert router.openrouter_stt.values("keyterms[]") == WORDS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "named"), [(JSON_ONLY, "verbose_json"), (NO_WORDS, "srt"), (NO_WORDS, ["json", "srt"])]
)
async def test_a_named_format_that_the_model_cannot_give_is_a_400(router: _SttRouter, model: str, named):
    async with router.started():
        router.assert_refused(await router.transcribe(model, response_format=named, keywords=WORDS), *FORMAT_REFUSAL)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "named"),
    [(JSON_ONLY, "json"), (NO_WORDS, "verbose_json"), (UNKNOWN, "srt"), (UNLISTED, "srt"), (OPENAI, "srt")],
)
async def test_a_named_format_that_is_not_known_to_be_unusable_is_sent(router: _SttRouter, model: str, named: str):
    async with router.started():
        response = await router.transcribe(model, response_format=named)

    assert response.status_code == 200
    upstream = router.openai_stt if model == OPENAI else router.openrouter_stt
    assert upstream.values("response_format") == [named]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [FULL, UNLISTED])
@pytest.mark.parametrize("stream", ["true", "True", "1", "YES"])
async def test_openrouter_stream_is_a_400(router: _SttRouter, model: str, stream: str):
    async with router.started():
        router.assert_refused(await router.transcribe(model, stream=stream), *STREAM_REFUSAL)


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", ["false", "0", ""])
async def test_openrouter_accepts_a_false_stream(router: _SttRouter, stream: str):
    async with router.started():
        response = await router.transcribe(FULL, stream=stream)

    assert response.status_code == 200
    assert response.json() == {"text": "hello"}


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [OPENAI, VCR_AUTO_MODEL_ID])
async def test_openai_stream_is_unchanged(router: _SttRouter, model: str):
    router.openai_stt.body = 'data: {"type":"transcript.text.done","text":"hello"}\n\n'
    async with router.started():
        response = await router.transcribe(model, stream="1", keywords=WORDS, languages=["zh", "en"])

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == router.openai_stt.body
    assert UNUSED_HEADER not in response.headers
    assert router.openai_stt.values("stream") == ["true"]
    assert router.openai_stt.values("keywords") == WORDS


def _upstream_models(router: _SttRouter) -> list[str]:
    """The models that the router called on OpenRouter, in order."""
    known = [entry["id"] for entry in STT_MODELS]
    return [next(name for name in known if name.encode() in sent.content) for sent in router.openrouter_stt.requests]


@pytest.mark.asyncio
async def test_vcr_auto_leaves_out_the_models_that_cannot_give_the_named_format(router: _SttRouter):
    router.shelve(JSON_ONLY, NO_WORDS, FULL)
    async with router.started():
        response = await router.transcribe(VCR_AUTO_MODEL_ID, response_format="verbose_json", keywords=WORDS)

    assert response.status_code == 200
    assert response.headers[UNUSED_HEADER] == "keywords"
    assert _upstream_models(router) == ["openai/whisper-large-v3"]
    assert [log["model"] for log in router.harness.logs()] == [NO_WORDS]


@pytest.mark.asyncio
async def test_vcr_auto_stream_leaves_out_every_openrouter_model(router: _SttRouter):
    router.shelve(FULL, UNLISTED, OPENAI)
    router.openai_stt.body = 'data: {"type":"transcript.text.done","text":"hello"}\n\n'
    async with router.started():
        response = await router.transcribe(VCR_AUTO_MODEL_ID, stream="true")

    assert response.status_code == 200
    assert response.text == router.openai_stt.body
    assert router.openrouter_stt.requests == []
    assert len(router.openai_stt.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [{"stream": "true"}, {"response_format": "verbose_json"}])
async def test_vcr_auto_waits_for_the_first_model_that_is_not_left_out(router: _SttRouter, fields: dict):
    router.shelve(JSON_ONLY, OPENAI)
    router.openai._pool._queue_timeout_sec = 5
    async with router.started():
        await router.harness.openrouter._pool.acquire()
        held = await router.openai._pool.acquire()
        call = asyncio.create_task(router.transcribe(VCR_AUTO_MODEL_ID, **fields))
        await asyncio.sleep(0.05)
        await router.openai._pool.release(held)
        response = await call

    assert response.status_code == 200
    assert "hello" in response.text
    assert len(router.openai_stt.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("shelf", "fields", "refusal"),
    [
        ((JSON_ONLY, NO_WORDS), {"response_format": "srt"}, FORMAT_REFUSAL),
        ((FULL, UNLISTED), {"stream": "true"}, STREAM_REFUSAL),
        ((FULL, JSON_ONLY), {"stream": "true", "response_format": "verbose_json"}, STREAM_REFUSAL),
        ((JSON_ONLY, FULL), {"stream": "true", "response_format": "verbose_json"}, FORMAT_REFUSAL),
    ],
)
async def test_vcr_auto_with_no_model_left_is_a_400_about_the_first_model(router: _SttRouter, shelf, fields, refusal):
    router.shelve(*shelf)
    # A full pool does not change the result: the refusal comes before the walk.
    await router.harness.openrouter._pool.acquire()
    async with router.started():
        router.assert_refused(await router.transcribe(VCR_AUTO_MODEL_ID, **fields), *refusal)


@pytest.mark.asyncio
@pytest.mark.parametrize("shelf", [(OPENAI, JSON_ONLY), (JSON_ONLY, OPENAI), (JSON_ONLY, FULL), (FULL, JSON_ONLY)])
@pytest.mark.parametrize("fields", [{}, {"stream": "true"}, {"response_format": "verbose_json"}])
async def test_vcr_auto_language_refusal_does_not_depend_on_the_models_left_out(router: _SttRouter, shelf, fields):
    router.shelve(*shelf)
    async with router.started():
        response = await router.transcribe(VCR_AUTO_MODEL_ID, language="zh", languages="en", **fields)
        router.assert_refused(response, *LANGUAGE_REFUSAL)


@pytest.mark.asyncio
async def test_vcr_auto_leaves_out_no_model_for_words_and_names_what_the_answering_model_did_not_get(
    router: _SttRouter,
):
    router.shelve(NO_WORDS, OPENAI)
    async with router.started():
        first = await router.transcribe(VCR_AUTO_MODEL_ID, keywords=WORDS)
        router.openrouter_stt.status, router.openrouter_stt.body = 402, CREDIT
        second = await router.transcribe(VCR_AUTO_MODEL_ID, keywords=WORDS)

    assert first.headers[UNUSED_HEADER] == "keywords"
    assert second.status_code == 200
    assert UNUSED_HEADER not in second.headers
    assert len(router.openrouter_stt.requests) == 2
    assert router.openai_stt.values("keywords") == WORDS


@pytest.mark.asyncio
async def test_a_list_refresh_during_the_walk_does_not_change_the_checked_requests(router: _SttRouter):
    router.shelve(OPENAI, FULL)
    router.openai_stt.status, router.openai_stt.body = 402, CREDIT

    async def refresh() -> None:
        router.openrouter_stt.models = [_entry(FULL, response_format=_enum("json"))]
        await router.capabilities.fill()

    router.openai_stt.before_reply = refresh
    async with router.started():
        response = await router.transcribe(VCR_AUTO_MODEL_ID, response_format="verbose_json", keywords=WORDS)
        after = await router.transcribe(FULL, response_format="verbose_json")

    assert response.status_code == 200
    assert UNUSED_HEADER not in response.headers
    assert router.openrouter_stt.values("keyterms[]") == WORDS
    assert after.status_code == 400


@pytest.mark.asyncio
async def test_before_the_list_arrives_nothing_is_removed_or_refused_because_of_it(router: _SttRouter):
    router.openrouter_stt.models = None
    async with router.started():
        response = await router.transcribe(JSON_ONLY, response_format="srt", keywords=WORDS)

    assert response.status_code == 200
    assert UNUSED_HEADER not in response.headers
    assert router.openrouter_stt.values("keyterms[]") == WORDS
    assert router.openrouter_stt.values("response_format") == ["srt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [{"stream": "true"}, {"response_format": "srt"}])
async def test_an_empty_shelf_keeps_its_refusal(router: _SttRouter, fields: dict):
    router.shelve()
    async with router.started():
        response = await router.transcribe(VCR_AUTO_MODEL_ID, **fields)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "speech_transcription_disabled"
