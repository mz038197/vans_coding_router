"""Realtime Translations (ADR 0120): the settings the router starts one with, and the wait at the end."""

from __future__ import annotations

from typing import Any

from src.domain.realtime_translation_settings import ORIGINAL_WORDS_MODEL

DEFAULT_LANGUAGE = "en"
ORIGINAL_WORDS_MODEL_ID = f"openai@{ORIGINAL_WORDS_MODEL}"
# At the end, OpenAI translates the sound that it still has. It can take this long.
LAST_TRANSLATION_WAIT_SECONDS = 5


def opening_session_update() -> dict[str, Any]:
    """The router's own settings. OpenAI gets them before any event of the program."""
    return {
        "type": "session.update",
        "session": {"audio": {"input": {"transcription": None}, "output": {"language": DEFAULT_LANGUAGE}}},
    }
