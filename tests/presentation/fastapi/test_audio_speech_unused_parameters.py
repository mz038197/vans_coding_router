"""A Speech parameter that the model cannot use has a clear result (VC-519).

Every test enters at the HTTP entrance of the whole router. Only the upstream HTTP is faked,
also for the public OpenRouter list that says what each model supports.
"""

import asyncio

import httpx
import pytest

from presentation.fastapi.test_audio_speech_default_format import OPENAI, SOUND, SPEECH_LIST, UNLISTED, _enum, _Router
from src.domain.vcr_auto import VCR_AUTO_MODEL_ID

UNUSED_HEADER = "X-VCR-Unused-Parameters"
FULL = "openrouter@inworld/inworld-tts-2"
NO_SPEED = "openrouter@google/gemini-2.5-flash-tts"
PLAIN = "openrouter@mistralai/voxtral-mini-tts-3-1"
UNKNOWN = "openrouter@vendor/unknown-values"
HIGH_RANGE = "openrouter@vendor/fast-only"
ANY_TEXT = {"type": "unknown"}
TUNING = {"speed": 1.2, "instructions": "開心"}


def _range(minimum: float, maximum: float) -> dict:
    return {"type": "range", "min": minimum, "max": maximum}


def _entry(model: str, **parameters) -> dict:
    return {
        "id": model.partition("@")[2],
        "output_modalities": [{"type": "speech", "supported_parameters": parameters}],
    }


SPEECH_MODELS = [
    _entry(FULL, response_format=_enum("mp3", "pcm", "wav"), speed=_range(0.5, 1.5), instructions=ANY_TEXT),
    _entry(NO_SPEED, response_format=_enum("pcm", "wav"), instructions=ANY_TEXT),
    _entry(PLAIN, response_format=_enum("mp3", "pcm")),
    _entry(UNKNOWN, response_format=ANY_TEXT, speed=ANY_TEXT, instructions=ANY_TEXT),
    _entry(HIGH_RANGE, response_format=_enum("mp3"), speed=_range(1.5, 2)),
]


@pytest.fixture
def router(tmp_path):
    router = _Router(tmp_path)
    router.openrouter_upstream.lists[SPEECH_LIST] = lambda: httpx.Response(200, json={"data": SPEECH_MODELS})
    router.shelve(OPENAI, FULL, NO_SPEED, PLAIN, UNKNOWN, HIGH_RANGE, UNLISTED)
    return router


def _tuning(body: dict) -> dict:
    return {name: body[name] for name in ("speed", "instructions") if name in body}


async def _sent_and_named(router: _Router, model: str, **fields) -> tuple[dict, str | None]:
    """The tuning parameters that went upstream, and the header that came back."""
    response = await router.post(model, **fields)
    assert response.status_code == 200
    assert response.content == SOUND
    upstream = router.openai_upstream if model.startswith("openai@") else router.openrouter_upstream
    return _tuning(upstream.bodies[-1]), response.headers.get(UNUSED_HEADER)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "sent", "expected", "named"),
    [
        (NO_SPEED, {"speed": 1.2}, {}, "speed"),
        (NO_SPEED, TUNING, {"instructions": "開心"}, "speed"),
        (PLAIN, {"instructions": "開心"}, {}, "instructions"),
        (PLAIN, TUNING, {}, "speed, instructions"),
        (FULL, {"speed": 1.6}, {}, "speed"),
        (FULL, {"speed": 0.4}, {}, "speed"),
        (NO_SPEED, {"speed": 0}, {}, "speed"),
    ],
)
async def test_a_tuning_parameter_that_the_model_cannot_use_is_removed_and_named(
    router: _Router, model, sent, expected, named
):
    async with router.started():
        assert await _sent_and_named(router, model, **sent) == (expected, named)


@pytest.mark.asyncio
@pytest.mark.parametrize("speed", [1, 1.0])
@pytest.mark.parametrize("model", [NO_SPEED, HIGH_RANGE])
async def test_a_speed_of_1_is_removed_and_not_named(router: _Router, model, speed):
    async with router.started():
        assert await _sent_and_named(router, model, speed=speed) == ({}, None)


@pytest.mark.asyncio
async def test_a_speed_of_1_does_not_hide_another_name(router: _Router):
    async with router.started():
        assert await _sent_and_named(router, PLAIN, speed=1, instructions="開心") == ({}, "instructions")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "sent"),
    [
        (FULL, TUNING),
        (FULL, {"speed": 0.5}),
        (FULL, {"speed": 1.5}),
        (FULL, {"speed": 1}),
        (UNKNOWN, {"speed": 9, "instructions": "開心"}),
        (UNLISTED, {"speed": 9, "instructions": "開心"}),
        (OPENAI, {"speed": 9, "instructions": "開心"}),
    ],
)
async def test_a_tuning_parameter_that_is_not_known_to_be_unusable_is_sent(router: _Router, model, sent):
    async with router.started():
        assert await _sent_and_named(router, model, **sent) == (sent, None)


