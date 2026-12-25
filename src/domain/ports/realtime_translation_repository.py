from __future__ import annotations

from datetime import datetime
from typing import Protocol

from src.domain.realtime_translation_usage import RealtimeTranslation


class RealtimeTranslationRepositoryPort(Protocol):
    def save_realtime_translation(self, translation: RealtimeTranslation) -> None:
        ...

    def finish_realtime_translation(self, translation: RealtimeTranslation) -> None:
        ...

    def end_interrupted_realtime_translations(self, at: datetime) -> int:
        ...
