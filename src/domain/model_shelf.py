"""Which Model IDs are on each shelf of a model document, and in what order.

Every reader of a Session Chat Language Models document or a Router Model Template asks
this module. No other module reads the shelf flags of a model.

A document has one of two forms (ADR 0121):

- With ``shelves``, beside ``autoTiers``: ``{"textShelf": ["provider@model", ...], ...}``. Only
  this field decides the shelves and their order. A Model ID can be on more than one shelf.
- Without it, the flags of each model decide, in document order.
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

SHELVES_KEY = "shelves"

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
# The names that `shelves` can have.
SHELVES = (TEXT_SHELF_KEY, *SHELF_KEYS)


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


def has_shelves(document: list[Any] | None) -> bool:
    return _stored_shelves(document) is not None


def shelf_models(document: list[Any] | None, shelf_key: str) -> list[dict[str, Any]]:
    """The models on one shelf in the order of the shelf, with the first entry of each Model ID."""
    shelves = _stored_shelves(document)
    if shelves is not None:
        entries = _entry_of_each_id(document)
        # An old version of the router can remove an entry and leave its id here.
        ids = [model_id for model_id in shelves.get(shelf_key, []) if isinstance(model_id, str)]
        return [entries[model_id] for model_id in dict.fromkeys(ids) if model_id in entries]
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
ROUTER_ONLY_DOCUMENT_KEYS = (AUTO_TIERS_KEY, SELECTOR_SHELF_KEY, SHELVES_KEY)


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
    with_shelves = has_shelves(result)
    text_models = text_shelf_models(result)
    for provider in document_providers(result):
        for key in ROUTER_ONLY_DOCUMENT_KEYS:
            provider.pop(key, None)
        models = provider.get("models")
        if not isinstance(models, list):
            continue
        if with_shelves:
            own = {id(model) for model in models}
            provider["models"] = [student_side_model(model) for model in text_models if id(model) in own]
            continue
        provider["models"] = [
            student_side_model(model) if isinstance(model, dict) else model
            for model in models
            if _is_on_shelf(model, TEXT_SHELF_KEY)
        ]
    return result


def checked_shelves(document: list[Any]) -> dict[str, list[str]]:
    """The `shelves` that a save stores: each id one time on a shelf. Raises ValueError with the reason."""
    entries = _entry_of_each_id(document)
    checked: dict[str, list[str]] = {}
    for provider in document_providers(document):
        if SHELVES_KEY not in provider:
            continue
        shelves = provider[SHELVES_KEY]
        if not isinstance(shelves, dict):
            raise ValueError("架的格式錯誤")
        for shelf_key, ids in shelves.items():
            if shelf_key not in SHELVES:
                raise ValueError(f"不認識的架：{shelf_key}")
            if not isinstance(ids, list) or not all(isinstance(model_id, str) for model_id in ids):
                raise ValueError(f"架的格式錯誤：{shelf_key}")
            for model_id in ids:
                if model_id not in entries:
                    raise ValueError(f"架上的 Model ID 沒有對應的模型：{model_id}")
            checked[shelf_key] = list(dict.fromkeys([*checked.get(shelf_key, []), *ids]))
    return checked


def document_with_shelves(document: list[Any], shelves: dict[str, list[str]]) -> list[dict[str, Any]]:
    """A copy with exactly these shelves, and with the flags that an old version of the router reads.

    An old version knows one shelf for each model. It thus reads a text-shelf model as chat only.
    A model that is on no shelf goes away, because an old version would read it as chat too.
    """
    provider: dict[str, Any] = {}
    for item in document_providers(document):
        provider = {**item, **provider}
    entries = _entry_of_each_id(document)
    models: list[dict[str, Any]] = []
    for model_id in dict.fromkeys(model_id for key in SHELVES for model_id in shelves.get(key, [])):
        model = {key: value for key, value in entries[model_id].items() if key not in SHELF_KEYS}
        if model_id not in shelves.get(TEXT_SHELF_KEY, []):
            model.pop(AUTO_TIER_KEY, None)
            model.update({key: True for key in SHELF_KEYS if model_id in shelves.get(key, [])})
        models.append(model)
    return copy.deepcopy([{**provider, SHELVES_KEY: shelves, "models": models}])


def with_text_shelf_limited_to(document: list[Any], allowed: Collection[str]) -> list[Any]:
    """A copy with only these Model IDs on the text shelf. The other shelves do not change."""
    stored = _stored_shelves(document)
    if stored is not None:
        shelves = {key: shelf_model_ids(document, key) for key in SHELVES if key in stored}
        if TEXT_SHELF_KEY in shelves:
            shelves[TEXT_SHELF_KEY] = [model_id for model_id in shelves[TEXT_SHELF_KEY] if model_id in allowed]
        return document_with_shelves(document, shelves)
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
    """Move a Model ID to another shelf, in place. False when there is nothing to move.

    It moves only a flag. A document with `shelves` already has the choice of its teacher.
    """
    if has_shelves(document):
        return False
    moved = False
    for model in _document_models(document):
        if _model_id(model) == model_id and _is_on_shelf(model, from_shelf):
            del model[from_shelf]
            model[to_shelf] = True
            moved = True
    return moved


def _stored_shelves(document: list[Any] | None) -> dict[str, list[Any]] | None:
    """The `shelves` of a document as stored. None: the flags of the models decide."""
    found: dict[str, list[Any]] | None = None
    for provider in document_providers(document):
        shelves = provider.get(SHELVES_KEY)
        if not isinstance(shelves, dict):
            continue
        found = found or {}
        for shelf_key, ids in shelves.items():
            if isinstance(ids, list):
                found[shelf_key] = [*found.get(shelf_key, []), *ids]
    return found


def _entry_of_each_id(document: list[Any] | None) -> dict[str, dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    for model in _document_models(document):
        if model_id := _model_id(model):
            entries.setdefault(model_id, model)
    return entries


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
