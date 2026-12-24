"""Captions of the person's words in a Voice Conversation (ADR 0118)."""

from __future__ import annotations

import json

import pytest

from voice_conversation_fakes import REALTIME, VoiceWorld, wait_for


@pytest.fixture
def world(tmp_path):
    with VoiceWorld(tmp_path) as world:
        # No Speech Transcription Model is checked.
        world.check(realtime=(REALTIME,), choice="picked")
        yield world


def captions(setting: object) -> dict:
    """The program sets the captions."""
    return {"type": "session.update", "session": {"type": "realtime", "audio": {"input": {"transcription": setting}}}}


def _upstream_setting(world, setting: object) -> object:
    """What OpenAI gets for the captions, after the opening settings of the router."""
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        ws.send_text(json.dumps(captions(setting)))
        wait_for(lambda: len(upstream.sent) == 2)
    return upstream.events()[1]["session"]["audio"]["input"]["transcription"]


# The setting.


def test_captions_are_off_until_the_program_turns_them_on(world):
    with world.open(REALTIME) as ws:
        upstream = world.upstream()
        ws.send_text(json.dumps({"type": "input_audio_buffer.commit"}))
        wait_for(lambda: len(upstream.sent) == 2)
    assert upstream.events()[0]["session"]["audio"]["input"]["transcription"] is None


@pytest.mark.parametrize(
    "written",
    ["gpt-transcribe", "gpt-live-transcribe", "whisper-1", "openai@gpt-4o-transcribe", "", None, 5, {"id": "x"}],
)
def test_openai_always_gets_the_captions_model_of_the_router(world, written):
    assert _upstream_setting(world, {"model": written}) == {"model": "gpt-transcribe"}


def test_captions_without_a_model_also_get_the_one_of_the_router(world):
    assert _upstream_setting(world, {}) == {"model": "gpt-transcribe"}


def test_null_turns_the_captions_off(world):
    assert _upstream_setting(world, None) is None


@pytest.mark.parametrize(
    ("written", "sent"),
    [
        # What gpt-transcribe takes stays.
        (
            {"languages": ["zh", "en"], "keywords": ["VCRouter"], "prompt": "課堂對話"},
            {"languages": ["zh", "en"], "keywords": ["VCRouter"], "prompt": "課堂對話"},
        ),
        # The examples for other models: gpt-transcribe has another name for the language, and no delay.
        ({"model": "whisper-1", "language": "zh"}, {"languages": ["zh"]}),
        ({"language": "zh", "languages": ["en"]}, {"languages": ["en"]}),
        ({"model": "gpt-realtime-whisper", "delay": "low"}, {}),
        ({"language": None, "languages": None, "keywords": None, "prompt": None, "delay": None}, {}),
        ({"language": "", "languages": []}, {}),
    ],
)
def test_the_other_fields_fit_the_captions_model_of_the_router(world, written, sent):
    assert _upstream_setting(world, written) == {"model": "gpt-transcribe", **sent}
