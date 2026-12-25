"""What the program may send to OpenAI in a Realtime Translation (ADR 0120).

An allowlist: the router refuses each event and field that is not in this file. OpenAI still checks
the values that cost nothing, such as the code of a language.
"""

from __future__ import annotations

import base64
from typing import Any, NamedTuple

from src.domain.client_event_rules import (
    Check,
    ClientEventRules,
    Refusal,
    object_with,
    one_of,
    plain,
    plain_fields,
)

ORIGINAL_WORDS_MODEL = "gpt-realtime-whisper"

_APPEND = "session.input_audio_buffer.append"
CLOSE = "session.close"
UPDATE = "session.update"


class TranslationEvent(NamedTuple):
    """An event of the program that the router can send to OpenAI."""

    kind: str
    text: str
    # The length of the sound in it, after base64. 0: it has no sound.
    sound_bytes: int
    # It turns the original words on or off. None: it does not name them, so they stay as they are.
    original_words_on: bool | None


def check_translation_event(text: str | None) -> TranslationEvent:
    """The event to send to OpenAI, or ClientEventRefused. None is a binary message."""
    checked = _RULES.check(text, _with_its_main_field)
    return TranslationEvent(
        checked.kind,
        checked.text,
        sound_bytes=len(_decoded(checked.event["audio"])) if checked.kind == _APPEND else 0,
        original_words_on=_original_words_on(checked.event) if checked.kind == UPDATE else None,
    )


def _original_words_on(update: dict[str, Any]) -> bool | None:
    settings = update["session"].get("audio", {}).get("input", {})
    return settings["transcription"] is not None if "transcription" in settings else None


def _with_its_main_field(event: dict[str, Any]) -> dict[str, Any]:
    """An event without its main field gets null there. The check then refuses it and names the field."""
    if event.get("type") == UPDATE:
        return {**event, "session": event.get("session")}
    if event.get("type") == _APPEND:
        return {**event, "audio": event.get("audio")}
    return event


def _decoded(audio: str) -> bytes:
    return base64.b64decode(audio, validate=True)


def _sound(value: Any, path: str) -> str:
    try:
        if isinstance(value, str):
            _decoded(value)
            return value
    except ValueError:
        pass
    raise Refusal("聲音必須是正確的 base64 文字", param=path)


_original_words_settings = object_with(
    {"model": one_of((None, ORIGINAL_WORDS_MODEL), f"原文的文字只能用 {ORIGINAL_WORDS_MODEL}")}
)


def _original_words(value: Any, path: str) -> Any:
    """Null turns the text off. An object turns it on, always with the one model."""
    return None if _original_words_settings(value, path) is None else {"model": ORIGINAL_WORDS_MODEL}


def _settings(fields: dict[str, Check]) -> Check:
    """Null is refused: OpenAI's documents do not say what it does to the settings inside."""
    return object_with(fields, or_null=False)


_RULES = ClientEventRules(
    feature="即時口譯",
    goes_on="口譯會繼續",
    refused_code="realtime_translation_setting_refused",
    unreadable_code="realtime_translation_message_unreadable",
    sound_event=_APPEND,
    events={
        UPDATE: {
            "session": _settings(
                {
                    "audio": _settings(
                        {
                            "input": _settings(
                                {
                                    "transcription": _original_words,
                                    "noise_reduction": object_with(plain_fields("type", "strength")),
                                }
                            ),
                            "output": _settings({"language": plain}),
                        }
                    )
                }
            )
        },
        _APPEND: {"audio": _sound},
        CLOSE: {},
    },
)
