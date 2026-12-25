"""The rules of a Realtime Translation (ADR 0120) for the events that the router relays."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from websockets.exceptions import ConnectionClosed

from src.domain.client_event_rules import ClientEventRefused
from src.domain.errors import UpstreamTransportError
from src.domain.realtime_translation import LAST_TRANSLATION_WAIT_SECONDS, opening_session_update
from src.domain.realtime_translation_end import (
    MOST_SOUND_BYTES,
    RealtimeTranslationTooMuchSoundError,
    is_new_translated_text,
)
from src.domain.realtime_translation_settings import CLOSE, UPDATE, check_translation_event
from src.domain.realtime_translation_usage import OriginalWordsSetting
from src.domain.realtime_translation_words import RealtimeTranslationWords
from src.domain.session_words import transcription_is_on
from src.infrastructure.gateways.relayed_session import SendToOpenAI, ToProgram

_CLOSED = "session.closed"
_UPDATED = "session.updated"
_ERROR = "error"
_SOUND = "session.output_audio.delta"


class RealtimeTranslationEvents:
    """The `SessionEvents` of one translation."""

    openai_left = "OpenAI 結束了這次口譯，請重新開始"
    last_events_seconds = LAST_TRANSLATION_WAIT_SECONDS

    def __init__(
        self,
        words: RealtimeTranslationWords,
        *,
        begun: Callable[[], None],
        sound_bytes: Callable[[], int],
        sound_sent: Callable[[int, bool], None],
        active: Callable[[], None],
    ) -> None:
        self._words = words
        # Called one time, at the first event that shows that OpenAI took the translation.
        self._begun = begun
        # All the sound that went to OpenAI, in bytes.
        self._sound_bytes = sound_bytes
        # Called with the length in bytes, and whether the original words are on, when the sound is on its
        # way to OpenAI.
        self._sound_sent = sound_sent
        # Called for each sign that somebody uses the translation.
        self._active = active
        self._original_words = OriginalWordsSetting()
        # The program or the router asked OpenAI to end the session.
        self._close_asked = False
        self._closed = asyncio.Event()

    def opening(self) -> dict[str, Any]:
        self._original_words.asked(False)
        return opening_session_update()

    async def from_program(self, text: str | None, send: SendToOpenAI) -> dict[str, Any] | None:
        try:
            checked = check_translation_event(text)
        except ClientEventRefused as refused:
            return refused.as_event()
        if checked.kind == CLOSE:
            self._close_asked = True
        if self._sound_bytes() + checked.sound_bytes > MOST_SOUND_BYTES:
            raise RealtimeTranslationTooMuchSoundError()
        if checked.kind == UPDATE:
            self._original_words.asked(checked.original_words_on)
        original_words_on = self._original_words.is_on
        try:
            await send(checked.text)
        except asyncio.CancelledError:
            # The end stops a send that waits for the network. `websockets` wrote the sound before that wait,
            # so OpenAI can get it and bill it.
            self._sound_sent(checked.sound_bytes, original_words_on)
            raise
        if checked.sound_bytes:
            self._sound_sent(checked.sound_bytes, original_words_on)
            if self._sound_bytes() >= MOST_SOUND_BYTES:
                raise RealtimeTranslationTooMuchSoundError()
        return None

    def from_openai(self, event: dict[str, Any], text: str) -> ToProgram:
        had_begun = self._words.begun
        self._words.hear(event)
        if self._words.begun and not had_begun:
            self._begun()
        if is_new_translated_text(event):
            self._active()
        kind = event.get("type")
        if kind == _UPDATED:
            self._original_words.confirmed(transcription_is_on(event.get("session")))
        elif kind == _ERROR:
            self._original_words.refused()
        if kind == _CLOSED:
            if not self._close_asked:
                raise UpstreamTransportError(self.openai_left)
            self._closed.set()
        return ToProgram(text, is_sound=kind == _SOUND, is_last=kind == _CLOSED)

    def awaits_last_events(self) -> bool:
        return not self._closed.is_set()

    async def finish(self, send: SendToOpenAI) -> None:
        """Ask OpenAI to end the session, if the program did not ask yet. Ends when OpenAI ended it."""
        if not self._close_asked:
            self._close_asked = True
            # A closed connection can still hold events that OpenAI sent before the close.
            with suppress(ConnectionClosed):
                await send(json.dumps({"type": CLOSE}))
        await self._closed.wait()
