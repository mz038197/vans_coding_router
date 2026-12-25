"""The usage of a Realtime Translation (ADR 0120): the length of its sound, the estimated cost, and its row.

OpenAI bills the length of the sound and reports no usage, so the router counts what it sends.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime

# 24 kHz, one channel, 16 bits: the only sound that OpenAI takes in a translation.
SOUND_BYTES_PER_SECOND = 48_000
# The program sends sound all the time, so the row does not follow each piece of it.
SECONDS_BETWEEN_WRITES = 15


class OriginalWordsSetting:
    """Whether the sound that goes to OpenAI now also costs the price of the original words.

    OpenAI takes the events in their order, so the sound after a `session.update` has the new setting already
    before OpenAI answers. It answers each update in the same order, with `session.updated` or an `error`.
    """

    def __init__(self) -> None:
        self._confirmed_on = False
        # The updates without an answer, oldest first. None: the update does not name the original words.
        self._waiting: deque[bool | None] = deque()

    @property
    def is_on(self) -> bool:
        return next((on for on in reversed(self._waiting) if on is not None), self._confirmed_on)

    def asked(self, on: bool | None) -> None:
        self._waiting.append(on)

    def confirmed(self, on: bool) -> None:
        self._confirmed_on = on
        self.refused()

    def refused(self) -> None:
        """An `error` can also be about another event. The setting is right again when no update waits for an answer."""
        if self._waiting:
            self._waiting.popleft()


@dataclass(frozen=True)
class TranslationSound:
    """The sound that OpenAI got, in bytes, with silence."""

    all_bytes: int = 0
    # The part of it that OpenAI got while the original words were on.
    original_words_bytes: int = 0

    def plus(self, sound_bytes: int, *, original_words_on: bool) -> TranslationSound:
        return TranslationSound(
            self.all_bytes + sound_bytes, self.original_words_bytes + (sound_bytes if original_words_on else 0)
        )


@dataclass(frozen=True)
class TranslationPrices:
    """US dollars for one minute of sound. None: it is not known."""

    translation: float | None
    # OpenAI bills the original words on top of the translation, as a model of their own.
    original_words: float | None

    def cost_usd(self, sound: TranslationSound) -> float | None:
        """None: a part of the cost is not known."""
        translation = _cost(sound.all_bytes, self.translation)
        # A missing price does not matter while nobody uses the original words.
        original_words = _cost(sound.original_words_bytes, self.original_words) if sound.original_words_bytes else 0.0
        return None if translation is None or original_words is None else translation + original_words


def _cost(sound_bytes: int, price: float | None) -> float | None:
    return None if price is None else sound_bytes / SOUND_BYTES_PER_SECOND / 60 * price


@dataclass(frozen=True)
class RealtimeTranslation:
    """One row of `realtime_translations`. It holds nothing that anybody said.

    A cost of None is unknown: a model that it used has no price in the configuration. It is not 0.
    """

    translation_id: str
    user_id: int
    class_id: int | None
    session_id: int | None
    model: str
    started_at: datetime
    sound_seconds: float = 0.0
    cost_usd: float | None = None
    ended_at: datetime | None = None
    end_reason: str | None = None

    def with_sound(self, sound: TranslationSound, prices: TranslationPrices) -> RealtimeTranslation:
        return replace(self, sound_seconds=sound.all_bytes / SOUND_BYTES_PER_SECOND, cost_usd=prices.cost_usd(sound))
