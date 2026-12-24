"""Voice Conversations (ADR 0118): which model can hold one, and the settings the router starts it with."""

from __future__ import annotations

from typing import Any

MAX_OUTPUT_TOKENS = 2048
# The conversation that goes into a response, without the instructions and the tool definitions.
MAX_CONVERSATION_TOKENS = 8000
# When the conversation is too long, drop the oldest part down to this share. The next responses then
# keep the same start, which OpenAI bills at the cached price.
_RETENTION_RATIO = 0.8

_PROVIDER = "openai"

# Writes the captions of the person's words, whatever model the program names. It is billed by time.
CAPTION_MODEL = "gpt-transcribe"
CAPTION_MODEL_ID = f"{_PROVIDER}@{CAPTION_MODEL}"


def is_openai_model(model_id: str) -> bool:
    """Only OpenAI gives captions (ADR 0119), and until VC-515 only OpenAI can hold a Voice Conversation."""
    return model_id.startswith(f"{_PROVIDER}@")


def names_a_conversation_model(model_id: str) -> bool:
    """Whether the name alone tells it, for a model that is on no shelf of the key.

    `gpt-realtime-whisper` only transcribes.
    """
    name = model_id.rpartition("@")[2].rpartition("/")[2]
    return name.startswith("gpt-realtime") and "whisper" not in name


def opening_session_update() -> dict[str, Any]:
    """The router's own settings. OpenAI gets them before any event of the program."""
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "truncation": {
                "type": "retention_ratio",
                "retention_ratio": _RETENTION_RATIO,
                "token_limits": {"post_instructions": MAX_CONVERSATION_TOKENS},
            },
            "audio": {"input": {"transcription": None}},
        },
    }
