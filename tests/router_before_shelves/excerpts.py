# Test fixture, not product code: two functions of commit 142ecf9. Only the imports changed.
# - src/infrastructure/repositories/router_repository_base.py: _with_live_transcribe_moved
# - src/application/use_cases/portal_use_case.py: PortalUseCase._checked_document
from __future__ import annotations

from typing import Any

from router_before_shelves.auto_tier_save_check import check_auto_tier_document
from router_before_shelves.model_shelf import (
    REALTIME_TRANSCRIPTION_SHELF_KEY,
    SPEECH_TRANSCRIPTION_SHELF_KEY,
    document_providers,
    is_speech_transcription_shelf_model,
)
from router_before_shelves.session_model_allowlist import (
    dump_session_chat_language_models_json,
    normalize_session_chat_language_models,
    parse_session_chat_language_models_json,
)

_LIVE_TRANSCRIBE = "openai@gpt-live-transcribe"


def _with_live_transcribe_moved(stored: str | bytes) -> str | None:
    """The document text with gpt-live-transcribe on the captions shelf, or None when nothing can move."""
    try:
        text = stored.decode("utf-8") if isinstance(stored, bytes) else stored
        document = parse_session_chat_language_models_json(text)
        moved = False
        for provider in document_providers(document):
            models = provider.get("models")
            for model in models if isinstance(models, list) else []:
                if is_speech_transcription_shelf_model(model) and model["id"] == _LIVE_TRANSCRIBE:
                    del model[SPEECH_TRANSCRIPTION_SHELF_KEY]
                    model[REALTIME_TRANSCRIPTION_SHELF_KEY] = True
                    moved = True
        if not moved:
            return None
        result = dump_session_chat_language_models_json(document)
        # A lone surrogate parses, but no database can store it again.
        result.encode("utf-8")
        return result
    except (ValueError, RecursionError):
        # A damaged document stays as it is and must not stop the start.
        return None


class PortalUseCase:
    def _checked_document(self, document: Any, *, previous: Any) -> list[dict[str, Any]]:
        """The save-time form of a sitting document or template; ValueError refuses the save."""
        normalized = normalize_session_chat_language_models(document)
        check_auto_tier_document(
            normalized,
            previous=previous,
            decision_list_ids={
                item["id"]
                for item in self._upstream_catalog.read("decisions")["models"]
                if item.get("provider") == "openrouter"
            },
        )
        return normalized
