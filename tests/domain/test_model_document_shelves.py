"""A model document with the field `shelves` (ADR 0121)."""

import copy

import pytest

from src.domain.model_shelf import has_shelves, shelf_model_ids, student_side_document
from src.domain.session_model_allowlist import (
    allowlist_from_document,
    filter_chat_language_models,
    normalize_session_chat_language_models,
)

CHAT = "ollama_cloud@kimi-k3:cloud"
CHAT_TWO = "openrouter@minimax/minimax-m3"
TRANSCRIBE = "openai@gpt-transcribe"
LIVE_TRANSCRIBE = "openai@gpt-live-transcribe"
IMAGE = "openrouter@image"


def _model(model_id, **fields):
    return {"id": model_id, "name": model_id, **fields}


def _document(shelves, *models, **fields):
    return [{"name": "VCRouter", "vendor": "customendpoint", **fields, "shelves": shelves, "models": list(models)}]


def _saved(shelves, *models, **fields):
    [provider] = normalize_session_chat_language_models(_document(shelves, *models, **fields))
    return provider


def _flags(model):
    return sorted(key for key in model if key.endswith("Shelf"))


def test_one_model_can_be_on_two_shelves_in_a_different_order():
    document = _document(
        {
            "speechTranscriptionShelf": [TRANSCRIBE, LIVE_TRANSCRIBE],
            "realtimeTranscriptionShelf": [LIVE_TRANSCRIBE, TRANSCRIBE],
        },
        _model(LIVE_TRANSCRIBE),
        _model(TRANSCRIBE),
    )
    assert shelf_model_ids(document, "speechTranscriptionShelf") == [TRANSCRIBE, LIVE_TRANSCRIBE]
    assert shelf_model_ids(document, "realtimeTranscriptionShelf") == [LIVE_TRANSCRIBE, TRANSCRIBE]
    assert shelf_model_ids(document, "textShelf") == []


def test_only_shelves_decides_when_the_document_has_it():
    document = _document({"textShelf": [CHAT]}, _model(CHAT_TWO), _model(IMAGE, imageShelf=True), _model(CHAT, imageShelf=True))
    assert shelf_model_ids(document, "textShelf") == [CHAT]
    assert shelf_model_ids(document, "imageShelf") == []
    assert allowlist_from_document(document) == [CHAT]
    assert shelf_model_ids(_document({}, _model(CHAT)), "textShelf") == []


def test_a_reader_ignores_an_id_with_no_model_and_damaged_parts():
    document = _document(
        {"textShelf": ["openai@gone", CHAT, None, 3, ["x"], CHAT], "imageShelf": "x", "unknown": [CHAT]},
        None,
        {"name": "no id"},
        _model(CHAT),
    )
    assert shelf_model_ids(document, "textShelf") == [CHAT]
    assert shelf_model_ids(document, "imageShelf") == []


@pytest.mark.parametrize("damaged", [None, 5, "x", []])
def test_a_field_that_is_not_an_object_does_not_count_as_shelves(damaged):
    document = _document(damaged, _model(CHAT), _model(IMAGE, imageShelf=True))
    assert not has_shelves(document)
    assert shelf_model_ids(document, "textShelf") == [CHAT]
    assert shelf_model_ids(document, "imageShelf") == [IMAGE]


def test_a_student_document_has_the_text_shelf_in_its_order_and_no_router_field():
    document = _document(
        {"textShelf": [CHAT, CHAT_TWO], "imageShelf": [IMAGE], "decisionShelf": [CHAT]},
        _model(CHAT_TWO, autoTier="easy"),
        _model(IMAGE, imageShelf=True),
        _model(CHAT),
        autoTiers=[],
        selectorShelf=[],
    )
    before = copy.deepcopy(document)
    assert student_side_document(document) == [
        {"name": "VCRouter", "vendor": "customendpoint", "models": [_model(CHAT), _model(CHAT_TWO)]}
    ]
    assert document == before


