"""Change an audio request with OpenAI parameter names into what one provider accepts (ADR 0117)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable

from src.application.audio_capability_list import AudioCapabilityList, ListedValues, ModelSupport, ValueRange
from src.domain.errors import AudioModelCannotUseParameterError, AudioParameterRefusedError

_OPENROUTER_PROVIDER = "openrouter"
# A request with no response_format gets the first of these that the model supports.
_SPEECH_FORMATS = ("mp3", "wav", "pcm")
# They only tune the sound, so a model that cannot use one still answers.
_SPEECH_TUNING_PARAMETERS = ("speed", "instructions")


@dataclass(frozen=True)
class AdjustedAudioRequest:
    """The request for the provider, and the OpenAI names of the parameters it does not get."""

    request: dict[str, Any]
    unused_parameters: tuple[str, ...] = ()


def adjust_for_walk(
    model_ids: Iterable[str], adjust: Callable[[str], AdjustedAudioRequest]
) -> dict[str, AdjustedAudioRequest]:
    """The adjusted request for each model that the vcr-auto walk may try, in the same order.

    A model that cannot use a parameter is left out. When that leaves no model, the refusal is
    the one of the first model. Any other refusal is about the request, so it ends the call.
    """
    requests: dict[str, AdjustedAudioRequest] = {}
    first_refusal: AudioModelCannotUseParameterError | None = None
    for model_id in model_ids:
        try:
            requests[model_id] = adjust(model_id)
        except AudioModelCannotUseParameterError as exc:
            first_refusal = first_refusal or exc
    if first_refusal is not None and not requests:
        raise first_refusal
    return requests


def adjust_speech_request(body: dict[str, Any], capabilities: AudioCapabilityList) -> AdjustedAudioRequest:
    """Adjust the body of a Speech call, whose model is a full Model ID.

    Raises AudioModelCannotUseParameterError when the model cannot give the named response_format.
    """
    support = capabilities.model("speech", str(body.get("model") or ""))
    request = dict(body)
    unused: list[str] = []

    named_format = request.get("response_format")
    if named_format is None:
        request["response_format"] = _default_speech_format(support)
    elif not _can_use(support, "response_format", named_format):
        raise _format_refusal()

    for name in _SPEECH_TUNING_PARAMETERS:
        value = request.get(name)
        if value is None or _can_use(support, name, value):
            continue
        del request[name]
        # A speed of 1 is the normal speed, so its removal changes nothing.
        if (name, value) != ("speed", 1):
            unused.append(name)

    return AdjustedAudioRequest(request, tuple(unused))


def _format_refusal() -> AudioModelCannotUseParameterError:
    return AudioModelCannotUseParameterError(
        "模型不支援指定的 response_format，請換一種格式", param="response_format"
    )


def _default_speech_format(support: ModelSupport | None) -> str:
    formats = (support or {}).get("response_format")
    if isinstance(formats, ListedValues):
        for name in _SPEECH_FORMATS:
            if name in formats.values:
                return name
    return _SPEECH_FORMATS[0]


def _can_use(support: ModelSupport | None, name: str, value: Any) -> bool:
    """False only when the list has an entry for the model that leaves out the parameter or the value."""
    if support is None:
        return True
    match support.get(name):
        case None:
            return False
        case ListedValues(values) if isinstance(value, str):
            return value in values
        case ValueRange(minimum, maximum) if isinstance(value, (int, float)):
            return minimum <= value <= maximum
        case _:
            return True


def asks_for_stream(fields: dict[str, Any]) -> bool:
    """Whether the form fields of a File Transcription ask for streamed output."""
    return str(fields.get("stream", "")).lower() in {"1", "true", "yes"}


def adjust_transcription_request(
    fields: dict[str, Any], provider: str, capabilities: AudioCapabilityList
) -> AdjustedAudioRequest:
    """Adjust the form fields of a File Transcription, whose model is a full Model ID.

    A list value is a repeated field.

    Raises AudioParameterRefusedError when the provider cannot take the request, and
    AudioModelCannotUseParameterError when the model cannot give the named response_format or a stream.
    """
    if provider != _OPENROUTER_PROVIDER:
        return AdjustedAudioRequest(fields)

    support = capabilities.model("transcription", str(fields.get("model") or ""))
    request = dict(fields)
    unused: list[str] = []

    # This refusal is first: it ends a vcr-auto call, also when the ones below would leave the model out.
    languages = _pop_values(request, "languages")
    if languages and "language" in request:
        raise AudioParameterRefusedError("language 和 languages 只能擇一使用", param="languages")
    if not all(_can_use(support, "response_format", value) for value in _values(request.get("response_format", []))):
        raise _format_refusal()
    if asks_for_stream(request):
        # OpenRouter documents no stream for this call, so this does not depend on the list.
        raise AudioModelCannotUseParameterError("模型不支援 stream，請拿掉 stream", param="stream")

    words = _pop_values(request, "keywords")
    if words and not _can_use(support, "keyterms", words):
        unused.append("keywords")
    elif words:
        request["keyterms[]"] = _pop_values(request, "keyterms") + words

    if len(languages) > 1:
        # OpenRouter takes one language. With none, the model finds the language itself.
        unused.append("languages")
    elif languages:
        request["language"] = languages[0]
    if "language" in request:
        # The last value of a repeated `language` counts.
        request["language"] = _without_region(_values(request["language"])[-1])

    return AdjustedAudioRequest(request, tuple(unused))


def _pop_values(request: dict[str, Any], name: str) -> list[str]:
    """Remove `name` and `name[]` from the request and return all their values."""
    values: list[str] = []
    for key in (name, f"{name}[]"):
        values.extend(_values(request.pop(key, [])))
    return values


def _values(field: Any) -> list[Any]:
    return field if isinstance(field, list) else [field]


def _without_region(language: str) -> str:
    return language.replace("_", "-").partition("-")[0]
