"""Process memory for the Upstream Model Catalog."""

from __future__ import annotations

import asyncio
import json
import logging
import traceback
from dataclasses import dataclass
from typing import Any, Callable

from src.application.audio_capability_list import AudioCapabilityList
from src.application.upstream_model_classification import (
    FEATURES,
    TYPES,
    ModelClassification,
    audio_types,
    classify_model,
    provider_features,
)
from src.domain.errors import UpstreamServiceError, UpstreamTransportError
from src.infrastructure.config import RouterSettings, provider_has_kind_split

logger = logging.getLogger(__name__)

CATALOG_FETCH_TIMEOUT_SEC = 30.0
CATALOG_FETCH_BUDGET_SEC = 45.0
CATALOG_RETRY_DELAYS_SEC = (2.0, 5.0)
CATALOG_REFRESH_INTERVAL_SEC = 30 * 60
FAILURE_BODY_LIMIT = 500

# Teacher kind → upstream output_modalities query for a provider with a kind split.
KIND_SPLIT_MODALITIES = {
    "text": "text",
    "decisions": "decisions",
    "image": "image",
    "embeddings": "embeddings",
    "speech": "speech",
    "speech_transcription": "transcription",
}


@dataclass(frozen=True)
class _CatalogModel:
    id: str
    provider: str
    name: str
    classification: ModelClassification

    def entry(self) -> dict[str, Any]:
        return {"id": self.id, "provider": self.provider, "name": self.name}


