# Test fixture, not product code: src/domain/vcr_auto.py of commit 142ecf9. Only the imports changed.
from __future__ import annotations

from typing import Any

from router_before_shelves.classroom_model_choice import PICKED_MODELS
from router_before_shelves.model_shelf import (
    is_non_text_shelf_model,
    student_side_document,
    student_side_model,
)

VCR_AUTO_MODEL_ID = "vcr-auto"

# The api_endpoint of a Selector Usage record (ADR-0097). Not a path, so it never
# collides with a real call; it counts toward token totals but not request counts.
SELECTOR_USAGE_ENDPOINT = "vcr-auto-selector"


def classroom_vscode_model_list(shipped: list[Any]) -> list[dict[str, Any]]:
    """One Copilot model named vcr-auto, fixed to the shipped text model."""
    provider, model = _shipped_text_model(shipped)
    entry = student_side_model(model)
    entry["id"] = VCR_AUTO_MODEL_ID
    entry["name"] = VCR_AUTO_MODEL_ID
    entry["vision"] = True
    entry["toolCalling"] = True
    entry["thinking"] = True
    return [
        {
            "name": provider.get("name"),
            "vendor": provider.get("vendor"),
            "apiKey": provider.get("apiKey", ""),
            "apiType": provider.get("apiType"),
            "models": [entry],
        }
    ]


def classroom_student_chat_document(
    choice: str | None,
    session_document: list[Any] | None,
    shipped: list[Any],
) -> list[Any]:
    if choice == PICKED_MODELS:
        filtered = student_side_document(session_document)
        return filtered if isinstance(filtered, list) else []
    return classroom_vscode_model_list(shipped)


def _shipped_text_model(shipped: list[Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    for provider in shipped:
        if not isinstance(provider, dict):
            continue
        models = provider.get("models")
        if not isinstance(models, list):
            continue
        for model in models:
            if (
                isinstance(model, dict)
                and isinstance(model.get("id"), str)
                and model["id"]
                and not is_non_text_shelf_model(model)
            ):
                return provider, model
    raise ValueError("shipped text model is missing")
