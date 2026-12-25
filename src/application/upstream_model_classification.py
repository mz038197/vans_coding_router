"""What a model in the Upstream Model Catalog can do, read from one entry of its provider's list (ADR 0123)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.application.audio_capability_list import AudioCapabilityList
from src.application.openai_model_families import openai_model_features
from src.domain.decision_model import DECISION_SHELF_KEY
from src.domain.model_shelf import (
    EMBEDDINGS_SHELF_KEY,
    IMAGE_SHELF_KEY,
    LIVE_SHELF_KEY,
    REALTIME_SHELF_KEY,
    REALTIME_TRANSCRIPTION_SHELF_KEY,
    REALTIME_TRANSLATION_SHELF_KEY,
    SPEECH_SHELF_KEY,
    SPEECH_TRANSCRIPTION_SHELF_KEY,
    TEXT_SHELF_KEY,
)

FEATURES = (
    TEXT_SHELF_KEY,
    IMAGE_SHELF_KEY,
    EMBEDDINGS_SHELF_KEY,
    SPEECH_SHELF_KEY,
    SPEECH_TRANSCRIPTION_SHELF_KEY,
    REALTIME_TRANSCRIPTION_SHELF_KEY,
    REALTIME_SHELF_KEY,
    LIVE_SHELF_KEY,
    DECISION_SHELF_KEY,
    REALTIME_TRANSLATION_SHELF_KEY,
)
# 看圖片, 思考, 工具, 可以改圖, 可以調速度, 可以指定語氣, 可以給提示詞
TYPES = ("vision", "thinking", "tools", "image_edit", "speed", "instructions", "prompt")

# The calls that the router can send to each provider. Any other provider has chat only.
_PROVIDER_FEATURES = {
    "openrouter": {
        TEXT_SHELF_KEY,
        IMAGE_SHELF_KEY,
        EMBEDDINGS_SHELF_KEY,
        SPEECH_SHELF_KEY,
        SPEECH_TRANSCRIPTION_SHELF_KEY,
        DECISION_SHELF_KEY,
    },
    # No 生圖: OpenAI has another address for it than the router uses.
    "openai": {
        TEXT_SHELF_KEY,
        EMBEDDINGS_SHELF_KEY,
        SPEECH_SHELF_KEY,
        SPEECH_TRANSCRIPTION_SHELF_KEY,
        REALTIME_TRANSCRIPTION_SHELF_KEY,
        REALTIME_SHELF_KEY,
        LIVE_SHELF_KEY,
        REALTIME_TRANSLATION_SHELF_KEY,
    },
    "ollama_cloud": {TEXT_SHELF_KEY, DECISION_SHELF_KEY},
}

# The kinds of KIND_SPLIT_MODALITIES.
_OPENROUTER_KIND_FEATURES = {
    "text": TEXT_SHELF_KEY,
    "decisions": DECISION_SHELF_KEY,
    "image": IMAGE_SHELF_KEY,
    "embeddings": EMBEDDINGS_SHELF_KEY,
    "speech": SPEECH_SHELF_KEY,
    "speech_transcription": SPEECH_TRANSCRIPTION_SHELF_KEY,
}
_OLLAMA_FEATURES = {"completion": TEXT_SHELF_KEY, "decision": DECISION_SHELF_KEY}
# Kinds of Ollama model that the router has no call for.
_OLLAMA_UNUSED_KINDS = {"embedding", "image"}


@dataclass(frozen=True)
class ModelClassification:
    """``features`` is None when the router does not know them, and empty when no feature uses the model."""

    features: frozenset[str] | None
    types: frozenset[str] = frozenset()

    def merged(self, other: ModelClassification) -> ModelClassification:
        """The classification of a model that is on two lists of its provider."""
        features = self.features if other.features is None else (self.features or frozenset()) | other.features
        return ModelClassification(features, self.types | other.types)


def provider_features(provider: str) -> list[str]:
    """The features that the router can send to this provider, in the order of the settings page."""
    sendable = _PROVIDER_FEATURES.get(provider, {TEXT_SHELF_KEY})
    return [feature for feature in FEATURES if feature in sendable]


def classify_model(provider: str, kind: str | None, upstream_id: str, entry: dict[str, Any]) -> ModelClassification:
    """Classify one entry of a provider's list. ``kind`` is the list it is on, when the provider has several."""
    match provider:
        case "openrouter":
            found = _openrouter(kind, entry)
        case "ollama_cloud":
            found = _ollama_cloud(entry)
        case "anthropic":
            found = _anthropic(entry)
        case "openai":
            features = openai_model_features(upstream_id)
            found = ModelClassification(None if features is None else frozenset(features))
        case _:
            found = ModelClassification(None)
    if found.features is None:
        return found
    return ModelClassification(found.features.intersection(provider_features(provider)), found.types)


def audio_types(model_id: str, features: frozenset[str] | None, capabilities: AudioCapabilityList) -> frozenset[str]:
    """The types of a sound model, from the Audio Capability List."""
    types: set[str] = set()
    if features and SPEECH_SHELF_KEY in features:
        types |= {"speed", "instructions"}.intersection(capabilities.model("speech", model_id) or ())
    if features and SPEECH_TRANSCRIPTION_SHELF_KEY in features:
        types |= {"prompt"}.intersection(capabilities.model("transcription", model_id) or ())
    return frozenset(types)


def _openrouter(kind: str | None, entry: dict[str, Any]) -> ModelClassification:
    feature = _OPENROUTER_KIND_FEATURES.get(kind or "")
    if feature is None:
        return ModelClassification(None)
    architecture = entry.get("architecture")
    inputs = _names(architecture.get("input_modalities")) if isinstance(architecture, dict) else set()
    types: set[str] = set()
    if feature == TEXT_SHELF_KEY:
        parameters = _names(entry.get("supported_parameters"))
        if "image" in inputs:
            types.add("vision")
        if "reasoning" in parameters:
            types.add("thinking")
        if "tools" in parameters:
            types.add("tools")
    elif feature == IMAGE_SHELF_KEY and "image" in inputs:
        # An image model takes a picture to change it.
        types.add("image_edit")
    return ModelClassification(frozenset({feature}), frozenset(types))


def _ollama_cloud(entry: dict[str, Any]) -> ModelClassification:
    capabilities = _names(entry.get("capabilities"))
    types = capabilities & {"vision", "thinking", "tools"}
    features = {feature for name, feature in _OLLAMA_FEATURES.items() if name in capabilities}
    if not features and not capabilities & _OLLAMA_UNUSED_KINDS:
        return ModelClassification(None, frozenset(types))
    return ModelClassification(frozenset(features), frozenset(types))


def _anthropic(entry: dict[str, Any]) -> ModelClassification:
    # https://platform.claude.com/docs/en/api/models/list: it has no field for the tools of a caller.
    capabilities = entry.get("capabilities")
    types = set()
    for name, model_type in (("image_input", "vision"), ("thinking", "thinking")):
        support = capabilities.get(name) if isinstance(capabilities, dict) else None
        if isinstance(support, dict) and support.get("supported") is True:
            types.add(model_type)
    return ModelClassification(frozenset({TEXT_SHELF_KEY}), frozenset(types))


def _names(value: Any) -> set[str]:
    return {item for item in value if isinstance(item, str)} if isinstance(value, list) else set()
