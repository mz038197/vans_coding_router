"""Make the router of a test work as the version of commit 142ecf9."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from router_before_shelves import excerpts, model_shelf, session_model_allowlist, vcr_auto
from src.application.upstream_model_catalog import UpstreamModelCatalogMemory
from src.application.use_cases import api_use_case, portal_use_case
from src.infrastructure.repositories import router_repository_base


@contextmanager
def old_version() -> Iterator[None]:
    """Inside this block, the old modules read, save and start.

    The HTTP routes and the SQL statements are those of `src`. They are the same in both versions.
    The old save check reads the decision models by kind. `src` has only one catalog, so `_read` takes them from it.
    Two other parts are also those of `src`: the choice of a chat model by Auto Tier, and the refusal of
    `intent=transcription` for a model of the realtime shelf.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(router_repository_base, "shelf_model_ids", model_shelf.shelf_model_ids)
        patch.setattr(router_repository_base, "student_side_document", model_shelf.student_side_document)
        patch.setattr(router_repository_base, "allowlist_from_document", _text_model_ids)
        patch.setattr(
            router_repository_base, "filter_chat_language_models", session_model_allowlist.filter_chat_language_models
        )
        patch.setattr(router_repository_base, "_with_live_transcribe_moved", excerpts._with_live_transcribe_moved)
        patch.setattr(api_use_case, "shelf_model_ids", _shelf_model_ids)
        patch.setattr(portal_use_case, "student_side_document", model_shelf.student_side_document)
        patch.setattr(
            portal_use_case, "classroom_student_chat_document", vcr_auto.classroom_student_chat_document
        )
        patch.setattr(portal_use_case, "validate_allowlist", session_model_allowlist.validate_allowlist)
        patch.setattr(portal_use_case.PortalUseCase, "_checked_document", _checked_document)
        patch.setattr(UpstreamModelCatalogMemory, "read", _read, raising=False)
        yield


def _text_model_ids(document: list[Any] | None) -> list[str] | None:
    """The old version read the text shelf with these two functions, in the repository and for a personal key."""
    return session_model_allowlist.allowlist_from_document(model_shelf.student_side_document(document))


def _shelf_model_ids(document: list[Any] | None, shelf_key: str) -> list[str]:
    if shelf_key == "textShelf":
        return _text_model_ids(document) or []
    return model_shelf.shelf_model_ids(document, shelf_key)


def _checked_document(self: Any, document: Any, *, previous: Any, **_later_arguments: Any) -> list[dict[str, Any]]:
    return excerpts.PortalUseCase._checked_document(self, document, previous=previous)


def _read(self: UpstreamModelCatalogMemory, requested: str) -> dict[str, Any]:
    assert requested == "decisions"
    return {"models": [item for item in self.read_all()["models"] if "decisionShelf" in (item["features"] or [])]}
