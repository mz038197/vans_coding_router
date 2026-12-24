"""Realtime Translations (ADR 0120): the settings the router starts one with, and when it ends one."""

from __future__ import annotations

from typing import Any

from src.domain.errors import RealtimeTranslationError

# The address, and its name in Token Usage.
REALTIME_TRANSLATIONS_PATH = "/v1/realtime/translations"

DEFAULT_LANGUAGE = "en"
# At the end, OpenAI translates the sound that it still has. It can take this long.
LAST_TRANSLATION_WAIT_SECONDS = 5


def opening_session_update() -> dict[str, Any]:
    """The router's own settings. OpenAI gets them before any event of the program."""
    return {
        "type": "session.update",
        "session": {"audio": {"input": {"transcription": None}, "output": {"language": DEFAULT_LANGUAGE}}},
    }


class RealtimeTranslationTooSlowError(RealtimeTranslationError):
    def __init__(self) -> None:
        super().__init__(
            "你的程式收資料太慢，還沒收的聲音累積太多，所以即時口譯結束了。請讓程式一邊播放一邊繼續收，再重新連線",
            status_code=408,
            code="realtime_translation_too_slow",
        )
