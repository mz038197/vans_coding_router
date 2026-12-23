"""Change an audio request with OpenAI parameter names into what one provider accepts (ADR 0117)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.application.audio_capability_list import AudioCapabilityList, ListedValues
from src.domain.errors import AudioParameterRefusedError

_OPENROUTER_PROVIDER = "openrouter"
# A request with no response_format gets the first of these that the model supports.
_SPEECH_FORMATS = ("mp3", "wav", "pcm")


@dataclass(frozen=True)
class AdjustedAudioRequest:
    """The request for the provider, and the OpenAI names of the parameters it does not get."""

    request: dict[str, Any]
    unused_parameters: tuple[str, ...] = ()


def adjust_speech_request(body: dict[str, Any], capabilities: AudioCapabilityList) -> AdjustedAudioRequest:
    """Adjust the body of a Speech call, whose model is a full Model ID."""
    if body.get("response_format") is not None:
        return AdjustedAudioRequest(body)
    default_format = _default_speech_format(str(body.get("model") or ""), capabilities)
    return AdjustedAudioRequest({**body, "response_format": default_format})


def _default_speech_format(model_id: str, capabilities: AudioCapabilityList) -> str:
    support = capabilities.model("speech", model_id) or {}
    formats = support.get("response_format")
    if isinstance(formats, ListedValues):
        for name in _SPEECH_FORMATS:
            if name in formats.values:
                return name
    return _SPEECH_FORMATS[0]


def adjust_transcription_request(fields: dict[str, Any], provider: str) -> AdjustedAudioRequest:
    """Adjust the form fields of a File Transcription. A list value is a repeated field.

    Raises AudioParameterRefusedError when the provider cannot take the request.
    """
    if provider != _OPENROUTER_PROVIDER:
        return AdjustedAudioRequest(fields)

    request = dict(fields)
    unused: list[str] = []

    words = _pop_values(request, "keywords")
    if words:
        request["keyterms[]"] = _pop_values(request, "keyterms") + words

    languages = _pop_values(request, "languages")
    if languages and "language" in request:
        raise AudioParameterRefusedError("language 和 languages 只能擇一使用", param="languages")
    if len(languages) > 1:
        # OpenRouter takes one language. With none, the model finds the language itself.
        unused.append("languages")
    elif languages:
        request["language"] = languages[0]
    if isinstance(request.get("language"), str):
        request["language"] = _without_region(request["language"])

    return AdjustedAudioRequest(request, tuple(unused))


def _pop_values(request: dict[str, Any], name: str) -> list[str]:
    """Remove `name` and `name[]` from the request and return all their values."""
    values: list[str] = []
    for key in (name, f"{name}[]"):
        value = request.pop(key, [])
        values.extend(value if isinstance(value, list) else [value])
    return values


def _without_region(language: str) -> str:
    return language.replace("_", "-").partition("-")[0]