def test_a_save_writes_the_old_flags_for_an_old_version_of_the_router():
    saved = _saved(
        {
            "realtimeTranscriptionShelf": [LIVE_TRANSCRIBE, TRANSCRIBE],
            "speechTranscriptionShelf": [TRANSCRIBE],
            "imageShelf": [IMAGE, CHAT],
            "textShelf": [CHAT_TWO, CHAT],
        },
        _model(TRANSCRIBE, imageShelf=True),
        _model(CHAT, autoTier="easy", imageShelf=True),
        _model(IMAGE, autoTier="easy"),
        _model(LIVE_TRANSCRIBE),
        _model(CHAT_TWO, decisionShelf=False),
    )
    assert [(model["id"], _flags(model)) for model in saved["models"]] == [
        (CHAT_TWO, []),
        (CHAT, []),
        (IMAGE, ["imageShelf"]),
        (TRANSCRIBE, ["realtimeTranscriptionShelf", "speechTranscriptionShelf"]),
        (LIVE_TRANSCRIBE, ["realtimeTranscriptionShelf"]),
    ]
    assert saved["shelves"]["realtimeTranscriptionShelf"] == [LIVE_TRANSCRIBE, TRANSCRIBE]
    # Only a model of the text shelf keeps its Auto Tier.
    assert {model["id"]: model.get("autoTier") for model in saved["models"]}[CHAT] == "easy"
    assert {model["id"]: model.get("autoTier") for model in saved["models"]}[IMAGE] is None
    # A second save of the same document changes nothing.
    assert normalize_session_chat_language_models([saved]) == [saved]


def test_a_save_drops_a_model_that_is_on_no_shelf():
    # With no flag, an old version of the router would offer it for chat.
    assert [model["id"] for model in _saved({"textShelf": [CHAT]}, _model(IMAGE), _model(CHAT))["models"]] == [CHAT]


def test_a_save_keeps_the_first_of_a_repeated_id():
    saved = _saved({"textShelf": [CHAT_TWO, CHAT, CHAT_TWO]}, _model(CHAT), _model(CHAT_TWO), _model(CHAT, name="again"))
    assert saved["shelves"] == {"textShelf": [CHAT_TWO, CHAT]}
    assert [model["name"] for model in saved["models"]] == [CHAT_TWO, CHAT]


@pytest.mark.parametrize(
    ("shelves", "reason"),
    [
        ({"textShelf": [CHAT], "musicShelf": []}, "不認識的架：musicShelf"),
        ({"textShelf": [CHAT], "selectorShelf": [CHAT]}, "不認識的架：selectorShelf"),
        ({"textShelf": [CHAT, "openai@gone"]}, "openai@gone"),
        ({"textShelf": CHAT}, "格式錯誤"),
        ({"textShelf": [3]}, "格式錯誤"),
        ([], "格式錯誤"),
        (None, "格式錯誤"),
    ],
)
def test_a_save_refuses_wrong_shelves(shelves, reason):
    with pytest.raises(ValueError, match=reason):
        _saved(shelves, _model(CHAT))


def test_an_allowlist_removes_a_model_only_from_the_text_shelf():
    [saved] = normalize_session_chat_language_models(
        _document(
            {"textShelf": [CHAT, IMAGE, CHAT_TWO], "imageShelf": [IMAGE], "decisionShelf": [CHAT_TWO]},
            _model(CHAT, autoTier="easy"),
            _model(CHAT_TWO, autoTier="easy"),
            _model(IMAGE, autoTier="easy"),
            autoTiers=[{"id": "easy"}],
        )
    )
    [limited] = filter_chat_language_models([saved], [CHAT_TWO])
    assert limited["shelves"] == {"textShelf": [CHAT_TWO], "imageShelf": [IMAGE], "decisionShelf": [CHAT_TWO]}
    assert [(model["id"], _flags(model), model.get("autoTier")) for model in limited["models"]] == [
        (CHAT_TWO, [], "easy"),
        (IMAGE, ["imageShelf"], None),
    ]
    assert limited["autoTiers"] == [{"id": "easy"}]
    assert filter_chat_language_models([saved], None) == [saved]
