"""The usage of a Realtime Translation (ADR 0120): the length of its sound, the estimated cost, and its row.

OpenAI bills the length of the sound and reports no usage, so the router counts what it sends.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

# 24 kHz, one channel, 16 bits: the only sound that OpenAI takes in a translation.
SOUND_BYTES_PER_SECOND = 48_000
# The program sends sound all the time, so the row does not follow each piece of it.
SECONDS_BETWEEN_WRITES = 15


@dataclass(frozen=True)
class RealtimeTranslation:
    """One row of `realtime_translations`. It holds nothing that anybody said.

    A cost of None is unknown: the model has no price in the configuration. It is not 0.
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

    def with_sound(self, sound_bytes: int, price: float | None) -> RealtimeTranslation:
        """`sound_bytes` is all the sound that OpenAI got, with silence. `price` is for one minute."""
        seconds = sound_bytes / SOUND_BYTES_PER_SECOND
        return replace(self, sound_seconds=seconds, cost_usd=None if price is None else seconds / 60 * price)
