"""Realtime Transcription uses only its own shelf, and File Transcription only the other one (ADR 0119)."""

from __future__ import annotations

import pytest

from voice_conversation_fakes import (
    CAPTIONS,
    REALTIME,
    REALTIME_MINI,
    REALTIME_OPENROUTER,
    VoiceWorld,
    read_failure,
    wait_for,
)

CAPTIONS_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
CONVERSATION_URL = "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1"
CAPTIONS_TWO = "openai@gpt-realtime-whisper"
OPENROUTER = "openrouter@openai/gpt-transcribe"
RECORDINGS = "openai@gpt-transcribe"
NO_MODEL = "沒有放即時字幕的模型，所以不能使用。課堂的模型由老師選擇。"
ADD_INTENT = "如果要字幕，請在網址加 intent=transcription"
ONLY_OPENAI = "即時字幕目前只能用 OpenAI 的模型（openai@ 開頭）。課堂的模型由老師選擇。"
ONLY_OPENAI_TALKS = "語音對話（Realtime）目前只支援 OpenAI 的模型，請老師改勾 openai@ 開頭的模型"
ONLY_VCR_AUTO_TALKS = "語音對話（Realtime）的模型只能用 vcr-auto"

# Which names each kind of key accepts. `undecided` is a sitting with no Classroom Model Choice yet.
ACCEPTS_BOTH = ("personal", "undecided")
KEYS = ("automatic", "picked", *ACCEPTS_BOTH)
NAMES_FOR_CAPTIONS = {
    "automatic": ("vcr-auto",),
    "picked": (CAPTIONS,),
    "personal": ("vcr-auto", CAPTIONS),
    "undecided": ("vcr-auto", CAPTIONS),
}
HOW_TO_GET_CAPTIONS = {
    "automatic": ADD_INTENT + "，模型用 vcr-auto",
    "picked": ADD_INTENT + "，模型用「即時字幕」的模型名稱",
    "personal": ADD_INTENT + "，模型用 vcr-auto 或「即時字幕」的模型名稱",
    "undecided": ADD_INTENT + "，模型用 vcr-auto 或「即時字幕」的模型名稱",
}


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        yield world


def _key(world, kind: str, **shelves: tuple[str, ...]) -> str | None:
    """A key of this kind with these models. None is the key of the sitting."""
    if kind == "personal":
        return world.personal_key(**shelves)
    if kind != "undecided":
        world.check(**shelves, choice=kind)
        return None
    world.check(**shelves)
    with world.repo._connect() as conn:
        conn.execute("UPDATE class_sessions SET classroom_model_choice = NULL WHERE id = ?", (world.session["id"],))
    return None


def _refused(world, model: str, code: str, *, key: str | None = None, intent: str | None = "transcription") -> str:
    """The message of a refusal, which comes before the router connects to OpenAI."""
    with world.open(model, intent=intent, key=key) as ws:
        error, closed = read_failure(ws)
    assert (closed.code, closed.reason, error["code"]) == (1008, code, code)
    assert world.openai.connects == 0
    return error["message"]


def _connects(world, model: str, *, key: str | None, intent: str | None):
    """The new connection to OpenAI that this address opens."""
    before = world.openai.connects
    with world.open(model, intent=intent, key=key):
        wait_for(lambda: len(world.openai.sockets) > before)
        upstream = world.upstream()
    assert world.openai.connects == before + 1
    return upstream


def _gives_captions(world, model: str, *, key: str | None = None, uses: str = "gpt-live-transcribe") -> None:
    upstream = _connects(world, model, key=key, intent="transcription")
    assert upstream.url == CAPTIONS_URL
    assert upstream.events()[0]["session"]["audio"]["input"]["transcription"]["model"] == uses


def _gives_a_conversation(world, model: str, *, key: str | None = None) -> None:
    assert _connects(world, model, key=key, intent=None).url == CONVERSATION_URL


@pytest.mark.parametrize(("model", "choice"), [(CAPTIONS, "picked"), ("vcr-auto", "automatic")])
def test_the_captions_shelf_gives_captions(world, model, choice):
    world.check(captions=(CAPTIONS,), recordings=(RECORDINGS,), choice=choice)
    _gives_captions(world, model)


@pytest.mark.parametrize("model", [CAPTIONS, "vcr-auto"])
@pytest.mark.parametrize("kind", KEYS)
def test_an_empty_captions_shelf_refuses_whatever_is_on_the_other_shelves(world, kind, model):
    key = _key(world, kind, realtime=(REALTIME,), recordings=(CAPTIONS,))
    assert _refused(world, model, "realtime_transcription_disabled", key=key) == NO_MODEL