class UpstreamModelCatalogMemory:
    """Snapshots of enabled providers. A failed fetch leaves the previous snapshot."""

    def __init__(
        self,
        settings_fn: Callable[[], RouterSettings],
        gateway: Any | None,
        *,
        fetch_timeout_sec: float = CATALOG_FETCH_TIMEOUT_SEC,
        fetch_budget_sec: float = CATALOG_FETCH_BUDGET_SEC,
        retry_delays_sec: tuple[float, ...] = CATALOG_RETRY_DELAYS_SEC,
        audio_capabilities: AudioCapabilityList | None = None,
    ):
        self._settings = settings_fn
        self._gateway = gateway
        self._fetch_timeout_sec = fetch_timeout_sec
        self._fetch_budget_sec = fetch_budget_sec
        self._retry_delays_sec = retry_delays_sec
        self._audio_capabilities = audio_capabilities or AudioCapabilityList(None)
        self._snapshots: dict[tuple[str, str | None], list[_CatalogModel]] = {}
        # The portions that the last round could not read.
        self._unread: frozenset[tuple[str, str | None]] = frozenset()

    async def fill(self) -> None:
        if self._gateway is None:
            return
        kind_split, all_models = self._provider_groups()
        tasks = [
            asyncio.create_task(self._fetch_one(name, kind, modality))
            for name in kind_split
            for kind, modality in KIND_SPLIT_MODALITIES.items()
        ]
        tasks.extend(
            asyncio.create_task(self._fetch_one(name, None, None))
            for name in all_models
        )
        if not tasks:
            return
        results = await asyncio.gather(*tasks)
        updated = dict(self._snapshots)
        failed: list[tuple[str, str]] = []
        seen: set[str] = set()
        unread: set[tuple[str, str | None]] = set()
        for provider, kind, models, reason in results:
            if models is None:
                unread.add((provider, kind))
                if provider not in seen:
                    seen.add(provider)
                    label = provider if kind is None else f"{provider} {kind}"
                    failed.append((provider, f"{label}: {reason}"))
                continue
            updated[(provider, kind)] = models
        self._snapshots = updated
        self._unread = frozenset(unread)
        if failed:
            names = ", ".join(name for name, _reason in failed)
            reasons = "\n\n".join(reason for _name, reason in failed)
            logger.error(f"Upstream Model Catalog round did not update: {names}\n{reasons}")

    def read(self, requested: str) -> dict[str, Any]:
        """The models of one kind, for the six-step wizard. It goes away with the wizard (ADR 0122)."""
        kind_split, all_models_providers = self._provider_groups()
        if requested == "all":
            providers = all_models_providers
            kind: str | None = None
        else:
            providers = kind_split
            kind = requested
        snapshots = self._snapshots
        models: list[dict[str, Any]] = []
        failed: list[str] = []
        for name in providers:
            snapshot = snapshots.get((name, kind))
            if snapshot is None:
                failed.append(name)
                continue
            models.extend(item.entry() for item in snapshot)
        unavailable = bool(providers) and not models and set(providers) <= set(failed)
        return {
            "providers": providers,
            "models": models,
            "unavailable": unavailable,
            "all_models_providers": all_models_providers,
            "kind_split_providers": kind_split,
        }

    def read_all(self) -> dict[str, Any]:
        """Each model of the enabled providers once, with what it can do (ADR 0123)."""
        kind_split, all_models = self._provider_groups()
        portions = [(name, kind) for name in kind_split for kind in KIND_SPLIT_MODALITIES]
        portions.extend((name, None) for name in all_models)
        snapshots = self._snapshots
        unread: list[str] = []
        entries: dict[str, dict[str, Any]] = {}
        found: dict[str, ModelClassification] = {}
        for portion in portions:
            provider = portion[0]
            if (portion in self._unread or portion not in snapshots) and provider not in unread:
                unread.append(provider)
            for model in snapshots.get(portion, []):
                entries.setdefault(model.id, model.entry())
                known = found.get(model.id)
                found[model.id] = known.merged(model.classification) if known else model.classification
        return {
            "models": [
                {**entry, **self._abilities(model_id, found[model_id])} for model_id, entry in entries.items()
            ],
            "provider_features": {name: provider_features(name) for name in [*kind_split, *all_models]},
            "unread_providers": unread,
        }

    def _abilities(self, model_id: str, found: ModelClassification) -> dict[str, Any]:
        # The Audio Capability List fills at its own time, so its types are read now and not at the fetch.
        types = found.types | audio_types(model_id, found.features, self._audio_capabilities)
        return {
            "features": None if found.features is None else [name for name in FEATURES if name in found.features],
            "types": [name for name in TYPES if name in types],
        }

    def _provider_groups(self) -> tuple[list[str], list[str]]:
        enabled = [
            name
            for name, provider in self._settings().providers.items()
            if provider.enabled
        ]
        kind_split = [name for name in enabled if provider_has_kind_split(name)]
        all_models = [name for name in enabled if name not in kind_split]
        return kind_split, all_models

    async def _fetch_one(
        self,
        provider: str,
        kind: str | None,
        modality: str | None,
    ) -> tuple[str, str | None, list[_CatalogModel] | None, str]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._fetch_budget_sec
        delays = list(self._retry_delays_sec)
        while True:
            try:
                raw = await asyncio.wait_for(
                    self._fetch_raw(provider, modality),
                    timeout=min(self._fetch_timeout_sec, deadline - loop.time()),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                retry = (
                    _is_transient(exc)
                    and bool(delays)
                    and loop.time() + delays[0] < deadline
                )
                logger.warning(
                    "Upstream Model Catalog fetch failed: provider=%s kind=%s retry=%s",
                    provider,
                    kind or "all",
                    retry,
                    exc_info=True,
                )
                if retry:
                    await asyncio.sleep(delays.pop(0))
                    continue
                return provider, kind, None, _failure_reason(exc)
            models = _accepted_models(raw, provider, kind)
            if models is None:
                return provider, kind, None, f"unusable model list: {_cut(raw)}"
            return provider, kind, models, ""

    async def _fetch_raw(self, provider: str, modality: str | None) -> Any:
        one = getattr(self._gateway, "provider_models", None)
        if callable(one):
            return await one(provider, output_modalities=modality)
        models_fn = getattr(self._gateway, "models", None)
        if not callable(models_fn):
            raise RuntimeError("models catalog unavailable")
        if modality:
            return await models_fn(output_modalities=modality)
        return await models_fn()


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, (UpstreamTransportError, TimeoutError)):
        return True
    if isinstance(exc, UpstreamServiceError):
        return exc.status_code == 429 or exc.status_code >= 500
    return False


def _failure_reason(exc: Exception) -> str:
    if isinstance(exc, UpstreamServiceError):
        body = (exc.details or {}).get("body")
        return f"HTTP {exc.status_code}: {_cut(body)}"
    return traceback.format_exc()


def _cut(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text[:FAILURE_BODY_LIMIT]


def _accepted_models(raw: Any, provider: str, kind: str | None) -> list[_CatalogModel] | None:
    if not isinstance(raw, dict):
        return None
    errors = raw.get("provider_errors") or {}
    models: list[_CatalogModel] = []
    for item in raw.get("data") or []:
        if not isinstance(item, dict):
            continue
        item_provider = item.get("provider")
        if item_provider not in (None, provider):
            continue
        model_id = item.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        name = item.get("name")
        models.append(
            _CatalogModel(
                id=model_id,
                provider=provider,
                name=name if isinstance(name, str) and name else model_id,
                classification=classify_model(provider, kind, model_id.removeprefix(f"{provider}@"), item),
            )
        )
    if provider in errors and not models:
        return None
    return models
