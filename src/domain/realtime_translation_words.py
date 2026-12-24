"""The words of one Realtime Translation, for its Prompt Log (ADR 0120): the text, never the sound."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.domain.session_words import SessionWords, messages_with_words, transcription_is_on

SPOKEN_WITHOUT_ORIGINAL_WORDS = "（語音，沒有開原文）"


@dataclass
class _Stretch:
    """A part of the translation in which the original words were on, or off, all the time."""

    original_words_on: bool
    original: str = ""
    # OpenAI translated something in it, so somebody spoke.
    translated: bool = False


class RealtimeTranslationWords(SessionWords):
    """The original words of all stretches are one message, and the translated text is the other one.

    The program can turn the original words on and off. Each stretch without them that has translated
    text gets the stand-in, so the reader sees that a part is missing. `session.updated` tells whether they
    are on, because OpenAI can refuse what the program asks for.
    """

    feature = "Realtime Translation"

    def __init__(self) -> None:
        super().__init__()
        # OpenAI took the translation. A refusal can also arrive as an `error` event or a close.
        self.begun = False
        # The router starts each translation without the original words.
        self._stretches = [_Stretch(original_words_on=False)]
        self._translation = ""

    def messages(self) -> list[dict[str, str]]:
        """The messages of the Prompt Log."""
        return messages_with_words([("user", self._original()), ("assistant", self._translation)])

    def _original(self) -> str:
        if not any(stretch.original_words_on for stretch in self._stretches):
            return SPOKEN_WITHOUT_ORIGINAL_WORDS
        lines = []
        for stretch in self._stretches:
            if stretch.original_words_on:
                lines.append(stretch.original.strip())
            elif stretch.translated:
                lines.append(SPOKEN_WITHOUT_ORIGINAL_WORDS)
        return "\n".join(line for line in lines if line)

    def _hear(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind not in ("error", "session.closed"):
            self.begun = True
        if kind == "session.output_transcript.delta":
            self._translation += event["delta"]
            if event["delta"].strip():
                self._stretches[-1].translated = True
        elif kind == "session.input_transcript.delta":
            self._stretch_with_original_words().original += event["delta"]
        elif kind == "session.updated":
            self._turn_original_words(transcription_is_on(event.get("session")))

    def _turn_original_words(self, on: bool) -> None:
        if self._stretches[-1].original_words_on != on:
            self._stretches.append(_Stretch(on))

    def _stretch_with_original_words(self) -> _Stretch:
        """The last one: words that OpenAI heard before the original words went off can come after that."""
        for stretch in reversed(self._stretches):
            if stretch.original_words_on:
                return stretch
        self._turn_original_words(True)
        return self._stretches[-1]
