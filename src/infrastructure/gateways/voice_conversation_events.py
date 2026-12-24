"""The rules of a Voice Conversation (ADR 0118) for the events that the router relays."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable, Collection
from contextlib import suppress
from typing import Any

from websockets.exceptions import ConnectionClosed

from src.domain.client_event_rules import ClientEventRefused
from src.domain.voice_conversation import opening_session_update
from src.domain.voice_conversation_end import is_activity_from_openai, is_activity_of_program
from src.domain.voice_conversation_settings import check_client_event
from src.domain.voice_conversation_usage import LAST_USAGE_WAIT_SECONDS, VoiceConversationUsage
from src.domain.voice_conversation_words import VoiceConversationWords
from src.infrastructure.gateways.relayed_session import SendToOpenAI, ToProgram

_SOUND = "response.output_audio.delta"


class VoiceConversationEvents:
    """The `SessionEvents` of one conversation: its settings, answers, usage and words."""

    openai_left = "OpenAI 結束了這次對話，請重新開始"
    last_events_seconds = LAST_USAGE_WAIT_SECONDS

    def __init__(
        self,
        model_names: Collection[str],
        words: VoiceConversationWords,
        *,
        usage: VoiceConversationUsage,
        begun: Callable[[], None],
        usage_changed: Callable[[], None],
        active: Callable[[], None],
    ) -> None:
        # The names that the program can use for the model of this conversation.
        self._model_names = model_names
        self._words = words
        self._usage = usage
        # Called one time, at the first event that shows that OpenAI took the conversation.
        self._begun = begun
        self._usage_changed = usage_changed
        # Called for each event that shows that somebody uses the conversation.
        self._active = active
        # Each `response.create`: the id that OpenAI gets, and the id that the program chose.
        self._request_ids: dict[str, str | None] = {}
        self._openai_event_seen = asyncio.Event()

    def opening(self) -> dict[str, Any]:
        return opening_session_update()

    async def from_program(self, text: str | None, send: SendToOpenAI) -> dict[str, Any] | None:
        try:
            checked = check_client_event(text, self._model_names)
        except ClientEventRefused as refused:
            return refused.as_event()
        if is_activity_of_program(checked.kind):
            self._active()
        if checked.kind != "response.create":
            await send(checked.text)
            return None
        # Always an id of the router: a program can choose none, or the same one for several events.
        # Then an error of OpenAI would not tell whether it is about this request.
        request_id = f"vcr_{uuid.uuid4().hex}"
        self._request_ids[request_id] = checked.event_id
        self._usage.answer_requested(request_id)
        try:
            await send(checked.with_event_id(request_id).text)
        except ConnectionClosed:
            self._usage.answer_not_requested(request_id)
            raise
        return None

    def from_openai(self, event: dict[str, Any], text: str) -> ToProgram:
        had_begun = self._usage.begun
        usage_changed = self._usage.collect(event)
        if self._usage.begun and not had_begun:
            self._begun()
        if usage_changed:
            self._usage_changed()
        if is_activity_from_openai(event.get("type")):
            self._active()
        self._openai_event_seen.set()
        self._words.hear(event)
        return ToProgram(self._with_id_of_program(event, text), is_sound=event.get("type") == _SOUND)

    def awaits_last_events(self) -> bool:
        """For the usage of the answers that are open or about to start, and for the last captions."""
        return self._usage.is_awaited

    async def finish(self, send: SendToOpenAI) -> None:
        """Cancel the open answers. Ends when no answer is open or expected, and no caption is on its way.

        Each cancel has an id: without one it stops only the default answer.
        """
        cancelled: set[str] = set()
        while self._usage.is_awaited:
            self._openai_event_seen.clear()
            for response_id in self._usage.open_responses:
                if response_id in cancelled:
                    continue
                cancelled.add(response_id)
                # A closed connection can still hold events that OpenAI sent before the close.
                with suppress(ConnectionClosed):
                    await send(json.dumps({"type": "response.cancel", "response_id": response_id}))
            await self._openai_event_seen.wait()

    def _with_id_of_program(self, event: dict[str, Any], text: str) -> str:
        """An error about a `response.create` names the id of the router. The program gets its own one, or null."""
        error = event.get("error")
        request_id = error.get("event_id") if event.get("type") == "error" and isinstance(error, dict) else None
        if not isinstance(request_id, str) or request_id not in self._request_ids:
            return text
        return json.dumps({**event, "error": {**error, "event_id": self._request_ids[request_id]}})
