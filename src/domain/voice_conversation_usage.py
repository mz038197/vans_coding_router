"""The usage of a Voice Conversation (ADR 0118): what OpenAI reports, what it costs, and its row."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from src.domain.errors import ServiceUnavailableError, UpstreamServiceError, VoiceConversationError

# The router waits this long at the end for the usage of an answer that it cancels, and for the last captions.
LAST_USAGE_WAIT_SECONDS = 5

# Why a conversation ended. An end that the router makes has the `code` of its VoiceConversationError.
REASON_CLIENT_CLOSE = "client_close"
REASON_UPSTREAM_ERROR = "upstream_error"
REASON_UPSTREAM_UNAVAILABLE = "upstream_unavailable"
REASON_ROUTER_ERROR = "router_error"
REASON_ROUTER_RESTARTED = "router_restarted"

_PRICE_UNIT_TOKENS = 1_000_000

_CAPTION_COMPLETED = "conversation.item.input_audio_transcription.completed"
_CAPTION_FAILED = "conversation.item.input_audio_transcription.failed"


def end_reason(failure: Exception | None) -> str:
    """The reason for the row. It is always a code, never the text of OpenAI. None: the program left."""
    if failure is None:
        return REASON_CLIENT_CLOSE
    if isinstance(failure, VoiceConversationError):
        return failure.code
    if isinstance(failure, UpstreamServiceError):
        return REASON_UPSTREAM_ERROR
    if isinstance(failure, ServiceUnavailableError):
        return REASON_UPSTREAM_UNAVAILABLE
    return REASON_ROUTER_ERROR


@dataclass(frozen=True)
class ConversationTokens:
    """Tokens as OpenAI reports them: the cached tokens are a part of the input tokens."""

    input_audio: int = 0
    input_text: int = 0
    cached_audio: int = 0
    cached_text: int = 0
    output_audio: int = 0
    output_text: int = 0

    def plus(self, other: ConversationTokens) -> ConversationTokens:
        return ConversationTokens(
            input_audio=self.input_audio + other.input_audio,
            input_text=self.input_text + other.input_text,
            cached_audio=self.cached_audio + other.cached_audio,
            cached_text=self.cached_text + other.cached_text,
            output_audio=self.output_audio + other.output_audio,
            output_text=self.output_text + other.output_text,
        )

    @property
    def input_total(self) -> int:
        return self.input_audio + self.input_text

    @property
    def output_total(self) -> int:
        return self.output_audio + self.output_text


@dataclass(frozen=True)
class TokenPrices:
    """The prices of one model, in US dollars for 1M tokens."""

    audio_input: float
    audio_input_cached: float
    audio_output: float
    text_input: float
    text_input_cached: float
    text_output: float

    def cost_usd(self, tokens: ConversationTokens) -> float:
        return (
            (tokens.input_audio - tokens.cached_audio) * self.audio_input
            + tokens.cached_audio * self.audio_input_cached
            + tokens.output_audio * self.audio_output
            + (tokens.input_text - tokens.cached_text) * self.text_input
            + tokens.cached_text * self.text_input_cached
            + tokens.output_text * self.text_output
        ) / _PRICE_UNIT_TOKENS


def _count(source: Any, name: str) -> int | None:
    value = source.get(name) if isinstance(source, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _audio_and_text(details: Any, total: int | None) -> tuple[int, int, bool]:
    """Both counts, and whether they are the whole total. An image token has no place here."""
    audio, text = _count(details, "audio_tokens"), _count(details, "text_tokens")
    whole = (audio is not None and text is not None) if total is None else (audio or 0) + (text or 0) == total
    return audio or 0, text or 0, whole


def _reported_tokens(usage: Any) -> tuple[ConversationTokens, bool]:
    """The tokens of one `response.usage`, and whether the report is whole."""
    if not isinstance(usage, dict):
        return ConversationTokens(), False
    details = usage.get("input_token_details")
    input_audio, input_text, whole_input = _audio_and_text(details, _count(usage, "input_tokens"))
    output_audio, output_text, whole_output = _audio_and_text(
        usage.get("output_token_details"), _count(usage, "output_tokens")
    )
    cached_audio, cached_text, whole_cached = _audio_and_text(
        details.get("cached_tokens_details") if isinstance(details, dict) else None,
        _count(details, "cached_tokens") or 0,
    )
    tokens = ConversationTokens(
        input_audio=input_audio,
        input_text=input_text,
        cached_audio=min(cached_audio, input_audio),
        cached_text=min(cached_text, input_text),
        output_audio=output_audio,
        output_text=output_text,
    )
    fits = (tokens.cached_audio, tokens.cached_text) == (cached_audio, cached_text)
    return tokens, whole_input and whole_output and whole_cached and fits


def _reported_seconds(usage: Any) -> float | None:
    """The seconds of one caption. None: the report does not tell them."""
    seconds = usage.get("seconds") if isinstance(usage, dict) else None
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        return None
    return float(seconds) if math.isfinite(seconds) and seconds >= 0 else None


def _captions_are_on(session: Any) -> bool:
    """Read the settings that OpenAI uses. `session.updated` always has all of them."""
    for name in ("audio", "input", "transcription"):
        session = session.get(name) if isinstance(session, dict) else None
    return session is not None


class VoiceConversationUsage:
    """Collects the usage of one conversation from the events of OpenAI."""

    def __init__(self) -> None:
        self.tokens = ConversationTokens()
        self.caption_seconds = 0.0
        # A response or a caption ended without a usage that the router can count.
        self.missing = False
        # OpenAI took the conversation. A refusal can also arrive as an `error` event or a close.
        self.begun = False
        self._open: dict[str, None] = {}
        self._done: set[str] = set()
        # The answers that OpenAI makes, or will make, and did not announce yet: the event id of each
        # `response.create`, and whether the person just stopped speaking.
        self._requests: list[str] = []
        self._answer_to_speech = False
        self._answers_speech = True
        self._speech_interrupts = True
        self._captions_on = False
        # The turns of the person whose caption did not come yet, and the captions that came.
        self._open_captions: set[str] = set()
        self._done_captions: set[tuple[str, int]] = set()

    @property
    def open_responses(self) -> tuple[str, ...]:
        """The ids of the answers that have not ended. With `conversation: "none"` there can be several."""
        return tuple(self._open)

    @property
    def is_awaited(self) -> bool:
        """The usage of an answer or a caption is still to come, also of an answer that is not announced yet."""
        return bool(self._open or self._requests or self._answer_to_speech or self._open_captions)

    def answer_requested(self, event_id: str) -> None:
        """The program asks for an answer. Call it before the event goes to OpenAI, with an id that is
        only for this request."""
        self._requests.append(event_id)

    def answer_not_requested(self, event_id: str) -> None:
        """OpenAI did not get the event, or refused it."""
        if event_id in self._requests:
            self._requests.remove(event_id)

    def collect(self, event: Mapping[str, Any]) -> bool:
        """Read one event. True: the usage changed."""
        kind = event.get("type")
        if kind != "error":
            self.begun = True
        self._expect_answers(kind, event)
        if kind == "session.updated":
            self._captions_on = _captions_are_on(event.get("session"))
        elif kind == "input_audio_buffer.committed":
            self._expect_caption(event.get("item_id"))
        elif kind in (_CAPTION_COMPLETED, _CAPTION_FAILED):
            return self._collect_caption(event)
        if kind not in ("response.created", "response.done"):
            return False
        response = event.get("response")
        response = response if isinstance(response, dict) else {}
        response_id = response.get("id")
        if isinstance(response_id, str):
            if response_id in self._done:
                return False
            if response_id not in self._open:
                self._answer_announced()
            if kind == "response.created":
                self._open[response_id] = None
                return False
            self._open.pop(response_id, None)
            self._done.add(response_id)
        elif kind == "response.created":
            return False
        tokens, whole = _reported_tokens(response.get("usage"))
        self.tokens = self.tokens.plus(tokens)
        self.missing = self.missing or not whole
        return True

    def _expect_answers(self, kind: Any, event: Mapping[str, Any]) -> None:
        if kind == "error":
            error = event.get("error")
            # Each request has an id. An error without one is about something else, or OpenAI does not say
            # what it is about: then the request stays, because a lost usage must leave a mark.
            if isinstance(error, dict):
                self.answer_not_requested(error.get("event_id"))
        elif kind == "input_audio_buffer.speech_stopped":
            if self._answers_speech and (self._speech_interrupts or not self._open):
                self._answer_to_speech = True
        elif kind in ("session.created", "session.updated"):
            source: Any = event
            for name in ("session", "audio", "input"):
                source = source.get(name) if isinstance(source, dict) else None
            if isinstance(source, dict) and "turn_detection" in source:
                detection = source["turn_detection"]
                settings = detection if isinstance(detection, dict) else {"create_response": False}
                self._answers_speech = settings.get("create_response") is not False
                self._speech_interrupts = settings.get("interrupt_response") is not False

    def _answer_announced(self) -> None:
        if self._answer_to_speech:
            self._answer_to_speech = False
        elif self._requests:
            self._requests.pop(0)

    def _expect_caption(self, item_id: Any) -> None:
        # A caption can come before the event that announces its speech. A committed turn has one part.
        if self._captions_on and isinstance(item_id, str) and (item_id, 0) not in self._done_captions:
            self._open_captions.add(item_id)

    def _collect_caption(self, event: Mapping[str, Any]) -> bool:
        item_id, index = event.get("item_id"), event.get("content_index")
        if isinstance(item_id, str):
            part = (item_id, index if isinstance(index, int) else 0)
            if part in self._done_captions:
                return False
            self._done_captions.add(part)
            self._open_captions.discard(item_id)
        # A failed caption reports no usage, and OpenAI does not say whether it costs something.
        seconds = _reported_seconds(event.get("usage"))
        self.caption_seconds += seconds or 0.0
        self.missing = self.missing or seconds is None
        return True


@dataclass(frozen=True)
class VoiceConversation:
    """One row of `voice_conversations`. It holds nothing that anybody said.

    A cost of None is unknown: the model has no price in the configuration. It is not 0.
    """

    conversation_id: str
    user_id: int
    class_id: int | None
    session_id: int | None
    model: str
    started_at: datetime
    tokens: ConversationTokens = field(default_factory=ConversationTokens)
    conversation_cost_usd: float | None = None
    caption_seconds: float = 0.0
    caption_cost_usd: float | None = 0.0
    incomplete: bool = False
    ended_at: datetime | None = None
    end_reason: str | None = None

    def with_usage(
        self, usage: VoiceConversationUsage, prices: TokenPrices | None, caption_price: float | None
    ) -> VoiceConversation:
        """`caption_price` is for one minute. Without captions their cost is 0, also when it is not known."""
        minutes = usage.caption_seconds / 60
        caption_cost = 0.0 if not minutes else None if caption_price is None else minutes * caption_price
        return replace(
            self,
            tokens=usage.tokens,
            conversation_cost_usd=None if prices is None else prices.cost_usd(usage.tokens),
            caption_seconds=usage.caption_seconds,
            caption_cost_usd=caption_cost,
            incomplete=usage.missing,
        )


@dataclass(frozen=True)
class VoiceConversationCost:
    """The cost of several conversations. `known_usd` leaves out each unknown cost."""

    conversations: int = 0
    known_usd: float = 0.0
    unknown: int = 0
    incomplete: int = 0

    @property
    def usd(self) -> float | None:
        """None when nothing but unknown costs is there, because 0 would say that it was free."""
        return None if self.unknown and not self.known_usd else self.known_usd
