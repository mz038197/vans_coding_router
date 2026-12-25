from src.domain.model_shelf import (
    LIVE_SHELF_KEY,
    REALTIME_SHELF_KEY,
    REALTIME_TRANSCRIPTION_SHELF_KEY,
    REALTIME_TRANSLATION_SHELF_KEY,
    shelf_model_ids,
    student_side_document,
)
from src.domain.session_model_allowlist import normalize_session_chat_language_models

import pytest


def test_shelf_check_qualifies_a_non_openrouter_model():
    document = [
        {
            "models": [
                {"id": "ollama_cloud@kimi-k3:cloud", "decisionShelf": True},
                {"id": "openai@gpt-4o", "imageShelf": True},
                {"id": "openrouter@minimax/minimax-m3"},
            ]
        }
    ]
    assert shelf_model_ids(document, "decisionShelf") == ["ollama_cloud@kimi-k3:cloud"]
    assert shelf_model_ids(document, "imageShelf") == ["openai@gpt-4o"]


LIVE_ID = "openai@gpt-live-1.2"


def test_a_live_model_is_on_the_live_shelf_only():
    document = normalize_session_chat_language_models(
        [{"models": [{"id": "openrouter@text"}, {"id": LIVE_ID, "liveShelf": True}]}]
    )
    assert shelf_model_ids(document, LIVE_SHELF_KEY) == [LIVE_ID]
    assert shelf_model_ids(document, "speechShelf") == []


def test_a_student_chat_document_leaves_out_the_live_shelf():
    document = student_side_document([{"models": [{"id": "openrouter@text"}, {"id": LIVE_ID, "liveShelf": True}]}])
    assert [model["id"] for model in document[0]["models"]] == ["openrouter@text"]


def test_a_model_cannot_be_on_live_and_another_shelf():
    with pytest.raises(ValueError, match="只能屬於一個架"):
        normalize_session_chat_language_models([{"models": [{"id": LIVE_ID, "liveShelf": True, "speechShelf": True}]}])


REALTIME_ID = "openai@gpt-realtime-2.1"
REALTIME_MINI_ID = "openai@gpt-realtime-2.1-mini"


def test_realtime_models_are_on_the_realtime_shelf_only_and_keep_their_order():
    document = normalize_session_chat_language_models(
        [
            {
                "models": [
                    {"id": REALTIME_MINI_ID, "realtimeShelf": True},
                    {"id": "openrouter@text"},
                    {"id": REALTIME_ID, "realtimeShelf": True},
                ]
            }
        ]
    )
    assert shelf_model_ids(document, REALTIME_SHELF_KEY) == [REALTIME_MINI_ID, REALTIME_ID]
    assert shelf_model_ids(document, LIVE_SHELF_KEY) == []
    assert shelf_model_ids(document, "speechShelf") == []


def test_a_student_chat_document_leaves_out_the_realtime_shelf_and_its_field():
    document = student_side_document(
        [
            {
                "models": [
                    {"id": "openrouter@text", "realtimeShelf": False},
                    {"id": REALTIME_ID, "realtimeShelf": True},
                ]
            }
        ]
    )
    assert document == [{"models": [{"id": "openrouter@text"}]}]


@pytest.mark.parametrize("other", ["speechShelf", "liveShelf", "speechTranscriptionShelf"])
def test_a_model_cannot_be_on_realtime_and_another_shelf(other):
    with pytest.raises(ValueError, match="只能屬於一個架"):
        normalize_session_chat_language_models([{"models": [{"id": REALTIME_ID, "realtimeShelf": True, other: True}]}])


CAPTIONS_ID = "openai@gpt-live-transcribe"


def test_captions_models_are_on_their_own_shelf_and_not_in_a_student_chat_document():
    document = normalize_session_chat_language_models(
        [{"models": [{"id": "openrouter@text"}, {"id": CAPTIONS_ID, "realtimeTranscriptionShelf": True}]}]
    )
    assert shelf_model_ids(document, REALTIME_TRANSCRIPTION_SHELF_KEY) == [CAPTIONS_ID]
    assert shelf_model_ids(document, "speechTranscriptionShelf") == []
    assert shelf_model_ids(document, REALTIME_SHELF_KEY) == []
    [provider] = student_side_document(document)
    assert [model["id"] for model in provider["models"]] == ["openrouter@text"]


@pytest.mark.parametrize("other", ["speechTranscriptionShelf", "realtimeShelf"])
def test_a_model_cannot_be_on_the_captions_shelf_and_another_shelf(other):
    with pytest.raises(ValueError, match="只能屬於一個架"):
        normalize_session_chat_language_models(
            [{"models": [{"id": CAPTIONS_ID, "realtimeTranscriptionShelf": True, other: True}]}]
        )


TRANSLATE_ID = "openai@gpt-realtime-translate"


def test_translation_models_are_on_their_own_shelf_and_not_in_a_student_chat_document():
    document = normalize_session_chat_language_models(
        [{"models": [{"id": "openrouter@text"}, {"id": TRANSLATE_ID, "realtimeTranslationShelf": True}]}]
    )
    assert shelf_model_ids(document, REALTIME_TRANSLATION_SHELF_KEY) == [TRANSLATE_ID]
    assert shelf_model_ids(document, REALTIME_TRANSCRIPTION_SHELF_KEY) == []
    assert shelf_model_ids(document, REALTIME_SHELF_KEY) == []
    [provider] = student_side_document(document)
    assert [model["id"] for model in provider["models"]] == ["openrouter@text"]


@pytest.mark.parametrize("other", ["realtimeTranscriptionShelf", "realtimeShelf"])
def test_a_model_cannot_be_on_the_translation_shelf_and_another_shelf(other):
    with pytest.raises(ValueError, match="只能屬於一個架"):
        normalize_session_chat_language_models(
            [{"models": [{"id": TRANSLATE_ID, "realtimeTranslationShelf": True, other: True}]}]
        )


def test_a_student_chat_document_keeps_the_damaged_parts_of_an_old_document():
    document = [
        None,
        {"models": 7, "autoTiers": []},
        {
            "name": "VCRouter",
            "selectorShelf": ["openrouter@x"],
            "models": [None, {"name": "no id"}, {"id": "a", "autoTier": "t"}, {"id": "b", "imageShelf": True}, {"id": "a"}],
        },
    ]
    assert student_side_document(document) == [
        None,
        {"models": 7},
        {"name": "VCRouter", "models": [None, {"name": "no id"}, {"id": "a"}, {"id": "a"}]},
    ]
    assert student_side_document(None) is None
