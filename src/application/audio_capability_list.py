"""Process memory for the Audio Capability List: what each OpenRouter audio model supports (ADR 0117).

It is separate from the Upstream Model Catalog: calls read this list, and teachers read that one.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Protocol

from src.infrastructure.routing.model_id import format_model_id

logger = logging.getLogger(__name__)

AUDIO_LIST_FETCH_TIMEOUT_SEC = 30.0
AUDIO_LIST_RETRY_DELAYS_SEC = (2.0, 5.0)
AUDIO_LIST_REFRESH_INTERVAL_SEC = 30 * 60

AudioCall = Literal["speech", "transcription"]
_AUDIO_CALLS: tuple[AudioCall, ...] = ("speech", "transcription")


@dataclass(frozen=True)
class ListedValues:
    """The model accepts these values."""

    values: frozenset[str]


@dataclass(frozen=True)
class ValueRange:
    """The model accepts a number from minimum to maximum, both included."""

    minimum: float
    maximum: float


@dataclass(frozen=True)
class UnknownValues:
    """The model accepts the parameter, and the list does not say which values."""


# A parameter that is not in the mapping is one that the model does not support.
ParameterSupport = ListedValues | ValueRange | UnknownValues
ModelSupport = Mapping[str, ParameterSupport]


class AudioModelsSource(Protocol):
    async def audio_models(self, call: AudioCall) -> dict[str, Any]:
        ...


class AudioCapabilityList:
    """One copy for each audio call. A failed fetch leaves the previous copy of that call."""

    def __init__(
        self,
        openrouter: AudioModelsSource | None,
        *,
        fetch_timeout_sec: float = AUDIO_LIST_FETCH_TIMEOUT_SEC,
        retry_delays_sec: tuple[float, ...] = AUDIO_LIST_RETRY_DELAYS_SEC,
    ):
        self._openrouter = openrouter
        self._fetch_timeout_sec = fetch_timeout_sec
        self._retry_delays_sec = retry_delays_sec
        self._models: dict[AudioCall, dict[str, ModelSupport]] = {call: {} for call in _AUDIO_CALLS}

    def model(self, call: AudioCall, model_id: str) -> ModelSupport | None:
        """What this Model ID supports, or None when the list has no entry for it."""
        return self._models[call].get(model_id)

    async def fill(self) -> None:
        """Fetch both lists. A failure is logged and never raised."""
        if self._openrouter is None:
            return
        failures = await asyncio.gather(*(self._fill_one(call) for call in _AUDIO_CALLS))
        reasons = [reason for reason in failures if reason]
        if reasons:
            logger.error("Audio Capability List round did not update: %s", "; ".join(reasons))

    async def _fill_one(self, call: AudioCall) -> str | None:
        """Update the copy of this call, or return why it stays as it was."""
        delays = list(self._retry_delays_sec)
        while True:
            try:
                raw = await asyncio.wait_for(self._openrouter.audio_models(call), self._fetch_timeout_sec)
                self._models[call] = _read_models(raw, call, self._models[call])
                return None
            except Exception as exc:
                if not delays:
                    return f"{call}: {type(exc).__name__}: {exc}"
            await asyncio.sleep(delays.pop(0))


def _read_models(raw: Any, call: AudioCall, previous: dict[str, ModelSupport]) -> dict[str, ModelSupport]:
    """The models of one list. An unreadable entry keeps its previous copy."""
    data = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(data, list):
        raise ValueError("the reply has no list of models")
    models: dict[str, ModelSupport] = {}
    readable = 0
    for item in data:
        upstream_id = item.get("id") if isinstance(item, dict) else None
        if not isinstance(upstream_id, str) or not upstream_id:
            continue
        model_id = format_model_id("openrouter", upstream_id)
        support = _read_model(item, call)
        if support is not None:
            readable += 1
            models[model_id] = support
        elif model_id in previous:
            models[model_id] = previous[model_id]
    if not readable:
        raise ValueError("the reply has no readable model")
    return models


def _read_model(item: dict[str, Any], call: AudioCall) -> ModelSupport | None:
    """The model level only: `endpoints` describes the single providers behind OpenRouter."""
    outputs = item.get("output_modalities")
    for output in outputs if isinstance(outputs, list) else []:
        if not isinstance(output, dict) or output.get("type") != call:
            continue
        parameters = output.get("supported_parameters")
        if isinstance(parameters, dict):
            return {name: _read_parameter(value) for name, value in parameters.items() if value is not None}
    return None


def _read_parameter(value: Any) -> ParameterSupport:
    """A shape that this router does not know is UnknownValues, so it removes and refuses nothing."""
    if not isinstance(value, dict):
        return UnknownValues()
    kind = value.get("type")
    if kind == "array":
        # A repeated parameter: what matters is the values of one item, when the list gives them.
        return _read_parameter(value.get("items"))
    if kind == "enum":
        values = value.get("values")
        if isinstance(values, list) and values and all(isinstance(item, str) for item in values):
            return ListedValues(frozenset(values))
    if kind == "range":
        minimum, maximum = value.get("min"), value.get("max")
        if _is_number(minimum) and _is_number(maximum):
            return ValueRange(minimum, maximum)
    return UnknownValues()


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
