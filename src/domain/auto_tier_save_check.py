"""Save checks for Auto Tiers and the selector shelf (ADR-0037, ADR-0122).

Selection runs only under Automatic Models and for a Router Model Template, so only these
get the full check. Any other sitting gets the shape check, and its settings stay. A new id on
the selector shelf must be a decision model for each choice: a later change to Automatic Models
accepts each id that is already stored.
"""

from __future__ import annotations

from typing import Any

from src.domain.auto_tier import (
    AUTO_TIER_KEY,
    AUTO_TIERS_KEY,
    SELECTOR_SHELF_KEY,
    auto_tiers,
    selector_shelf_ids,
)
from src.domain.model_shelf import document_providers, text_shelf_models

TIER_COUNT_MIN = 2
TIER_COUNT_MAX = 6
TIER_NAME_LIMIT = 20
TIER_DESCRIPTION_LIMIT = 300


def check_auto_tier_document(
    document: list[Any],
    *,
    previous: list[Any] | None,
    decision_model_ids: set[str],
) -> None:
    """Refuse a save that breaks a tier or selector-shelf rule. Raises ValueError with the reason.

    ``previous`` is the stored document this save replaces: it names a deleted tier, and
    its selector-shelf ids stay accepted when the decisions list no longer shows them.
    ``decision_model_ids`` are the decision models in the Upstream Model Catalog now.
    """
    for provider in document_providers(document):
        check_auto_tiers(provider.get(AUTO_TIERS_KEY))
        _check_selector_shelf_shape(provider.get(SELECTOR_SHELF_KEY))

    tier_ids = {tier.id for tier in auto_tiers(document)}
    previous_names = {tier.id: tier.name for tier in auto_tiers(previous)}
    for model in text_shelf_models(document):
        if AUTO_TIER_KEY not in model:
            continue
        tier_id = _tier_id_of(model)
        if tier_id in tier_ids:
            continue
        if tier_id in previous_names:
            raise ValueError(
                f"難度「{previous_names[tier_id]}」還有 Model ID，不能刪除：{model['id']}"
            )
        raise _unknown_tier(model)

    check_new_selector_ids(document, previous=previous, decision_model_ids=decision_model_ids)

    if selector_shelf_ids(document):
        for model in text_shelf_models(document):
            if AUTO_TIER_KEY not in model:
                raise ValueError(
                    f"選了「誰來判斷」時，每個對話模型都要有難度：{model['id']}"
                )


def check_new_selector_ids(
    document: list[Any],
    *,
    previous: list[Any] | None,
    decision_model_ids: set[str],
) -> None:
    """Refuse a selector-shelf id that cannot judge, unless ``previous`` has it already."""
    already_stored = set(selector_shelf_ids(previous))
    for model_id in selector_shelf_ids(document):
        if model_id not in already_stored and model_id not in decision_model_ids:
            raise ValueError(f"「誰來判斷」只接受 OpenRouter 或 Ollama Cloud 的決策模型：{model_id}")


def check_auto_tier_shape(document: list[Any]) -> None:
    """Refuse only fields that the settings page cannot read. Raises ValueError with the reason.

    A tier that the teacher did not finish is accepted, because nothing uses it.
    """
    for provider in document_providers(document):
        check_auto_tiers(provider.get(AUTO_TIERS_KEY), shape_only=True)
        _check_selector_shelf_shape(provider.get(SELECTOR_SHELF_KEY))
    for model in text_shelf_models(document):
        if AUTO_TIER_KEY in model:
            _tier_id_of(model)


def _tier_id_of(model: dict[str, Any]) -> str:
    tier_id = model[AUTO_TIER_KEY]
    if not isinstance(tier_id, str):
        raise _unknown_tier(model)
    return tier_id


def _unknown_tier(model: dict[str, Any]) -> ValueError:
    return ValueError(f"Model ID {model['id']} 的難度不存在")


def check_auto_tiers(raw: Any, *, shape_only: bool = False) -> None:
    if raw is None:
        return
    if not isinstance(raw, list):
        raise ValueError("難度格式錯誤")
    if not shape_only and raw and not TIER_COUNT_MIN <= len(raw) <= TIER_COUNT_MAX:
        raise ValueError(f"難度數量必須是 {TIER_COUNT_MIN} 到 {TIER_COUNT_MAX} 個")
    ids: set[str] = set()
    names: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("難度格式錯誤")
        tier_id, name, description = item.get("id"), item.get("name"), item.get("description")
        if not isinstance(tier_id, str) or not tier_id.strip():
            raise ValueError("難度缺少 id")
        if tier_id in ids:
            raise ValueError(f"難度 id「{tier_id}」重複")
        ids.add(tier_id)
        if not isinstance(name, str) or not (shape_only or name.strip()):
            raise ValueError("難度名稱不可空白")
        if not shape_only and len(name) > TIER_NAME_LIMIT:
            raise ValueError(f"難度名稱不可超過 {TIER_NAME_LIMIT} 字：{name}")
        if not shape_only and name in names:
            raise ValueError(f"難度名稱「{name}」重複")
        names.add(name)
        if not isinstance(description, str) or not (shape_only or description.strip()):
            raise ValueError(f"難度「{name}」的難度說明不可空白")
        if not shape_only and len(description) > TIER_DESCRIPTION_LIMIT:
            raise ValueError(f"難度「{name}」的難度說明不可超過 {TIER_DESCRIPTION_LIMIT} 字")


def _check_selector_shelf_shape(raw: Any) -> None:
    if raw is None:
        return
    if not isinstance(raw, list) or not all(
        isinstance(model_id, str) and model_id.strip() for model_id in raw
    ):
        raise ValueError("「誰來判斷」格式錯誤")