@pytest.mark.asyncio
async def test_a_null_parameter_counts_as_not_sent(router: _Router):
    async with router.started():
        assert await _sent_and_named(router, PLAIN, speed=None, instructions=None, response_format=None) == ({}, None)
    assert router.openrouter_upstream.bodies[-1]["response_format"] == "mp3"


@pytest.mark.asyncio
async def test_before_the_list_arrives_nothing_is_removed_or_refused(router: _Router):
    router.openrouter_upstream.lists[SPEECH_LIST] = lambda: httpx.Response(503)
    async with router.started():
        assert await _sent_and_named(router, PLAIN, response_format="wav", **TUNING) == (TUNING, None)


def _assert_refused(router: _Router, response: httpx.Response) -> None:
    assert response.status_code == 400
    assert response.json() == {
        "error": {
            "message": "模型不支援指定的 response_format，請換一種格式",
            "type": "invalid_request_error",
            "param": "response_format",
            "code": "invalid_request_body",
        }
    }
    assert UNUSED_HEADER not in response.headers
    assert router.openai_upstream.bodies == router.openrouter_upstream.bodies == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "named"), [(NO_SPEED, "mp3"), (PLAIN, "wav"), (FULL, "odd")])
async def test_a_named_format_that_the_model_cannot_give_is_a_400(router: _Router, model, named):
    async with router.started():
        _assert_refused(router, await router.post(model, response_format=named, speed=9))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "named"), [(NO_SPEED, "wav"), (UNKNOWN, "opus"), (UNLISTED, "opus"), (OPENAI, "opus")]
)
async def test_a_named_format_that_is_not_known_to_be_unusable_is_sent(router: _Router, model, named):
    async with router.started():
        sent, _content_type = await router.sent_and_received(model, response_format=named)
    assert sent == named


def _upstream_models(router: _Router) -> list[str]:
    return [body["model"] for body in router.openrouter_upstream.bodies]


@pytest.mark.asyncio
async def test_vcr_auto_leaves_out_the_models_that_cannot_give_the_named_format(router: _Router):
    router.shelve(PLAIN, NO_SPEED, FULL)
    async with router.started():
        response = await router.post(VCR_AUTO_MODEL_ID, response_format="wav", speed=1.2)
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers[UNUSED_HEADER] == "speed"
    assert _upstream_models(router) == ["google/gemini-2.5-flash-tts"]
    assert [log["model"] for log in router.harness.logs()] == [NO_SPEED]


@pytest.mark.asyncio
async def test_vcr_auto_waits_for_the_first_model_that_can_give_the_named_format(router: _Router):
    router.shelve(PLAIN, NO_SPEED, OPENAI)
    pool = router.harness.openrouter._pool
    pool._queue_timeout_sec = 5
    async with router.started():
        held = await pool.acquire()
        await router.openai._pool.acquire()
        call = asyncio.create_task(router.post(VCR_AUTO_MODEL_ID, response_format="wav"))
        await asyncio.sleep(0.05)
        await pool.release(held)
        response = await call
    assert response.status_code == 200
    assert _upstream_models(router) == ["google/gemini-2.5-flash-tts"]


@pytest.mark.asyncio
async def test_vcr_auto_with_no_model_for_the_named_format_is_a_400(router: _Router):
    router.shelve(PLAIN, HIGH_RANGE)
    # A full pool does not change the result: the refusal comes before the walk.
    await router.harness.openrouter._pool.acquire()
    async with router.started():
        _assert_refused(router, await router.post(VCR_AUTO_MODEL_ID, response_format="wav"))


@pytest.mark.asyncio
async def test_vcr_auto_leaves_out_no_model_for_a_tuning_parameter_or_a_missing_format(router: _Router):
    router.shelve(PLAIN, FULL)
    async with router.started():
        response = await router.post(VCR_AUTO_MODEL_ID, **TUNING)
    assert response.headers[UNUSED_HEADER] == "speed, instructions"
    assert _upstream_models(router) == ["mistralai/voxtral-mini-tts-3-1"]
    assert _tuning(router.openrouter_upstream.bodies[0]) == {}


@pytest.mark.asyncio
async def test_the_header_is_about_the_model_that_answered(router: _Router):
    router.shelve(PLAIN, OPENAI)
    async with router.started():
        await router.harness.openrouter._pool.acquire()
        response = await router.post(VCR_AUTO_MODEL_ID, **TUNING)
    assert response.status_code == 200
    assert UNUSED_HEADER not in response.headers
    assert _tuning(router.openai_upstream.bodies[0]) == TUNING


@pytest.mark.asyncio
async def test_an_empty_shelf_keeps_its_refusal(router: _Router):
    router.shelve()
    async with router.started():
        response = await router.post(VCR_AUTO_MODEL_ID, response_format="wav")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "tts_disabled"
