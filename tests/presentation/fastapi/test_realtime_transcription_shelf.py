"""Realtime Transcription uses only its own shelf, and File Transcription only the other one (ADR 0119)."""

from __future__ import annotations

import pytest

from voice_conversation_fakes import CAPTIONS, REALTIME, REALTIME_MINI, VoiceWorld, read_failure

CAPTIONS_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
CAPTIONS_TWO = "openai@gpt-realtime-whisper"
OPENROUTER = "openrouter@openai/gpt-transcribe"
RECORDINGS = "openai@gpt-transcribe"
NO_MODEL = "沒有放即時字幕的模型，所以不能使用。課堂的模型由老師選擇。"
ADD_INTENT = "如果要字幕，請在網址加 intent=transcription"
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


def _gives_captions(world, model: str, *, key: str | None = None, uses: str = "gpt-live-transcribe") -> None:
    with world.open(model, intent="transcription", key=key):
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


# Without `intent=transcription` the address means a Voice Conversation, whatever the model is.


@pytest.mark.parametrize("intent", [None, "conversation", "Transcription"])
def test_a_named_captions_model_without_intent_is_refused_and_learns_the_address(world, intent):
    world.check(realtime=(REALTIME,), captions=(CAPTIONS,), choice="picked")
    assert ADD_INTENT in _refused(world, CAPTIONS, "model_not_allowed", intent=intent)
    _gives_captions(world, CAPTIONS)


@pytest.mark.parametrize("model", [CAPTIONS, RECORDINGS, "openai@gpt-realtime-whisper", REALTIME_MINI])
def test_a_model_on_any_other_shelf_or_none_follows_the_rules_of_conversations(world, model):
    others = {"captions": (CAPTIONS,), "recordings": (RECORDINGS,), "choice": "picked"}
    world.check(**others)
    assert ADD_INTENT in _refused(world, model, "voice_conversation_disabled", intent=None)
    world.check(realtime=(REALTIME,), **others)
    assert ADD_INTENT in _refused(world, model, "model_not_allowed", intent=None)


def test_a_personal_key_needs_the_intent_for_captions_too(world):
    key = world.personal_key(realtime=(REALTIME,), captions=(CAPTIONS,))
    assert ADD_INTENT in _refused(world, CAPTIONS, "model_not_allowed", key=key, intent=None)
    _gives_captions(world, CAPTIONS, key=key)


@pytest.mark.parametrize(
    ("realtime", "model", "intent", "code"),
    [
        ((), "vcr-auto", None, "voice_conversation_disabled"),
        ((), CAPTIONS, None, "voice_conversation_disabled"),
        ((REALTIME,), CAPTIONS, None, "model_not_allowed"),
        ((REALTIME,), REALTIME, None, "model_not_allowed"),
        ((REALTIME,), REALTIME, "transcription", "voice_conversation_no_captions"),
    ],
)
def test_with_automatic_models_the_reason_points_to_vcr_auto(world, realtime, model, intent, code):
    world.check(realtime=realtime, captions=(CAPTIONS,), choice="automatic")
    message = _refused(world, model, code, intent=intent)
    assert "vcr-auto" in message
    assert "intent=transcription" in message
    assert "字幕的模型" not in message and "字幕模型" not in message
    _gives_captions(world, "vcr-auto")


def _follow(message: str, asked: str) -> str:
    """The model that a student uses with `intent=transcription` after this reason."""
    _, found, model = message.partition(ADD_INTENT)
    assert found
    return {"": asked, "，模型用 vcr-auto": "vcr-auto", "，模型用「即時字幕」的模型名稱": CAPTIONS}[model]


@pytest.mark.parametrize("model", [CAPTIONS, "vcr-auto"])
@pytest.mark.parametrize("realtime", [(), (REALTIME,)])
def test_with_picked_models_the_advice_of_the_reason_gives_captions(world, realtime, model):
    world.check(realtime=realtime, captions=(CAPTIONS,), choice="picked")
    code = "model_not_allowed" if realtime else "voice_conversation_disabled"
    message = _refused(world, model, code, intent=None)
    assert "vcr-auto" not in message
    _gives_captions(world, _follow(message, model))


@pytest.mark.parametrize(
    ("realtime", "model", "code"),
    [
        ((), "vcr-auto", "voice_conversation_disabled"),
        ((), CAPTIONS, "voice_conversation_disabled"),
        ((REALTIME,), CAPTIONS, "model_not_allowed"),
    ],
)
def test_with_automatic_models_the_advice_of_the_reason_gives_captions(world, realtime, model, code):
    world.check(realtime=realtime, captions=(CAPTIONS,), choice="automatic")
    _gives_captions(world, _follow(_refused(world, model, code, intent=None), model))


@pytest.mark.parametrize(
    ("realtime", "model", "code"),
    [
        ((), "vcr-auto", "voice_conversation_disabled"),
        ((), CAPTIONS, "voice_conversation_disabled"),
        ((REALTIME,), CAPTIONS, "model_not_allowed"),
    ],
)
def test_with_a_personal_key_the_advice_of_the_reason_gives_captions(world, realtime, model, code):
    key = world.personal_key(realtime=realtime, captions=(CAPTIONS,))
    message = _refused(world, model, code, key=key, intent=None)
    # This key accepts both kinds of names, so the reason names no model.
    assert message.endswith(ADD_INTENT)
    _gives_captions(world, _follow(message, model), key=key)


@pytest.mark.parametrize("personal", [False, True])
def test_the_reason_for_a_conversation_model_with_the_intent_points_to_a_captions_model(world, personal):
    models = {"realtime": (REALTIME,), "captions": (CAPTIONS,)}
    world.check(**models, choice="picked")
    key = world.personal_key(**models) if personal else None
    message = _refused(world, REALTIME, "voice_conversation_no_captions", key=key)
    assert message.endswith("請拿掉網址的 intent=transcription，或改用字幕的模型")
    _gives_captions(world, CAPTIONS, key=key)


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
