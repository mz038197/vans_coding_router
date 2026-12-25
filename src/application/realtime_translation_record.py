"""Keeps the row of one Realtime Translation up to date while the translation goes on (ADR 0120)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

from src.application.relayed_session_record import RelayedSessionRecord
from src.domain.entities.auth import AuthContext
from src.domain.ports.realtime_translation_repository import RealtimeTranslationRepositoryPort
from src.domain.realtime_translation_usage import (
    SECONDS_BETWEEN_WRITES,
    RealtimeTranslation,
    TranslationPrices,
    TranslationSound,
)


class RealtimeTranslationRecord(RelayedSessionRecord[RealtimeTranslation]):
    name = "Realtime Translation"
    seconds_between_writes = SECONDS_BETWEEN_WRITES

    def __init__(
        self,
        repo: RealtimeTranslationRepositoryPort,
        auth: AuthContext,
        model_id: str,
        prices: TranslationPrices,
        *,
        clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[Any]],
    ) -> None:
        super().__init__(clock=clock, sleep=sleep)
        # All the sound that went to OpenAI, with silence.
        self._sound = TranslationSound()
        self._repo = repo
        self._auth = auth
        self._model_id = model_id
        self._prices = prices

    @property
    def sound_bytes(self) -> int:
        return self._sound.all_bytes

    def sound_sent(self, sound_bytes: int, original_words_on: bool) -> None:
        """This much more sound is on its way to OpenAI. It can be before OpenAI took the translation."""
        self._sound = self._sound.plus(sound_bytes, original_words_on=original_words_on)
        self.usage_changed()

    def _new_row(self, row_id: str, started_at: datetime) -> RealtimeTranslation:
        return RealtimeTranslation(
            translation_id=row_id,
            user_id=self._auth.user_id,
            class_id=self._auth.class_id,
            session_id=self._auth.session_id,
            model=self._model_id,
            started_at=started_at,
        )

    def _with_usage(self, row: RealtimeTranslation) -> RealtimeTranslation:
        return row.with_sound(self._sound, self._prices)

    def _at_end(self, row: RealtimeTranslation, ended_at: datetime, reason: str) -> RealtimeTranslation:
        return replace(self._with_usage(row), ended_at=ended_at, end_reason=reason)

    def _save(self, row: RealtimeTranslation) -> None:
        self._repo.save_realtime_translation(row)

    def _finish(self, row: RealtimeTranslation) -> None:
        self._repo.finish_realtime_translation(row)
