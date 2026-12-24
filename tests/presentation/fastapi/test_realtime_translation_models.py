"""The model list of Realtime Translation follows the same rules as the list of Voice Conversations."""

from __future__ import annotations

import pytest

from realtime_model_lists import CAPTIONS, REALTIME, SPEECH, TEXT, ModelListWorld, model_document

PATH = "/v1/realtime/translations/models"
TRANSLATE = "openai@gpt-realtime-translate"
TRANSLATE_TWO = "ollama_cloud@translator:cloud"


@pytest.fixture
def world(tmp_path):
    return ModelListWorld(tmp_path)


def _document(*translation: str) -> list[dict]:
    return model_document(REALTIME, captions=(CAPTIONS,), translation=translation)


@pytest.mark.parametrize(
    ("choice", "checked", "listed"),
    [
        ("picked", [TRANSLATE_TWO, TRANSLATE], [TRANSLATE_TWO, TRANSLATE]),
        ("picked", [], []),
        ("automatic", [TRANSLATE], ["vcr-auto"]),
        ("automatic", [], ["vcr-auto"]),
        (None, [TRANSLATE], ["vcr-auto"]),
        (None, [], ["vcr-auto"]),
    ],
)
def test_a_classroom_list_follows_the_classroom_model_choice(world, choice, checked, listed):
    assert world.listed(PATH, world.classroom_key(choice, _document(*checked))) == listed


@pytest.mark.parametrize(("checked", "listed"), [([TRANSLATE], ["vcr-auto", TRANSLATE]), ([], [])])
def test_a_personal_key_lists_its_holders_template(world, checked, listed):
    assert world.listed(PATH, world.personal_key(_document(*checked))) == listed


def test_an_invalid_key_is_refused(world):
    assert world.get(PATH, "not-a-key").status_code == 401


def test_translation_models_are_only_on_their_own_list(world):
    key = world.classroom_key("picked", _document(TRANSLATE))
    assert world.listed("/v1/models", key) == [TEXT]
    assert world.listed("/v1/realtime/models", key) == [REALTIME]
    assert world.listed("/v1/realtime/transcription/models", key) == [CAPTIONS]
    assert world.listed("/v1/audio/speech/models", key) == [SPEECH]
    vscode = world.get("/extension/chat-language-models", key)
    assert [model["id"] for model in vscode.json()[0]["models"]] == [TEXT]
    assert "realtimeTranslationShelf" not in vscode.text

    personal = world.personal_key(_document(TRANSLATE))
    assert world.listed("/v1/models", personal) == ["vcr-auto", TEXT]
