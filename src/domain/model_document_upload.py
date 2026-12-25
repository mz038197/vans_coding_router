"""The editor draft after a teacher uploads a model list file (ADR-0037, ADR-0121).

- A settings file has ``shelves``, a shelf flag or ``selectorShelf``. Its shelves, tiers and
  selector shelf replace those of the draft, so a download and then an upload changes nothing.
- Any other file has only chat models. It replaces only the text shelf. The draft keeps its
  other shelves and its selector shelf, and also its tiers when the file has none.
- A model keeps its ``autoTier`` when the resulting tiers name it.
"""

from __future__ import annotations

import copy
from typing import Any

from src.domain.auto_tier import AUTO_TIER_KEY, AUTO_TIERS_KEY, SELECTOR_SHELF_KEY, auto_tiers
from src.domain.auto_tier_save_check import check_auto_tier_shape, check_auto_tiers
from src.domain.classroom_model_choice import AUTOMATIC_MODELS
from src.domain.model_shelf import (
    SHELF_KEYS,
    SHELVES,
    SHELVES_KEY,
    TEXT_SHELF_KEY,
    checked_shelves,
    document_providers,
    shelf_model_ids,
)
from src.domain.session_model_allowlist import (
    normalize_session_chat_language_models,
    template_model_ids,
)


def uploaded_model_document(current: Any, uploaded: Any, choice: str | None) -> list[dict[str, Any]]:
    """The new draft, always with ``shelves``. Raises ValueError with the reason.

    ``current`` is the open draft, ``uploaded`` the file, and ``choice`` the Classroom Model
    Choice of the draft: as in a save, only Automatic Models needs finished tiers (ADR-0122).
    """
    if not isinstance(uploaded, list) or not all(isinstance(p, dict) for p in uploaded):
        raise ValueError("這不是模型設定檔")
    draft = normalize_session_chat_language_models(current if isinstance(current, list) else [])
    file = copy.deepcopy(uploaded)
    file_shelves = _shelves_of_file(file)

    if _is_settings_file(file):
        document = _with_shelves(file, file_shelves)
    else:
        shelves = {key: shelf_model_ids(draft, key) for key in SHELVES}
        shelves[TEXT_SHELF_KEY] = file_shelves[TEXT_SHELF_KEY]
        kept = {key: draft[0][key] for key in (AUTO_TIERS_KEY, SELECTOR_SHELF_KEY) if key in draft[0]}
        if (file_tiers := next((p[AUTO_TIERS_KEY] for p in file if AUTO_TIERS_KEY in p), None)) is not None:
            kept[AUTO_TIERS_KEY] = file_tiers
        # The first entry of a Model ID counts: a model of the file has the name and limits of the file.
        models = [{"models": provider.get("models")} for provider in file]
        document = _with_shelves([kept, *models, {"models": draft[0]["models"]}], shelves)

    tier_ids = [tier.id for tier in auto_tiers(document)]
    for model in document[0]["models"]:
        if model.get(AUTO_TIER_KEY) not in tier_ids:
            model.pop(AUTO_TIER_KEY, None)
    check_auto_tier_shape(document)
    if choice == AUTOMATIC_MODELS:
        check_auto_tiers(document[0].get(AUTO_TIERS_KEY))
    return document


def _is_settings_file(file: list[dict[str, Any]]) -> bool:
    return any(
        SHELVES_KEY in provider
        or SELECTOR_SHELF_KEY in provider
        or any(shelf_model_ids([provider], key) for key in SHELF_KEYS)
        for provider in file
    )


def _shelves_of_file(file: list[dict[str, Any]]) -> dict[str, list[str]]:
    """The shelves of the file, from ``shelves`` or from the flags. Raises ValueError when damaged."""
    known = set(template_model_ids(file))
    for provider in document_providers(file):
        shelves = provider.get(SHELVES_KEY)
        if not isinstance(shelves, dict):
            continue
        for key, ids in shelves.items():
            if isinstance(ids, list):
                # As the router does, ignore an id that has no model. A stored document can have one.
                shelves[key] = [item for item in ids if not isinstance(item, str) or item in known]
    checked_shelves(file)
    return {key: shelf_model_ids(file, key) for key in SHELVES}


def _with_shelves(document: list[dict[str, Any]], shelves: dict[str, list[str]]) -> list[dict[str, Any]]:
    """The save-time form of this document with exactly these shelves."""
    providers = [{key: value for key, value in p.items() if key != SHELVES_KEY} for p in document]
    filled = {key: ids for key, ids in shelves.items() if ids}
    return normalize_session_chat_language_models([*providers, {SHELVES_KEY: filled}])
