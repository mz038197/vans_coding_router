"""Keeps the row of one Voice Conversation up to date while the conversation goes on (ADR 0118)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

from src.domain.entities.auth import AuthContext
from src.domain.ports.voice_conversation_repository import VoiceConversationRepositoryPort
from src.domain.voice_conversation_usage import TokenPrices, VoiceConversation, VoiceConversationUsage

logger = logging.getLogger(__name__)

# The waits before the last write is tried again. After them the row stays open, and the next start ends it.
_LAST_WRITE_RETRY_SECONDS = (1, 4)


class VoiceConversationRecord:
    """Writes in the background: the relay never waits for the database, and a failed write never ends it.

    Each write holds the whole usage up to now, so the next one repairs a write that failed.
    """

    def __init__(
        self,
        repo: VoiceConversationRepositoryPort,
        auth: AuthContext,
        model_id: str,
        prices: TokenPrices | None,
        caption_price: float | None,
        *,
        clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[Any]],
    ) -> None:
        self.usage = VoiceConversationUsage()
        self._repo = repo
        self._prices = prices
        self._caption_price = caption_price
        self._clock = clock
        self._sleep = sleep
        self._row = VoiceConversation(
            conversation_id=uuid.uuid4().hex,
            user_id=auth.user_id,
            class_id=auth.class_id,
            session_id=auth.session_id,
            model=model_id,
            started_at=clock(),
        )
        self._changed = asyncio.Event()
        self._changed.set()  # The first write makes the row.
        self._ending = False
        self._writer = asyncio.create_task(self._write_changes())

    def usage_changed(self) -> None:
        self._changed.set()

    async def finish(self, reason: str, *, counts_as_request: bool) -> None:
        """Store the end. It never raises for the database."""
        ended_at = self._clock()
        self._ending = True
        self._changed.set()
        await asyncio.wait({self._writer})
        row = replace(
            self._current(),
            incomplete=self.usage.missing or self.usage.is_awaited,
            ended_at=ended_at,
            end_reason=reason,
        )
        for wait in (*_LAST_WRITE_RETRY_SECONDS, None):
            try:
                await asyncio.to_thread(
                    self._repo.finish_voice_conversation, row, counts_as_request=counts_as_request
                )
                return
            except Exception:
                logger.exception("The end of a Voice Conversation was not stored")
            if wait is not None:
                await self._sleep(wait)

    async def _write_changes(self) -> None:
        while True:
            await self._changed.wait()
            if self._ending:
                return
            self._changed.clear()
            try:
                await asyncio.to_thread(self._repo.save_voice_conversation, self._current())
            except Exception:
                logger.exception("The usage of a Voice Conversation was not stored")

    def _current(self) -> VoiceConversation:
        return self._row.with_usage(self.usage, self._prices, self._caption_price)