@pytest.mark.parametrize(
    ("kind", "model"),
    [("automatic", CAPTIONS), ("picked", "vcr-auto"), *((kind, RECORDINGS) for kind in KEYS)],
)
def test_a_name_that_the_key_cannot_use_for_captions_is_not_allowed(world, kind, model):
    key = _key(world, kind, captions=(CAPTIONS,), recordings=(RECORDINGS,))
    assert _refused(world, model, "model_not_allowed", key=key) == "此課堂未開放此模型"


@pytest.mark.parametrize("model", [CAPTIONS, "vcr-auto"])
def test_a_personal_key_uses_the_captions_shelf_of_its_holder(world, model):
    _gives_captions(world, model, key=world.personal_key(captions=(CAPTIONS,)))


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


@pytest.mark.parametrize(
    ("kind", "model"),
    [("automatic", "vcr-auto"), ("picked", OPENROUTER)]
    + [(kind, model) for kind in ACCEPTS_BOTH for model in ("vcr-auto", OPENROUTER)],
)
def test_captions_with_only_a_model_of_another_provider_are_refused(world, kind, model):
    key = _key(world, kind, captions=(OPENROUTER,))
    assert _refused(world, model, "realtime_transcription_not_supported", key=key) == ONLY_OPENAI


def test_a_named_model_of_another_provider_is_refused_next_to_one_that_gives_captions(world):
    world.check(captions=(OPENROUTER, CAPTIONS), choice="picked")
    assert _refused(world, OPENROUTER, "realtime_transcription_not_supported") == ONLY_OPENAI
    _gives_captions(world, CAPTIONS)


def test_a_model_of_another_provider_that_is_not_on_the_shelf_is_not_allowed(world):
    world.check(captions=(CAPTIONS,), choice="picked")
    _refused(world, OPENROUTER, "model_not_allowed")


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


# What the reason of a refusal tells the student to do (the table in VC-536).


@pytest.mark.parametrize(
    ("kind", "realtime", "model"),
    [(kind, (), model) for kind in KEYS for model in ("vcr-auto", CAPTIONS)]
    + [("automatic", (REALTIME,), model) for model in (REALTIME, CAPTIONS)]
    + [("picked", (REALTIME,), model) for model in ("vcr-auto", CAPTIONS)]
    + [(kind, (REALTIME,), model) for kind in ACCEPTS_BOTH for model in (REALTIME_MINI, CAPTIONS)],
)
def test_the_advice_of_a_refusal_without_intent_gives_captions(world, kind, realtime, model):
    key = _key(world, kind, realtime=realtime, captions=(CAPTIONS,))
    code = "model_not_allowed" if realtime else "voice_conversation_disabled"
    message = _refused(world, model, code, key=key, intent=None)
    assert message.endswith("。" + HOW_TO_GET_CAPTIONS[kind])
    assert (ONLY_VCR_AUTO_TALKS in message) == (kind == "automatic" and bool(realtime))
    for name in NAMES_FOR_CAPTIONS[kind]:
        _gives_captions(world, name, key=key)


@pytest.mark.parametrize(
    ("kind", "model"),
    [("automatic", "vcr-auto"), ("picked", REALTIME_OPENROUTER)]
    + [(kind, model) for kind in ACCEPTS_BOTH for model in ("vcr-auto", REALTIME_OPENROUTER)],
)
def test_a_conversation_with_only_a_model_of_another_provider_points_to_the_teacher(world, kind, model):
    key = _key(world, kind, realtime=(REALTIME_OPENROUTER,), captions=(CAPTIONS,))
    message = _refused(world, model, "voice_conversation_not_supported", key=key, intent=None)
    assert message == ONLY_OPENAI_TALKS


def test_with_automatic_models_the_reason_for_a_conversation_model_with_the_intent_points_to_vcr_auto(world):
    world.check(realtime=(REALTIME,), captions=(CAPTIONS,), choice="automatic")
    message = _refused(world, REALTIME, "voice_conversation_no_captions")
    assert message.endswith("請把模型改成 vcr-auto。如果要對話，也要拿掉網址的 intent=transcription")
    _gives_captions(world, "vcr-auto")
    _gives_a_conversation(world, "vcr-auto")


@pytest.mark.parametrize("model", [REALTIME, REALTIME_OPENROUTER])
@pytest.mark.parametrize("kind", ["picked", *ACCEPTS_BOTH])
def test_the_reason_for_a_conversation_model_with_the_intent_points_to_both_ways(world, kind, model):
    key = _key(world, kind, realtime=(model,), captions=(CAPTIONS,))
    message = _refused(world, model, "voice_conversation_no_captions", key=key)
    assert message.endswith("請拿掉網址的 intent=transcription，或改用字幕的模型")
    if model == REALTIME:
        _gives_a_conversation(world, model, key=key)
    else:
        # The next reason tells the student that the teacher must change the model.
        next_message = _refused(world, model, "voice_conversation_not_supported", key=key, intent=None)
        assert next_message == ONLY_OPENAI_TALKS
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
