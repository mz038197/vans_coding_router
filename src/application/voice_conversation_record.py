"""Keeps the row of one Voice Conversation up to date while the conversation goes on (ADR 0118)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

from src.application.relayed_session_record import RelayedSessionRecord
from src.domain.entities.auth import AuthContext
from src.domain.ports.voice_conversation_repository import VoiceConversationRepositoryPort
from src.domain.voice_conversation_usage import TokenPrices, VoiceConversation, VoiceConversationUsage


class VoiceConversationRecord(RelayedSessionRecord[VoiceConversation]):
    name = "Voice Conversation"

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
        super().__init__(clock=clock, sleep=sleep)
        self.usage = VoiceConversationUsage()
        self._repo = repo
        self._prices = prices
        self._caption_price = caption_price
        self._auth = auth
        self._model_id = model_id

    def _new_row(self, row_id: str, started_at: datetime) -> VoiceConversation:
        return VoiceConversation(
            conversation_id=row_id,
            user_id=self._auth.user_id,
            class_id=self._auth.class_id,
            session_id=self._auth.session_id,
            model=self._model_id,
            started_at=started_at,
        )

    def _with_usage(self, row: VoiceConversation) -> VoiceConversation:
        return row.with_usage(self.usage, self._prices, self._caption_price)

    def _at_end(self, row: VoiceConversation, ended_at: datetime, reason: str) -> VoiceConversation:
        return replace(
            self._with_usage(row),
            incomplete=self.usage.missing or self.usage.is_awaited,
            ended_at=ended_at,
            end_reason=reason,
        )

    def _save(self, row: VoiceConversation) -> None:
        self._repo.save_voice_conversation(row)

    def _finish(self, row: VoiceConversation) -> None:
        self._repo.finish_voice_conversation(row, counts_as_request=True)
