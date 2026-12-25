"""Which Model IDs are on each shelf of a model document, and in what order.

Every reader of a Session Chat Language Models document or a Router Model Template asks
this module. No other module reads the shelf flags of a model.
"""

from __future__ import annotations

import copy
from collections.abc import Collection
from typing import Any

from src.domain.decision_model import DECISION_SHELF_KEY

# Auto Tier fields (ADR-0037); src.domain.auto_tier owns their meaning.
AUTO_TIERS_KEY = "autoTiers"
SELECTOR_SHELF_KEY = "selectorShelf"
AUTO_TIER_KEY = "autoTier"

TEXT_SHELF_KEY = "textShelf"
IMAGE_SHELF_KEY = "imageShelf"
EMBEDDINGS_SHELF_KEY = "embeddingsShelf"
SPEECH_SHELF_KEY = "speechShelf"
SPEECH_TRANSCRIPTION_SHELF_KEY = "speechTranscriptionShelf"
LIVE_SHELF_KEY = "liveShelf"
REALTIME_SHELF_KEY = "realtimeShelf"
REALTIME_TRANSCRIPTION_SHELF_KEY = "realtimeTranscriptionShelf"
REALTIME_TRANSLATION_SHELF_KEY = "realtimeTranslationShelf"
# The flags of a model. A model with no flag is on the text shelf.
SHELF_KEYS = (
    DECISION_SHELF_KEY,
    IMAGE_SHELF_KEY,
    EMBEDDINGS_SHELF_KEY,
    SPEECH_SHELF_KEY,
    SPEECH_TRANSCRIPTION_SHELF_KEY,
    LIVE_SHELF_KEY,
    REALTIME_SHELF_KEY,
    REALTIME_TRANSCRIPTION_SHELF_KEY,
    REALTIME_TRANSLATION_SHELF_KEY,
)


def enforce_single_shelf(model: dict[str, Any]) -> None:
    active = [key for key in SHELF_KEYS if model.get(key) is True]
    if len(active) > 1:
        raise ValueError("一個 Model ID 只能屬於一個架")
    for key in SHELF_KEYS:
        if model.get(key) is not True:
            model.pop(key, None)
    if active:
        # Only a text-shelf model has an Auto Tier.
        model.pop(AUTO_TIER_KEY, None)


def document_providers(document: list[Any] | None) -> list[dict[str, Any]]:
    """The provider entries of a document, skipping anything that is not one."""
    return [provider for provider in document or [] if isinstance(provider, dict)]


def shelf_models(document: list[Any] | None, shelf_key: str) -> list[dict[str, Any]]:
    """The models on one shelf in the order of the shelf, with the first entry of each Model ID."""
    found: dict[str, dict[str, Any]] = {}
    for model in _document_models(document):
        model_id = _model_id(model)
        if model_id and _is_on_shelf(model, shelf_key):
            found.setdefault(model_id, model)
    return list(found.values())


def shelf_model_ids(document: list[Any] | None, shelf_key: str) -> list[str]:
    return [model["id"] for model in shelf_models(document, shelf_key)]


def text_shelf_models(document: list[Any] | None) -> list[dict[str, Any]]:
    return shelf_models(document, TEXT_SHELF_KEY)


# Fields only the router reads. No list written for students or VS Code may carry them.
ROUTER_ONLY_MODEL_KEYS = (*SHELF_KEYS, AUTO_TIER_KEY)
# Document-level (provider entry) fields only the router reads.
ROUTER_ONLY_DOCUMENT_KEYS = (AUTO_TIERS_KEY, SELECTOR_SHELF_KEY)


def student_side_model(model: dict[str, Any]) -> dict[str, Any]:
    """A copy of one model with every router-only field removed."""
    entry = copy.deepcopy(model)
    for key in ROUTER_ONLY_MODEL_KEYS:
        entry.pop(key, None)
    return entry


def student_side_document(document: list[Any] | None) -> list[Any] | None:
    """The one outlet for Copilot lists: text-shelf models only, router-only fields removed."""
    if document is None:
        return None
    result = copy.deepcopy(document)
    for provider in result:
        if not isinstance(provider, dict):
            continue
        for key in ROUTER_ONLY_DOCUMENT_KEYS:
            provider.pop(key, None)
        models = provider.get("models")
        if not isinstance(models, list):
            continue
        provider["models"] = [
            student_side_model(model) if isinstance(model, dict) else model
            for model in models
            if _is_on_shelf(model, TEXT_SHELF_KEY)
        ]
    return result


def with_text_shelf_limited_to(document: list[Any], allowed: Collection[str]) -> list[Any]:
    """A copy with only these Model IDs on the text shelf. The other shelves do not change."""
    result = copy.deepcopy(document)
    for provider in document_providers(result):
        models = provider.get("models")
        if isinstance(models, list):
            provider["models"] = [
                model
                for model in models
                if isinstance(model, dict)
                and (model.get("id") in allowed or not _is_on_shelf(model, TEXT_SHELF_KEY))
            ]
    return result


def move_model(document: list[Any] | None, model_id: str, from_shelf: str, to_shelf: str) -> bool:
    """Move a Model ID to another shelf, in place. False when there is nothing to move."""
    moved = False
    for model in _document_models(document):
        if _model_id(model) == model_id and _is_on_shelf(model, from_shelf):
            del model[from_shelf]
            model[to_shelf] = True
            moved = True
    return moved


def _document_models(document: list[Any] | None) -> list[Any]:
    """Every entry of every `models` list, in document order, also a damaged one."""
    entries: list[Any] = []
    for provider in document_providers(document):
        models = provider.get("models")
        if isinstance(models, list):
            entries.extend(models)
    return entries


def _model_id(model: Any) -> str:
    """The Model ID of an entry, or an empty text when the entry has none."""
    model_id = model.get("id") if isinstance(model, dict) else None
    return model_id if isinstance(model_id, str) else ""


def _is_on_shelf(model: Any, shelf_key: str) -> bool:
    """What the flags of this entry say. An entry with no Model ID counts as text."""
    flags = [key for key in SHELF_KEYS if model.get(key) is True] if _model_id(model) else []
    return shelf_key in flags if shelf_key != TEXT_SHELF_KEY else not flags
