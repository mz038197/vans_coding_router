"""Realtime Transcription uses only its own shelf, and File Transcription only the other one (ADR 0119)."""

from __future__ import annotations

import pytest

from voice_conversation_fakes import CAPTIONS, REALTIME, VoiceWorld, read_failure

CAPTIONS_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
CAPTIONS_TWO = "openai@gpt-realtime-whisper"
OPENROUTER = "openrouter@openai/gpt-transcribe"
RECORDINGS = "openai@gpt-transcribe"
NO_MODEL = "沒有放即時字幕的模型，所以不能使用。課堂的模型由老師選擇。"
ONLY_OPENAI = "即時字幕目前只能用 OpenAI 的模型（openai@ 開頭）。課堂的模型由老師選擇。"


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        yield world


def _refused(world, model: str, code: str, *, key: str | None = None, intent: str | None = "transcription") -> str:
    """The message of a refusal, which comes before the router connects to OpenAI."""
    with world.open(model, intent=intent, key=key) as ws:
        error, closed = read_failure(ws)
    assert (closed.code, closed.reason, error["code"]) == (1008, code, code)
    assert world.openai.connects == 0
    return error["message"]


def _gives_captions(
    world, model: str, *, key: str | None = None, intent: str | None = "transcription", uses: str = "gpt-live-transcribe"
) -> None:
    with world.open(model, intent=intent, key=key):
        upstream = world.upstream()
        assert upstream.url == CAPTIONS_URL
        assert upstream.events()[0]["session"]["audio"]["input"]["transcription"]["model"] == uses
    assert world.openai.connects == 1


@pytest.mark.parametrize(("model", "choice"), [(CAPTIONS, "picked"), ("vcr-auto", "automatic")])
def test_the_captions_shelf_gives_captions(world, model, choice):
    world.check(captions=(CAPTIONS,), recordings=(RECORDINGS,), choice=choice)
    _gives_captions(world, model)


@pytest.mark.parametrize(("model", "choice"), [(CAPTIONS, "picked"), ("vcr-auto", "automatic")])
def test_an_empty_captions_shelf_refuses_whatever_is_on_the_other_shelves(world, model, choice):
    world.check(realtime=(REALTIME,), recordings=(CAPTIONS,), choice=choice)
    assert _refused(world, model, "realtime_transcription_disabled") == NO_MODEL


def test_a_model_for_recordings_gives_no_captions(world):
    world.check(captions=(CAPTIONS,), recordings=(RECORDINGS,), choice="picked")
    _refused(world, RECORDINGS, "model_not_allowed")


@pytest.mark.parametrize(("model", "choice"), [(CAPTIONS, "automatic"), ("vcr-auto", "picked")])
def test_captions_follow_the_classroom_model_choice(world, model, choice):
    world.check(captions=(CAPTIONS,), choice=choice)
    _refused(world, model, "model_not_allowed")


@pytest.mark.parametrize("model", [CAPTIONS, "vcr-auto"])
def test_a_personal_key_uses_the_captions_shelf_of_its_holder(world, model):
    _gives_captions(world, model, key=world.personal_key(captions=(CAPTIONS,)))


@pytest.mark.parametrize("model", [CAPTIONS, "vcr-auto"])
def test_a_personal_key_with_an_empty_captions_shelf_is_refused(world, model):
    key = world.personal_key(recordings=(CAPTIONS,))
    assert _refused(world, model, "realtime_transcription_disabled", key=key) == NO_MODEL


def test_vcr_auto_skips_a_model_that_cannot_give_captions(world):
    world.check(captions=(OPENROUTER, CAPTIONS), choice="automatic")
    _gives_captions(world, "vcr-auto")


@pytest.mark.parametrize(
    ("captions", "uses"),
    [((CAPTIONS, CAPTIONS_TWO), "gpt-live-transcribe"), ((CAPTIONS_TWO, CAPTIONS), "gpt-realtime-whisper")],
)
def test_vcr_auto_gives_captions_in_the_order_of_the_teacher(world, captions, uses):
    world.check(captions=captions, choice="automatic")
    _gives_captions(world, "vcr-auto", uses=uses)


@pytest.mark.parametrize(("model", "choice"), [(OPENROUTER, "picked"), ("vcr-auto", "automatic")])
def test_captions_with_only_a_model_of_another_provider_are_refused(world, model, choice):
    world.check(captions=(OPENROUTER,), choice=choice)
    assert _refused(world, model, "realtime_transcription_not_supported") == ONLY_OPENAI


def test_a_named_model_of_another_provider_is_refused_next_to_one_that_gives_captions(world):
    world.check(captions=(OPENROUTER, CAPTIONS), choice="picked")
    assert _refused(world, OPENROUTER, "realtime_transcription_not_supported") == ONLY_OPENAI
    _gives_captions(world, CAPTIONS)


def test_a_model_of_another_provider_that_is_not_on_the_shelf_is_not_allowed(world):
    world.check(captions=(CAPTIONS,), choice="picked")
    _refused(world, OPENROUTER, "model_not_allowed")


@pytest.mark.parametrize("model", [OPENROUTER, "vcr-auto"])
def test_a_personal_key_with_only_a_model_of_another_provider_is_refused(world, model):
    key = world.personal_key(captions=(OPENROUTER,))
    assert _refused(world, model, "realtime_transcription_not_supported", key=key) == ONLY_OPENAI


def test_vcr_auto_of_a_personal_key_skips_a_model_that_cannot_give_captions(world):
    _gives_captions(world, "vcr-auto", key=world.personal_key(captions=(OPENROUTER, CAPTIONS)))


def test_a_named_captions_model_without_intent_looks_at_the_captions_shelf(world):
    world.check(captions=(CAPTIONS,), choice="picked")
    _gives_captions(world, CAPTIONS, intent=None)


def test_a_named_model_for_recordings_without_intent_gives_no_captions(world):
    world.check(recordings=(CAPTIONS,), choice="picked")
    assert _refused(world, CAPTIONS, "realtime_transcription_disabled", intent=None) == NO_MODEL


def _transcribe(world, model: str):
    return world.client.post(
        "/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {world.key}"},
        data={"model": model},
        files={"file": ("clip.wav", b"RIFFaudio", "audio/wav")},
    )


def test_a_captions_model_does_not_transcribe_a_recording(world):
    world.check(captions=(CAPTIONS,), choice="picked")
    refused = _transcribe(world, CAPTIONS)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "speech_transcription_disabled")

    world.check(captions=(CAPTIONS,), recordings=(RECORDINGS,), choice="picked")
    refused = _transcribe(world, CAPTIONS)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "model_not_allowed")
