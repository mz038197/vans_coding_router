"""What the Prompt Logs of a Voice Conversation (ADR 0118) and of a Realtime Translation (ADR 0120) share."""

from __future__ import annotations

import logging
from typing import Any

_logger = logging.getLogger(__name__)


class SessionWords:
    """Collects the text of one session from the events of OpenAI. A subclass gives `_hear`.

    A bad event never raises here: the log must not end a session.
    """

    # The name of the feature in the server log.
    feature: str

    def __init__(self) -> None:
        self._reported = False

    def hear(self, event: dict[str, Any]) -> None:
        try:
            self._hear(event)
        except Exception as exc:
            self._report(exc)

    def _hear(self, event: dict[str, Any]) -> None:
        raise NotImplementedError

    def _report(self, exc: Exception) -> None:
        if self._reported:
            return
        self._reported = True
        # Only the type: the message of an exception can repeat the event.
        _logger.warning("A %s event is not in the Prompt Log: %s", self.feature, type(exc).__name__)


def messages_with_words(turns: list[tuple[str, str]]) -> list[dict[str, str]]:
    """The turns (a role and its text) that have words, as messages of a Prompt Log."""
    messages = [
        # A half emoji (a lone surrogate) cannot go into the database.
        {"role": role, "content": text.strip().encode("utf-8", "replace").decode("utf-8")}
        for role, text in turns
    ]
    return [message for message in messages if message["content"]]


def transcription_is_on(session: Any) -> bool:
    """Whether OpenAI writes down what the person says. `session.updated` always has all the settings."""
    for name in ("audio", "input", "transcription"):
        session = session.get(name) if isinstance(session, dict) else None
    return session is not None
