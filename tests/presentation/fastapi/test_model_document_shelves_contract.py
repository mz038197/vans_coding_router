"""Which models each feature lists and accepts, for old and new model documents (ADR 0121)."""

from __future__ import annotations

import pytest

from model_document_world import KINDS, TEXT_SHELF, ModelDocumentWorld


@pytest.fixture
def world(tmp_path):
    return ModelDocumentWorld(tmp_path)


def _provider(*models: object, **fields: object) -> dict:
    return {"name": "VCRouter", "vendor": "customendpoint", **fields, "models": list(models)}


def _model(model_id: str, **fields: object) -> dict:
    return {"id": model_id, "name": model_id, **fields}


CHAT_ONE, CHAT_TWO = "openrouter@z-chat", "ollama_cloud@a-chat"
FLAGGED = {
    shelf: [f"openai@z-{shelf}", f"openai@a-{shelf}"]
    for shelf in (
        "imageShelf",
        "embeddingsShelf",
        "speechShelf",
        "speechTranscriptionShelf",
        "realtimeTranscriptionShelf",
        "realtimeShelf",
        "liveShelf",
        "decisionShelf",
        "realtimeTranslationShelf",
    )
}
TIERS = [
    {"id": "easy", "name": "簡單", "description": "短問題"},
    {"id": "hard", "name": "困難", "description": "長問題"},
]

# The stored document from before `shelves`, and the models of each feature.
OLD_DOCUMENTS = {
    "no document": (None, {}),
    "empty document": ([], {}),
    "no models": ([{"name": "VCRouter"}], {}),
    "no flags": ([_provider(_model(CHAT_ONE), _model(CHAT_TWO))], {TEXT_SHELF: [CHAT_ONE, CHAT_TWO]}),
    "every flag, in two providers": (
        [
            _provider(
                _model(CHAT_ONE),
                *(_model(ids[0], **{shelf: True}) for shelf, ids in FLAGGED.items()),
            ),
            _provider(
                *(_model(ids[1], **{shelf: True}) for shelf, ids in FLAGGED.items()),
                _model(CHAT_TWO, imageShelf=False),
            ),
        ],
        {TEXT_SHELF: [CHAT_ONE, CHAT_TWO], **FLAGGED},
    ),
    "tiers and a selector": (
        [
            _provider(
                _model(CHAT_ONE, autoTier="hard"),
                _model("openrouter@typesafe/jev", decisionShelf=True),
                _model(CHAT_TWO, autoTier="easy"),
                autoTiers=TIERS,
                selectorShelf=["openrouter@typesafe/jev"],
            )
        ],
        {TEXT_SHELF: [CHAT_ONE, CHAT_TWO], "decisionShelf": ["openrouter@typesafe/jev"]},
    ),
    "damaged parts": (
        [
            None,
            5,
            {"models": 7},
            {"models": None},
            _provider(
                None,
                "x",
                {"id": 3},
                {"name": "no id", "imageShelf": True},
                {"id": "", "speechShelf": True},
                _model(CHAT_ONE, imageShelf="true"),
                _model("openai@two-flags", imageShelf=True, speechShelf=True),
                _model(CHAT_ONE, name="again"),
                _model(CHAT_TWO, autoTier="gone"),
                autoTiers=7,
                selectorShelf="x",
            ),
        ],
        {TEXT_SHELF: [CHAT_ONE, CHAT_TWO], "imageShelf": ["openai@two-flags"], "speechShelf": ["openai@two-flags"]},
    ),
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("name", OLD_DOCUMENTS)
def test_an_old_document_gives_each_feature_the_models_of_its_flags(world, name, kind):
    document, shelves = OLD_DOCUMENTS[name]
    world.check_shelves(kind, document, shelves)
