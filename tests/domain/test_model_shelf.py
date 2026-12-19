from src.domain.decision_model import is_decision_shelf_model
from src.domain.model_shelf import (
    LIVE_SHELF_KEY,
    is_image_shelf_model,
    shelf_model_ids,
    student_side_document,
)
from src.domain.session_model_allowlist import normalize_session_chat_language_models

import pytest


def test_shelf_check_qualifies_a_non_openrouter_model():
    decision = {"id": "ollama_cloud@kimi-k3:cloud", "decisionShelf": True}
    image = {"id": "openai@gpt-4o", "imageShelf": True}
    assert is_decision_shelf_model(decision) is True
    assert is_image_shelf_model(image) is True
    assert is_decision_shelf_model({"id": "openrouter@minimax/minimax-m3"}) is False
    assert is_image_shelf_model({"id": "openrouter@minimax/minimax-m3"}) is False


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
