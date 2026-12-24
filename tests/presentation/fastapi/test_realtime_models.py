"""The model lists of /v1/realtime: each lists its own shelf by the same rules as the speech model list."""

from __future__ import annotations

import pytest

from realtime_model_lists import (
    CAPTIONS,
    CAPTIONS_TWO,
    REALTIME,
    REALTIME_MINI,
    RECORDINGS,
    SPEECH,
    TEXT,
    ModelListWorld,
    model_document,
)

PATH = "/v1/realtime/models"
CAPTIONS_PATH = "/v1/realtime/transcription/models"


@pytest.fixture
def world(tmp_path):
    return ModelListWorld(tmp_path)


@pytest.mark.parametrize(
    ("choice", "checked", "listed"),
    [
        ("picked", [REALTIME_MINI, REALTIME], [REALTIME_MINI, REALTIME]),
        ("picked", [], []),
        ("automatic", [REALTIME_MINI, REALTIME], ["vcr-auto"]),
        ("automatic", [], ["vcr-auto"]),
        (None, [REALTIME_MINI, REALTIME], ["vcr-auto"]),
        (None, [], ["vcr-auto"]),
    ],
)
def test_a_classroom_list_follows_the_classroom_model_choice(world, choice, checked, listed):
    assert world.listed(PATH, world.classroom_key(choice, model_document(*checked))) == listed


@pytest.mark.parametrize(
    ("checked", "listed"),
    [([REALTIME_MINI, REALTIME], ["vcr-auto", REALTIME_MINI, REALTIME]), ([], [])],
)
def test_a_personal_key_lists_its_holders_template(world, checked, listed):
    assert world.listed(PATH, world.personal_key(model_document(*checked))) == listed


def test_an_invalid_key_is_refused(world):
    assert world.get(PATH, "not-a-key").status_code == 401


def test_chat_and_speech_lists_leave_out_realtime_models(world):
    key = world.classroom_key("picked", model_document(REALTIME))
    assert world.listed("/v1/models", key) == [TEXT]
    assert world.listed("/v1/audio/speech/models", key) == [SPEECH]
    vscode = world.get("/extension/chat-language-models", key)
    assert [model["id"] for model in vscode.json()[0]["models"]] == [TEXT]
    assert "realtimeShelf" not in vscode.text

    personal = world.personal_key(model_document(REALTIME))
    assert world.listed("/v1/models", personal) == ["vcr-auto", TEXT]


def test_the_ordered_shelf_is_available_to_a_call(world):
    key = world.classroom_key("automatic", model_document(REALTIME_MINI, REALTIME))
    assert world.api.realtime_shelf_model_ids(world.auth.verify_context(key)) == [REALTIME_MINI, REALTIME]
    assert world.api.realtime_shelf_model_ids(None) == []


@pytest.mark.parametrize(
    ("choice", "checked", "listed"),
    [
        ("picked", (CAPTIONS, CAPTIONS_TWO), [CAPTIONS, CAPTIONS_TWO]),
        ("picked", (), []),
        ("automatic", (CAPTIONS,), ["vcr-auto"]),
        ("automatic", (), ["vcr-auto"]),
        (None, (CAPTIONS,), ["vcr-auto"]),
    ],
)
def test_a_classroom_list_of_captions_models_follows_the_choice(world, choice, checked, listed):
    key = world.classroom_key(choice, model_document(REALTIME, captions=checked))
    assert world.listed(CAPTIONS_PATH, key) == listed


@pytest.mark.parametrize(("checked", "listed"), [((CAPTIONS,), ["vcr-auto", CAPTIONS]), ((), [])])
def test_a_personal_key_lists_the_captions_models_of_its_holder(world, checked, listed):
    assert world.listed(CAPTIONS_PATH, world.personal_key(model_document(REALTIME, captions=checked))) == listed


def test_an_invalid_key_gets_no_list_of_captions_models(world):
    assert world.get(CAPTIONS_PATH, "not-a-key").status_code == 401


def test_captions_models_are_only_on_their_own_list(world):
    key = world.classroom_key("picked", model_document(REALTIME, captions=(CAPTIONS,)))
    assert world.listed("/v1/models", key) == [TEXT]
    assert world.listed(PATH, key) == [REALTIME]
    assert world.listed("/v1/audio/transcriptions/models", key) == [RECORDINGS]
    vscode = world.get("/extension/chat-language-models", key)
    assert [model["id"] for model in vscode.json()[0]["models"]] == [TEXT]
    assert "realtimeTranscriptionShelf" not in vscode.text
